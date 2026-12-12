#!/usr/bin/python3 -I
"""lmc: check memory right before a local model loads, then exec it. No daemon (macOS, stdlib only).

  lmc run PROFILE -- CMD...              admit and exec CMD (same pid), or exit 75 with the reason
  lmc status                             reservations, model processes, available memory
  lmc measure --pid PID [SECONDS]        peak memory of a running process tree (to set reserve_gib)
  lmc measure -- CMD...                  same, for a command it starts

Admission: sum of reservations (ledger entries + running model processes not in the ledger, the LLM
slot always counted) + new reservation <= cap_gib, and kernel-available memory >= reservation + min_free_gib.
"""
import ctypes
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

GIB = 1 << 30
DENIED = 75
HERE = Path(__file__).resolve().parent
PROFILES = Path(os.environ.get("LMC_PROFILES") or HERE / "profiles.json")
STATE = Path(os.environ.get("LMC_STATE_DIR") or "~/.hermes/local-ai").expanduser()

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
    """GiB held: the LLM slot (always, the resident worker must be able to come back) + everything else."""
    slot = cfg["llm_slot"]
    return max(reserve(cfg, p) for p in slot) + sum(reserve(cfg, p) for p, _, _ in rows if p not in slot)


def admit(cfg, name, pid, rows, avail):
    """None if `name` may load now, else the reason."""
    slot = cfg["llm_slot"]
    if name in slot:
        other = [r for r in rows if r[0] in slot and r[1] != pid]
        if other:
            return f"LLM {other[0][0]} already running (pid {other[0][1]})"
        add = 0  # already counted by occupied()
    else:
        add = reserve(cfg, name)
    total = occupied(cfg, rows)
    if total + add > cfg["cap_gib"]:
        using = ", ".join(f"{p}({pid})" for p, pid, _ in rows) or "none"
        return f"reserved {total} + {name} {add} > cap {cfg['cap_gib']} GiB (running: {using}; LLM slot always held)"
    need = reserve(cfg, name) + cfg["min_free_gib"]
    if avail < need:
        return f"available {avail:.0f} GiB < {name} {reserve(cfg, name)} + min_free {cfg['min_free_gib']} GiB"
    return None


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
    print(f"held {occupied(cfg, rows)} GiB (LLM slot {'/'.join(cfg['llm_slot'])} always counted)")
    for prof, pid, ledgered in rows:
        ru = procs[pid][2] if pid in procs else None
        mem = f"rss {ru.resident_size / GIB:.1f} footprint {ru.phys_footprint / GIB:.1f} GiB" if ru else "-"
        print(f"  {prof:<14} pid {pid:<7} reserve {reserve(cfg, prof):>4} GiB  {mem}"
              f"{'' if ledgered else '  (not via lmc)'}")
    return 0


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
    except (OSError, ValueError, KeyError) as e:  # bad profiles/ledger dir: refuse rather than load blind
        print(f"lmc: {e}", file=sys.stderr)
        return DENIED
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
