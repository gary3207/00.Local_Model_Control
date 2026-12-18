"""stt_server/stt_client tests with a fake model session (no model load). Run with the lmc tests."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC / "scripts"))
import stt_server  # noqa: E402

PARSE_WORDS = __import__("re").compile(r"^\s+\[\s*([\d.]+)\s*->\s*([\d.]+)\]\s(.+)$")  # PLAUD local_stt.WORD


class Truncated(Exception):
    def __init__(self, partial):
        super().__init__("transcribe_run: output truncated (status 9)")
        self.partial_result = partial


class FakeSession:
    def __init__(self, truncate=False):
        self.truncate, self.calls = truncate, []

    def run(self, pcm, **kw):
        self.calls.append((len(pcm), kw))
        result = SimpleNamespace(text="안녕 하세요", words=[SimpleNamespace(t0_ms=0, t1_ms=500, text="안녕"),
                                                       SimpleNamespace(t0_ms=600, t1_ms=1000, text="하세요")])
        if self.truncate:
            raise Truncated(result)
        return result


ERRORS = SimpleNamespace(OutputTruncated=Truncated, Aborted=KeyboardInterrupt)


class ServerClient(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.wav = self.dir / "a.wav"
        with wave.open(str(self.wav), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
            w.writeframes(b"\x00\x40" * 16000)
        self.model = str(self.dir / "m.gguf")
        Path(self.model).touch()

    def serve(self, session):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), stt_server.make_handler(session, ERRORS, os.path.realpath(self.model)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def client(self, port, *extra, model=None, cli="/nonexistent/transcribe-cli"):
        env = dict(os.environ, STT_PORT=str(port), LMC_STATE_DIR=str(self.dir))
        return subprocess.run(["/usr/bin/python3", "-I", str(SRC / "scripts/stt_client.py"), "-m", model or self.model,
                               "--cli", cli, *extra, str(self.wav)], env=env, capture_output=True, text=True, timeout=60)

    def test_server_output_parses_like_transcribe_cli(self):
        session = FakeSession()
        out_txt = self.dir / "t.txt"
        r = self.client(self.serve(session), "-o", str(out_txt))
        self.assertEqual(r.returncode, 0, r.stderr)
        words = [m[3] for m in map(PARSE_WORDS.match, r.stdout.splitlines()) if m]
        self.assertEqual(words, ["안녕", "하세요"])
        self.assertIn("run: ok\n", r.stdout)
        self.assertEqual(out_txt.read_text(), "안녕 하세요")
        n, kw = session.calls[0]
        self.assertEqual((n, kw["language"], kw["timestamps"], kw["transcript_style"]), (16000, "ko", "word", "verbatim"))

    def test_partial_transcript_is_kept_and_flagged(self):
        r = self.client(self.serve(FakeSession(truncate=True)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("run: transcribe_run: output truncated", r.stdout)
        self.assertIn("] 하세요", r.stdout)

    def test_falls_back_to_one_shot_cli_under_lmc(self):
        fake = self.dir / "transcribe-cli"
        fake.write_text('#!/bin/sh\necho "fallback $*"\n')
        fake.chmod(0o755)
        port = self.serve(FakeSession())
        for desc, p, model in (("other model", port, str(self.dir / "other.gguf")), ("server down", 1, None)):
            with self.subTest(desc):
                r = self.client(p, model=model, cli=str(fake))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("fallback -q -m", r.stdout)
                self.assertIn("--timestamps word --style verbatim", r.stdout)
        log = (self.dir / "lmc.log").read_text()
        self.assertIn("admitted stt", log)  # the one-shot went through lmc

    def test_rejects_non_16k_mono_wav(self):
        with wave.open(str(self.wav), "wb") as w:
            w.setnchannels(2), w.setsampwidth(2), w.setframerate(44100)
            w.writeframes(b"\x00" * 400)
        with self.assertRaises(ValueError):
            stt_server.read_pcm(self.wav)


if __name__ == "__main__":
    unittest.main()
