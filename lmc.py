#!/usr/bin/python3 -I
"""lmc: check memory right before a local model loads, then exec it. No daemon (macOS, stdlib only).

  lmc run PROFILE -- CMD...              admit and exec CMD (same pid), or exit 75 with the reason
  lmc status                             reservations, model processes, available memory
  lmc measure --pid PID [SECONDS]        peak memory of a running process tree (to set reserve_gib)
  lmc measure -- CMD...                  same, for a command it starts
  lmc stop PID... [--force]              stop model processes the user chose; refuses busy ones without --force

Admission: sum of reservations of running model processes (ledger entries + model processes not in the
ledger) + new reservation <= cap_gib, and kernel-available memory covers all reservations plus
min_free_gib. Only one llm_slot profile runs at a time. A refusal prints the shortfall and the
running models (stop candidates).
"""
import ctypes
import fcntl
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

GIB = 1 << 30
DENIED = 75
HERE = Path(__file__).resolve().parent
PROFILES = Path(os.environ.get("LMC_PROFILES") or HERE / "profiles.json")
STATE = Path(os.environ.get("LMC_STATE_DIR") or "~/.hermes/local-ai").expanduser()
LTX_PORT = 41954  # scripts/ltx-backend.sh

_libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


class _RUsage(ctypes.Structure):  # struct rusage_info_v4, <sys/resource.h>
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
        "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime", "child_user_time",
        "child_system_time", "child_pkg_idle_wkups", "child_interrupt_wkups", "child_pageins",
        "child_elapsed_abstime", "diskio_bytesread", "diskio_byteswritten", "qos_default", "qos_maintenance",
        "qos_background", "qos_utility", "qos_legacy", "qos_user_initiated", "qos_user_interactive",
        "billed_system_time", "serviced_system_time", "logical_writes", "lifetime_max_phys_footprint",
        "instructions", "cycles", "billed_energy", "serviced_energy", "interval_max_phys_footprint",
        "runnable_time")]


def _rusage(pid):
    ru = _RUsage()
    return ru if _libc.proc_pid_rusage(pid, 4, ctypes.byref(ru)) == 0 else None


def _sysctl(name, ctype):
    value, size = ctype(), ctypes.c_size_t(ctypes.sizeof(ctype))
    if _libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), f"sysctl {name}")
    return value


_ARGMAX = _sysctl("kern.argmax", ctypes.c_int).value
_ARGBUF = ctypes.create_string_buffer(_ARGMAX)


def _argv(pid):
    """argv of pid via KERN_PROCARGS2, or None (gone, or another user's process)."""
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(_ARGMAX)
    if _libc.sysctl(mib, 3, _ARGBUF, ctypes.byref(size), None, 0):
        return None
    raw = _ARGBUF.raw[:size.value]
    argc = int.from_bytes(raw[:4], "little")
    end = raw.find(b"\0", 4)  # skip the exec path and its NUL padding
    if end < 0:
        return None
    while end < len(raw) and raw[end] == 0:
        end += 1
    return [a.decode(errors="replace") for a in raw[end:].split(b"\0")[:argc]]


def _pids():
    n = _libc.proc_listallpids(None, 0)
    buf = (ctypes.c_int * (n + 256))()
    n = _libc.proc_listallpids(buf, ctypes.sizeof(buf))
    return [p for p in buf[:max(n, 0)] if p > 0]


def boot_id():
    return _sysctl("kern.boottime", ctypes.c_int64 * 2)[0]  # struct timeval tv_sec


def available_gib():
    """Kernel's available memory (what memory_pressure prints as 'free percentage')."""
    level = _sysctl("kern.memorystatus_level", ctypes.c_int).value
    return level / 100 * _sysctl("hw.memsize", ctypes.c_uint64).value / GIB


def processes():
    """Own-user live processes: pid -> (start_abstime, argv, rusage)."""
    out = {}
    for pid in _pids():
        ru = _rusage(pid)
        argv = _argv(pid) if ru else None
        if argv:
            out[pid] = (ru.proc_start_abstime, argv, ru)
    return out


_PYTHON = re.compile(r"^[Pp]ython[0-9.]*$")


def program(argv):
    """(name, rest): the binary's basename, or for a python interpreter its script basename / -m module."""
    name = os.path.basename(argv[0]) if argv else ""
    if not _PYTHON.match(name):
        return name, argv[1:]
    args, i = argv[1:], 0
    while i < len(args):
        a = args[i]
        if a in ("-m", "-c"):
            return (args[i + 1] if a == "-m" and i + 1 < len(args) else a), args[i + 2:]
        if a in ("-X", "-W"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return os.path.basename(a), args[i + 1:]
    return name, []


def classify(argv, profiles):
    """First profile whose match.exe equals the program name and match.arg (regex) is found in its args."""
    name, rest = program(argv)
    line = " ".join(rest)
    for pname, p in profiles.items():
        m = p["match"]
        if name == m["exe"] and re.search(m.get("arg", ""), line):
            return pname
    return None


def held(cfg, ledger, procs):
    """Reservations in force: [(profile, pid, ledgered)] from the ledger plus unledgered model processes."""
    rows = [(e["profile"], e["pid"], True) for e in ledger]
    seen = {e["pid"] for e in ledger}
    for pid, (_, argv, _) in procs.items():
        prof = None if pid in seen else classify(argv, cfg["profiles"])
        if prof:
            rows.append((prof, pid, False))
    return rows


def reserve(cfg, profile):
    # a ledger entry whose profile was since removed counts as the largest profile (conservative)
    p = cfg["profiles"].get(profile)
    return p["reserve_gib"] if p else max(q["reserve_gib"] for q in cfg["profiles"].values())


def occupied(cfg, rows):
    """GiB reserved by running model processes. A stopped LLM holds nothing: it is re-admitted when it starts."""
    return sum(reserve(cfg, p) for p, _, _ in rows)


def admit(cfg, name, pid, rows, avail):
    """None if `name` may load now, else the reason with the shortfall."""
    rows = [r for r in rows if r[1] != pid]  # its own entry, if any
    slot = cfg["llm_slot"]
    if name in slot:
        other = [r for r in rows if r[0] in slot]
        if other:
            return f"LLM {other[0][0]} already running (pid {other[0][1]})"
    add, total = reserve(cfg, name), occupied(cfg, rows)
    if total + add > cfg["cap_gib"]:
        return f"reserved {total} + {name} {add} > cap {cfg['cap_gib']} GiB, short {total + add - cfg['cap_gib']} GiB"
    # shortcut: charge full live reservations, even if partly allocated, until macOS can reliably attribute unified memory.
    need = total + add + cfg["min_free_gib"]
    if avail < need:
        return (f"available {avail:.0f} GiB < held {total} + {name} {add} + min_free {cfg['min_free_gib']} GiB,"
                f" short {math.ceil(need - avail)} GiB")
    return None


def _port(argv):
    return argv[argv.index("--port") + 1] if "--port" in argv[:-1] else "-"


def listing(cfg, rows, procs):
    """One line per running model process (the stop candidates): pid, profile, port, reservation, footprint now."""
    out = []
    for prof, pid, ledgered in rows:
        _, argv, ru = procs.get(pid, (None, [], None))
        now = f"{ru.phys_footprint / GIB:.1f}" if ru else "-"
        out.append(f"  {pid:<6} {prof:<14} :{_port(argv):<5} reserve {reserve(cfg, prof):>3} GiB (now {now})"
                   + ("" if ledgered else " not-via-lmc"))
    return out


def _get(url, token=None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def _stop_ltx(pid):
    # The backend checks for work and closes admission before signalling itself.
    try:
        token = (STATE / "ltx-token").read_text().strip()
        req = urllib.request.Request(f"http://127.0.0.1:{LTX_PORT}/api/system/shutdown-if-idle?pid={pid}",
                                     headers={"Authorization": f"Bearer {token}"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            if json.load(r).get("status") == "shutting_down":
                return None
    except urllib.error.HTTPError as e:
        if e.code == 409:
            return "LTX busy, closing, or PID changed"
        return f"LTX guarded shutdown unavailable (HTTP {e.code})"
    except Exception as e:
        return f"LTX guarded shutdown unavailable ({type(e).__name__})"
    return "LTX guarded shutdown not confirmed"


def busy(argv):
    """Why this model process must not be stopped now, or None when it is idle."""
    name = program(argv)[0]
    try:
        if name == "llama-server":
            slots = _get(f"http://127.0.0.1:{_port(argv)}/slots")
            return "generating" if any(s.get("is_processing") for s in slots) else None
        if name == "server.server" and any(a.endswith("/engine/splash") for a in argv):
            status = _get(f"http://127.0.0.1:{_port(argv)}/status")
            active = status["active_requests"]
            prep = [status["frontend"][k] for k in ("active", "waiting")]
            if (status["ready"] is not True or status["transport"]["status_stale"] is not False
                    or not isinstance(active, list) or any(type(n) is not int or n < 0 for n in prep)):
                return "state unknown (Splash status unavailable)"
            return "generating" if active or any(prep) else None
        if name == "stt_server.py":
            return "transcribing" if _get(f"http://127.0.0.1:{_port(argv)}/status")["busy"] is not False else None
    except Exception as e:  # any failure (bad port, down, auth, odd JSON) means unknown: never stop on a guess
        return f"state unknown ({type(e).__name__})"
    return "one-shot job in progress"


def load_ledger(path, procs, boot):
    """Live entries only (same pid and start time, same boot). A corrupt file is set aside, not fatal:
    unledgered model processes are still counted by held()."""
    try:
        data = json.loads(path.read_text())
        entries = data["leases"] if data.get("boot") == boot else []
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, TypeError, AttributeError):
        path.rename(path.with_name(f"{path.name}.bad-{int(time.time())}"))
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("pid") in procs
            and procs[e["pid"]][0] == e.get("start") and isinstance(e.get("profile"), str)]


def save_ledger(path, entries, boot):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"boot": boot, "leases": entries}))
    os.replace(tmp, path)


def load_cfg():
    cfg = json.loads(PROFILES.read_text())
    for key in ("cap_gib", "min_free_gib", "llm_slot", "profiles"):
        if key not in cfg:
            raise ValueError(f"{PROFILES}: missing {key}")
    for name, p in cfg["profiles"].items():
        if not isinstance(p.get("reserve_gib"), (int, float)) or "exe" not in p.get("match", {}):
            raise ValueError(f"{PROFILES}: profile {name} needs reserve_gib and match.exe")
    if not set(cfg["llm_slot"]) <= set(cfg["profiles"]) or not cfg["llm_slot"]:
        raise ValueError(f"{PROFILES}: llm_slot must name existing profiles")
    return cfg


def _log(line):
    with open(STATE / "lmc.log", "a") as f:
        f.write(f"{time.strftime('%F %T')} {line}\n")


def cmd_run(name, cmd):
    cfg = load_cfg()
    if name not in cfg["profiles"]:
        raise ValueError(f"unknown profile {name!r} (have: {', '.join(cfg['profiles'])})")
    if not cmd:
        raise ValueError("usage: lmc run PROFILE -- CMD...")
    STATE.mkdir(parents=True, exist_ok=True)
    me = os.getpid()
    with open(STATE / "lmc.lock", "w") as lock:  # separate from the ledger, which is replaced atomically
        fcntl.flock(lock, fcntl.LOCK_EX)
        procs, boot = processes(), boot_id()
        path = STATE / "lmc-ledger.json"
        ledger = load_ledger(path, procs, boot)
        rows = held(cfg, ledger, procs)
        avail = available_gib()
        reason = admit(cfg, name, me, rows, avail)
        _log(f"{'REFUSED' if reason else 'admitted'} {name} pid={me} avail={avail:.0f}GiB"
             f" held={occupied(cfg, rows)}GiB" + (f" reason={reason}" if reason else ""))
        if reason:
            print(f"lmc: refused {name}: {reason}", file=sys.stderr)
            if rows:
                print(f"lmc: stop candidates, the user picks; then /usr/bin/python3 -I {HERE / 'lmc.py'} stop PID...",
                      file=sys.stderr)
                print("\n".join(listing(cfg, rows, procs)), file=sys.stderr)
            return DENIED
        ledger.append({"pid": me, "start": procs[me][0], "profile": name})
        save_ledger(path, ledger, boot)
    try:
        os.execvp(cmd[0], cmd)  # same pid: the ledger entry lives exactly as long as the model process
    except OSError as e:
        print(f"lmc: cannot exec {cmd[0]}: {e}", file=sys.stderr)
        return 127


def cmd_status():
    cfg = load_cfg()
    procs = processes()
    ledger = load_ledger(STATE / "lmc-ledger.json", procs, boot_id())
    rows = held(cfg, ledger, procs)
    print(f"cap {cfg['cap_gib']} GiB, min_free {cfg['min_free_gib']} GiB, available {available_gib():.0f} GiB")
    print(f"held {occupied(cfg, rows)} GiB")
    print("\n".join(listing(cfg, rows, procs)) or "  (no model running)")
    return 0


def _alive(pid, start):
    ru = _rusage(pid)  # a zombie has no argv: treat it as gone
    return bool(ru) and ru.proc_start_abstime == start and _argv(pid) is not None


def cmd_stop(args):
    force = "--force" in args
    pids = [int(a) for a in args if a != "--force"]
    if not pids:
        raise ValueError("usage: lmc stop PID... [--force]")
    cfg, procs = load_cfg(), processes()
    models = {pid: prof for prof, pid, _ in held(cfg, load_ledger(STATE / "lmc-ledger.json", procs, boot_id()), procs)}
    rc = 0
    for pid in pids:
        prof = models.get(pid)
        if not prof:
            print(f"lmc: pid {pid} is not a running model process", file=sys.stderr)
            rc = rc or 1
            continue
        start, argv, _ = procs[pid]
        graceful_ltx = not force and program(argv)[0] == "ltx2_server.py"
        if not _alive(pid, start):
            continue
        why = _stop_ltx(pid) if graceful_ltx else (None if force else busy(argv))
        if why:
            print(f"lmc: not stopping {pid} {prof}: {why} (--force stops it anyway)", file=sys.stderr)
            rc = DENIED
            continue
        if not graceful_ltx and _alive(pid, start):
            os.kill(pid, signal.SIGTERM)
        deadline = time.time() + 60
        while _alive(pid, start) and time.time() < deadline:
            time.sleep(0.5)
        if _alive(pid, start):
            print(f"lmc: {pid} {prof} still running 60 s after SIGTERM", file=sys.stderr)
            rc = rc or 1
            continue
        _log(f"stopped {prof} pid={pid}{' force' if force else ''}")
        print(f"lmc: stopped {pid} {prof}, released {reserve(cfg, prof)} GiB")
    return rc


def _tree(root):
    """root and its descendants."""
    pairs = [l.split() for l in subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True,
                                                 text=True).stdout.splitlines()]
    kids = {}
    for pid, ppid in pairs:
        kids.setdefault(int(ppid), []).append(int(pid))
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def _wired_gib():
    text = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    page = int(re.search(r"page size of (\d+)", text).group(1))
    return int(re.search(r"Pages wired down:\s+(\d+)", text).group(1)) * page / GIB


def cmd_measure(args):
    child = None
    if args[:1] == ["--pid"] and len(args) >= 2:
        root, until = int(args[1]), time.time() + (float(args[2]) if len(args) > 2 else math.inf)
    elif args[:1] == ["--"] and len(args) > 1:
        child = subprocess.Popen(args[1:])
        root, until = child.pid, math.inf
    else:
        raise ValueError("usage: lmc measure --pid PID [SECONDS] | lmc measure -- CMD...")
    w0, a0 = _wired_gib(), available_gib()
    peak = dict(rss=0.0, footprint=0.0, lifetime_max_footprint=0.0, wired=w0, avail_min=a0)
    try:
        while time.time() < until and (child is None or child.poll() is None):
            rus = [r for r in map(_rusage, _tree(root)) if r]
            if not rus:
                break
            peak["rss"] = max(peak["rss"], sum(r.resident_size for r in rus) / GIB)
            peak["footprint"] = max(peak["footprint"], sum(r.phys_footprint for r in rus) / GIB)
            peak["lifetime_max_footprint"] = max(peak["lifetime_max_footprint"],
                                                 sum(r.lifetime_max_phys_footprint for r in rus) / GIB)
            peak["wired"] = max(peak["wired"], _wired_gib())
            peak["avail_min"] = min(peak["avail_min"], available_gib())
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    result = {k: round(v, 1) for k, v in peak.items()}
    result.update(wired_before=round(w0, 1), wired_delta=round(peak["wired"] - w0, 1),
                  avail_before=round(a0, 1), avail_drop=round(a0 - peak["avail_min"], 1))
    # Kernel-side growth, not rss+footprint: on MLX/Metal those double count (qwen-edit: 151 vs 48 wired, 58.8 GB MLX peak).
    # Run alone; other jobs only inflate the drop. Compare with the runtime's own peak report (MLX, MPS) if it prints one.
    result["suggested_reserve_gib"] = math.ceil(max(result["avail_drop"], result["wired_delta"]) * 1.15)
    print(json.dumps(result))
    return child.wait() if child else 0


def main(argv):
    try:
        if argv[:1] == ["run"] and len(argv) >= 2:
            cmd = argv[2:]
            return cmd_run(argv[1], cmd[1:] if cmd[:1] == ["--"] else cmd)
        if argv[:1] == ["status"]:
            return cmd_status()
        if argv[:1] == ["measure"]:
            return cmd_measure(argv[1:])
        if argv[:1] == ["stop"]:
            return cmd_stop(argv[1:])
    except (OSError, ValueError, KeyError) as e:  # bad profiles/ledger dir: refuse rather than load blind
        print(f"lmc: {e}", file=sys.stderr)
        return DENIED
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
