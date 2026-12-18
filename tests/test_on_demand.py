"""on_demand.py tests with a fake worker (tiny HTTP server), no model load."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]

FAKE = r'''
import json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
port, starts = int(sys.argv[1]), sys.argv[2]
open(starts, "a").write("x")
busy = []
class H(BaseHTTPRequestHandler):
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        self.reply({"status": "ok"} if self.path == "/health" else [{"is_processing": bool(busy)}])
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/slow":
            busy.append(1); time.sleep(2.5); busy.pop()
        self.reply({"echo": body.decode(), "path": self.path})
    def log_message(self, *a): pass
time.sleep(0.5)  # model load
HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class OnDemand(unittest.TestCase):
    def start(self, worker, idle=1.5):
        self.dir = Path(tempfile.mkdtemp())
        self.starts = self.dir / "starts"
        (self.dir / "fake.py").write_text(FAKE)
        self.port, up = free_port(), free_port()
        cmd = worker(up) if callable(worker) else worker
        proxy = subprocess.Popen([sys.executable, "-I", str(SRC / "scripts/on_demand.py"), "--listen", str(self.port),
                                  "--upstream", str(up), "--idle", str(idle), "--", *cmd],
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(proxy.wait)
        self.addCleanup(os.killpg, proxy.pid, signal.SIGTERM)  # the proxy and its worker, as launchd does on stop
        for _ in range(50):
            try:
                return self.get("/health")
            except OSError:
                time.sleep(0.1)

    def fake(self, up):
        return [sys.executable, str(self.dir / "fake.py"), str(up), str(self.starts)]

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=30) as r:
            return json.load(r)

    def post(self, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", body.encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def n_starts(self):
        return len(self.starts.read_text()) if self.starts.exists() else 0

    def test_health_does_not_wake_and_first_requests_start_one_worker(self):
        self.start(self.fake)
        self.assertEqual(self.n_starts(), 0)
        out = []
        ts = [threading.Thread(target=lambda i=i: out.append(self.post("/v1/chat/completions", f"r{i}"))) for i in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(o["echo"] for o in out), ["r0", "r1", "r2"])
        self.assertEqual(self.n_starts(), 1)

    def test_idle_worker_stops_and_next_request_restarts_it(self):
        self.start(self.fake)
        self.post("/v1/chat/completions", "a")
        time.sleep(3.5)  # idle 1.5 s + check interval
        self.assertEqual(self.post("/v1/chat/completions", "b")["echo"], "b")
        self.assertEqual(self.n_starts(), 2)

    def test_not_stopped_while_a_request_runs(self):
        self.start(self.fake, idle=0.5)
        self.post("/v1/chat/completions", "warm")
        self.assertEqual(self.post("/slow", "long")["echo"], "long")  # outlives idle several times
        self.assertEqual(self.n_starts(), 1)

    def test_lmc_refusal_is_returned_not_retried_blindly(self):
        self.start(["/bin/sh", "-c", "echo 'lmc: refused heretic-qwen4: short 12 GiB' >&2; exit 75"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post("/v1/chat/completions", "x")
        self.assertEqual(e.exception.code, 503)
        self.assertIn("short 12 GiB", e.exception.read().decode())


if __name__ == "__main__":
    unittest.main()
