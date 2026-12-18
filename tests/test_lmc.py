"""lmc tests. Run: /usr/bin/python3 -I -m unittest discover -s tests  (from source/)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))
import lmc  # noqa: E402

CFG = lmc.json.loads((SRC / "profiles.json").read_text())
PY = "/Users/garylee/.local/share/uv/tools/mflux/bin/python"


class Classify(unittest.TestCase):
    def test_real_launch_lines(self):
        cases = {
            "qwen4": ["/x/bin/llama-server", "-m", "/x/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"],
            "heretic-qwen4": ["/x/bin/llama-server", "-m", "/x/models/Qwen4-35B-A3B-Heretic-GGUF/Qwen4-35B-A3B-Heretic-Q4_K_M.gguf",
                              "--port", "8082"],
            "llama-other": ["/x/llama-server", "-m", "/x/other.gguf"],
            "ltx": [".venv/bin/python", "ltx2_server.py"],
            "qwen-image": [PY, "/Users/garylee/.local/bin/mflux-generate-qwen", "--model", "qwen-image"],
            "qwen-edit": [PY, "/Users/garylee/.local/bin/mflux-generate-qwen-edit", "--model", "qwen-image-edit-2511"],
            "z-image": [PY, "/Users/garylee/.local/bin/mflux-generate-z-image", "--model", "z-image-turbo"],
            "fibo2-edit": [PY, "/Users/garylee/.local/bin/mflux-generate-fibo2-edit"],
            "ming": ["/v/.venv-ming/bin/python", "-m", "ming_mlx.generate", "--model", "/m"],
            "stt": ["/b/transcribe-cli", "-m", "/m/cohere-transcribe-2.0-Q8_0.gguf", "a.wav"],
            "stt-server": ["/usr/bin/python3", "-I", "/s/scripts/stt_server.py", "--port", "8090", "-m", "/m/c.gguf"],
            "nemotron-diar": ["/b/transcribe-cli", "-q", "-m", "/m/Nemotron-3-Diarization-Q8_0.gguf", "a.wav"],
            "diarize": ["/v/.venv-pyannote/bin/python3", "-u", "scripts/diarize.py", "a.wav", "o.json", "4"],
        }
        for want, argv in cases.items():
            self.assertEqual(lmc.classify(argv, CFG["profiles"]), want, argv)

    def test_splash_residents_are_classified_separately(self):
        prefix = ["/x/python3", "-u", "-P", "-m", "server.server", "/models/resolved", "--model"]
        suffix = ["--binary", "/x/engine/splash", "--port"]
        for port, model, profile in (
            ("8081", "unsloth/Qwen4-35B-A3B-GGUF", "splash-qwen4"),
            ("8083", "synthetic0x/Qwen4-35B-A3B-Heretic-GGUF", "splash"),
            ("8083", "unsloth/Qwen4-35B-A3B-GGUF", "splash"),
        ):
            self.assertEqual(lmc.classify(prefix + [model] + suffix + [port], CFG["profiles"]), profile)

    def test_not_models(self):
        for argv in (["/usr/bin/python3", "-I", "/s/lmc.py", "run", "ltx", "--", ".venv/bin/python", "ltx2_server.py"],
                     ["/bin/bash", "-c", "python scripts/diarize.py a.wav"],
                     ["tail", "-f", "ltx2_server.py"], ["vim", "diarize.py"], ["grep", "llama-server"],
                     ["/usr/bin/caffeinate", "-i", "/usr/bin/python3", "run.py"],
                     ["/Applications/LTX Desktop.app/Contents/MacOS/LTX Desktop"],
                     ["/usr/bin/python3", "-c", "import ltx2_server"]):
            self.assertIsNone(lmc.classify(argv, CFG["profiles"]), argv)


CFG_T = {"cap_gib": 100, "min_free_gib": 10, "llm_slot": ["q"],
         "profiles": {"q": {"reserve_gib": 30, "match": {"exe": "q"}},
                      "big": {"reserve_gib": 60, "match": {"exe": "big"}},
                      "small": {"reserve_gib": 5, "match": {"exe": "small"}}}}


class Admit(unittest.TestCase):
    def test_reservations_count_only_while_running(self):
        self.assertIsNone(lmc.admit(CFG_T, "big", 1, [], 500))                        # 60, stopped LLM holds nothing
        self.assertIn("short 20 GiB", lmc.admit(CFG_T, "big", 2, [("big", 1, True)], 500))  # 60 + 60
        self.assertIsNone(lmc.admit(CFG_T, "small", 2, [("big", 1, True)], 500))     # 65
        self.assertIsNone(lmc.admit(CFG_T, "big", 2, [("q", 1, False)], 500))        # 30 + 60
        self.assertIn("short 50 GiB", lmc.admit(CFG_T, "big", 3, [("q", 1, False), ("big", 2, True)], 500))  # 30+60+60

    def test_llm_is_single_and_counted_when_it_starts(self):
        self.assertIsNone(lmc.admit(CFG_T, "q", 9, [("big", 1, False), ("small", 2, True)], 500))  # 95
        self.assertIn("short 5 GiB", lmc.admit(  # 60 + 5 + 5 + 5 + 30
            CFG_T, "q", 9, [("big", 1, False), ("small", 2, True), ("small", 3, True), ("small", 4, True)], 500))
        self.assertIn("already running", lmc.admit(CFG_T, "q", 9, [("q", 3, False)], 500))
        self.assertIsNone(lmc.admit(CFG_T, "q", 3, [("q", 3, True)], 500))  # its own entry

    def test_available_memory(self):
        self.assertIn("short 1 GiB", lmc.admit(CFG_T, "big", 1, [], 69))   # needs 60 + 10
        self.assertIsNone(lmc.admit(CFG_T, "big", 1, [], 70))

    def test_unallocated_reservations_cannot_reuse_available_memory(self):
        # The kernel has not charged the first job yet. Both fit the reservation cap.
        self.assertIsNone(lmc.admit(CFG_T, "big", 1, [], 72))
        rows = [("big", 1, True)]
        self.assertIn("short 3 GiB", lmc.admit(CFG_T, "small", 2, rows, 72))
        self.assertIsNone(lmc.admit(CFG_T, "small", 2, rows, 75))

    def test_removed_profile_counts_as_largest(self):
        self.assertIsNone(lmc.admit(CFG_T, "small", 2, [("gone", 1, True)], 500))     # 60 + 5
        self.assertIn("> cap", lmc.admit(CFG_T, "big", 2, [("gone", 1, True)], 500))  # 60 + 60


class Busy(unittest.TestCase):
    def serve_slots(self, processing, status=None):
        body = json.dumps([{"id": 0, "is_processing": processing}] if status is None else status).encode()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return ["/x/llama-server", "-m", "m.gguf", "--port", str(srv.server_address[1])]

    def test_llama_server_slots(self):
        self.assertEqual(lmc.busy(self.serve_slots(True)), "generating")
        self.assertIsNone(lmc.busy(self.serve_slots(False)))
        self.assertIn("unknown", lmc.busy(["/x/llama-server", "-m", "m.gguf"]))  # no port: cannot check

    def test_splash_busy_refuses_active_or_unreliable_status(self):
        state = {"ready": True, "transport": {"status_stale": False},
                 "active_requests": [], "frontend": {"active": 0, "waiting": 0}}

        def check(status):
            argv = self.serve_slots(False, status)
            return lmc.busy([PY, "-m", "server.server", "--binary", "/x/engine/splash", *argv[-2:]])

        self.assertIsNone(check(state))
        self.assertEqual(check({**state, "active_requests": [{"phase": "decode"}]}), "generating")
        self.assertEqual(check({**state, "frontend": {"active": 0, "waiting": 1}}), "generating")
        self.assertIn("unknown", check({**state, "transport": {"status_stale": True}}))
        self.assertIn("unknown", check({**state, "active_requests": None}))

    def test_ltx_graceful_stop_is_delegated_to_the_backend(self):
        with tempfile.TemporaryDirectory() as dirname:
            state = Path(dirname)
            (state / "ltx-token").write_text("test-token")
            pid = 4321
            with patch.object(lmc, "STATE", state), patch.object(lmc, "processes", return_value={
                pid: (1, [PY, "ltx2_server.py"], None)
            }), patch.object(lmc, "_alive", side_effect=[True, False, False]), patch.object(lmc.os, "kill") as kill, \
                    patch.object(lmc.urllib.request, "urlopen") as request:
                request.return_value.__enter__.return_value.read.return_value = b'{"status":"shutting_down"}'
                self.assertEqual(lmc.cmd_stop([str(pid)]), 0)
                kill.assert_not_called()
                req = request.call_args.args[0]
                self.assertEqual(req.get_method(), "POST")
                self.assertTrue(req.full_url.endswith(f"/api/system/shutdown-if-idle?pid={pid}"))

    def test_one_shot_job_is_busy(self):
        self.assertIn("one-shot", lmc.busy([PY, "/Users/garylee/.local/bin/mflux-generate-qwen"]))

    def test_stt_server_busy_only_while_transcribing(self):
        def check(status):
            return lmc.busy(["/usr/bin/python3", "-I", "stt_server.py", "-m", "m", *self.serve_slots(False, status)[-2:]])
        self.assertIsNone(check({"busy": False}))
        self.assertEqual(check({"busy": True}), "transcribing")
        self.assertIn("unknown", check({}))  # odd reply: never stop on a guess


class Ledger(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "lmc-ledger.json"

    def test_prunes_dead_reused_and_other_boot(self):
        procs = {10: (111, ["a"], None), 11: (999, ["b"], None)}
        lmc.save_ledger(self.path, [{"pid": 10, "start": 111, "profile": "big"},
                                    {"pid": 11, "start": 222, "profile": "big"},   # pid reused
                                    {"pid": 12, "start": 333, "profile": "big"}], 7)  # dead
        self.assertEqual([e["pid"] for e in lmc.load_ledger(self.path, procs, 7)], [10])
        self.assertEqual(lmc.load_ledger(self.path, procs, 8), [])  # rebooted

    def test_corrupt_file_set_aside(self):
        self.path.write_text("{oops")
        self.assertEqual(lmc.load_ledger(self.path, {}, 7), [])
        self.assertFalse(self.path.exists())
        self.assertTrue(list(self.path.parent.glob("lmc-ledger.json.bad-*")))


class RealProcesses(unittest.TestCase):
    """Uses real exec/argv on this Mac with a temp state dir and profiles (never the live ledger)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "p.json").write_text(json.dumps(
            {"cap_gib": 100, "min_free_gib": 0, "llm_slot": ["q"],
             "profiles": {"q": {"reserve_gib": 30, "match": {"exe": "q-none"}},
                          "dummy": {"reserve_gib": 60, "match": {"exe": "mflux-generate-qwen"}}}}))
        self.env = dict(os.environ, LMC_PROFILES=str(self.dir / "p.json"), LMC_STATE_DIR=str(self.dir))
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
            if p.stderr:
                p.stderr.close()

    def run_lmc(self, *cmd):
        p = subprocess.Popen(["/usr/bin/python3", "-I", str(SRC / "lmc.py"), "run", "dummy", "--", *cmd],
                             env=self.env, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        return p

    def test_two_at_once_only_one_admitted_then_freed(self):
        a, b = self.run_lmc("sleep", "30"), self.run_lmc("sleep", "30")
        time.sleep(1.5)
        codes = sorted(p.poll() for p in (a, b) if p.poll() is not None)
        self.assertEqual(codes, [lmc.DENIED])  # one refused, the other still sleeping
        alive = a if a.poll() is None else b
        ledger = json.loads((self.dir / "lmc-ledger.json").read_text())["leases"]
        self.assertEqual([e["pid"] for e in ledger], [alive.pid])  # exec kept the pid
        alive.kill()
        alive.wait()
        c = self.run_lmc("true")
        self.assertEqual(c.wait(timeout=10), 0)  # dead entry pruned, admitted again

    def test_shebang_script_is_recognised_while_running(self):
        script = self.dir / "mflux-generate-qwen"
        script.write_text("#!/usr/bin/python3\nimport time\ntime.sleep(30)\n")
        script.chmod(0o755)
        p = subprocess.Popen([str(script), "--model", "qwen-image"])
        self.procs.append(p)
        time.sleep(0.5)
        argv = lmc._argv(p.pid)
        self.assertEqual(lmc.classify(argv, CFG["profiles"]), "qwen-image", argv)
        # an unledgered model process holds its reservation: 60 + 60 > 100; the refusal lists it as a candidate
        b = self.run_lmc("true")
        self.assertEqual(b.wait(timeout=10), lmc.DENIED)
        err = b.stderr.read()
        self.assertIn("short 20 GiB", err)
        self.assertIn(f"{p.pid} ", err.split("stop candidates")[1])

    def lmc(self, *args):
        return subprocess.run(["/usr/bin/python3", "-I", str(SRC / "lmc.py"), *args],
                              env=self.env, capture_output=True, text=True, timeout=90)

    def test_stop_refuses_busy_job_and_non_models_then_force_stops(self):
        script = self.dir / "mflux-generate-qwen"
        script.write_text("#!/usr/bin/python3\nimport time\ntime.sleep(30)\n")
        script.chmod(0o755)
        p = subprocess.Popen([str(script)])
        self.procs.append(p)
        other = subprocess.Popen(["sleep", "30"])
        self.procs.append(other)
        time.sleep(0.5)
        r = self.lmc("stop", str(p.pid))
        self.assertEqual(r.returncode, lmc.DENIED)
        self.assertIn("one-shot", r.stderr)
        self.assertIsNone(p.poll())
        self.assertEqual(self.lmc("stop", str(other.pid), "--force").returncode, 1)  # not a model: never killed
        self.assertIsNone(other.poll())
        r = self.lmc("stop", str(p.pid), "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("released 60 GiB", r.stdout)
        self.assertEqual(p.wait(timeout=5), -15)

    def test_exec_failure_exits_127(self):
        self.assertEqual(self.run_lmc("/nonexistent/x").wait(timeout=10), 127)


if __name__ == "__main__":
    unittest.main()
