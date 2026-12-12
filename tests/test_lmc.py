"""lmc tests. Run: /usr/bin/python3 -I -m unittest discover -s tests  (from source/)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))
import lmc  # noqa: E402

CFG = lmc.json.loads((SRC / "profiles.json").read_text())
PY = "/Users/garylee/.local/share/uv/tools/mflux/bin/python"


class Classify(unittest.TestCase):
    def test_real_launch_lines(self):
        cases = {
            "qwen4": ["/x/bin/llama-server", "-m", "/x/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"],
            "llama-other": ["/x/llama-server", "-m", "/x/other.gguf"],
            "ltx": [".venv/bin/python", "ltx2_server.py"],
            "qwen-image": [PY, "/Users/garylee/.local/bin/mflux-generate-qwen", "--model", "qwen-image"],
            "qwen-edit": [PY, "/Users/garylee/.local/bin/mflux-generate-qwen-edit", "--model", "qwen-image-edit-2511"],
            "z-image": [PY, "/Users/garylee/.local/bin/mflux-generate-z-image", "--model", "z-image-turbo"],
            "fibo2-edit": [PY, "/Users/garylee/.local/bin/mflux-generate-fibo2-edit"],
            "ming": ["/v/.venv-ming/bin/python", "-m", "ming_mlx.generate", "--model", "/m"],
            "stt": ["/b/transcribe-cli", "-m", "/m/cohere-transcribe-2.0-Q8_0.gguf", "a.wav"],
            "nemotron-diar": ["/b/transcribe-cli", "-q", "-m", "/m/Nemotron-3-Diarization-Q8_0.gguf", "a.wav"],
            "diarize": ["/v/.venv-pyannote/bin/python3", "-u", "scripts/diarize.py", "a.wav", "o.json", "4"],
        }
        for want, argv in cases.items():
            self.assertEqual(lmc.classify(argv, CFG["profiles"]), want, argv)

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
    def test_slot_counted_even_when_llm_down(self):
        self.assertIsNone(lmc.admit(CFG_T, "big", 1, [], 500))           # 30 + 60 <= 100
        self.assertIn("> cap", lmc.admit(CFG_T, "big", 2, [("big", 1, True)], 500))  # 30 + 60 + 60
        self.assertIsNone(lmc.admit(CFG_T, "small", 2, [("big", 1, True)], 500))     # 95

    def test_llm_uses_its_slot_and_is_single(self):
        self.assertIsNone(lmc.admit(CFG_T, "q", 9, [("big", 1, False), ("small", 2, True)], 500))
        self.assertIn("already running", lmc.admit(CFG_T, "q", 9, [("q", 3, False)], 500))
        self.assertIsNone(lmc.admit(CFG_T, "q", 3, [("q", 3, True)], 500))  # its own entry

    def test_available_memory(self):
        self.assertIn("available", lmc.admit(CFG_T, "big", 1, [], 69))   # needs 60 + 10
        self.assertIsNone(lmc.admit(CFG_T, "big", 1, [], 70))

    def test_removed_profile_counts_as_largest(self):
        self.assertIsNone(lmc.admit(CFG_T, "small", 2, [("gone", 1, True)], 500))     # 30 + 60 + 5
        self.assertIn("> cap", lmc.admit(CFG_T, "big", 2, [("gone", 1, True)], 500))  # 30 + 60 + 60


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
        # an unledgered model process holds its reservation: 30 slot + 60 + 60 > 100
        b = self.run_lmc("true")
        self.assertEqual(b.wait(timeout=10), lmc.DENIED)
        self.assertIn("dummy(", b.stderr.read())

    def test_exec_failure_exits_127(self):
        self.assertEqual(self.run_lmc("/nonexistent/x").wait(timeout=10), 127)


if __name__ == "__main__":
    unittest.main()
