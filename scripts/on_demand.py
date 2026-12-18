#!/usr/bin/python3 -I
"""Hold a model server's port and start the real server only when a request arrives; stop it after IDLE seconds
with no request in flight, so its lmc reservation is released. The worker command must go through `lmc run`.

  on_demand.py --listen 8082 --upstream 18082 --idle 1200 -- WORKER CMD...   (serve-heretic.sh, LaunchAgent)

GET /health answers without waking the model. lmc refusal (exit 75) -> 503 with lmc's reason; nothing else is stopped.
"""
import argparse
import http.client
import json
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-connection", "host"}


def log(msg):
    print(f"{time.strftime('%F %T')} on_demand: {msg}", file=sys.stderr, flush=True)


class Worker:
    def __init__(self, cmd, port, idle):
        self.cmd, self.port, self.idle = cmd, port, idle
        self.cond = threading.Condition()  # guards proc/active/last: admission and idle stop never interleave
        self.proc, self.active, self.last, self.tail = None, 0, time.time(), deque(maxlen=20)

    def _up(self):
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            c.request("GET", "/health")
            return c.getresponse().status == 200
        except OSError:
            return False

    def _pump(self, stream):
        for line in stream:  # keep the worker's log in ours and remember lmc's refusal reason
            sys.stderr.write(line)
            self.tail.append(line.rstrip())
        sys.stderr.flush()

    def acquire(self):
        """Start the worker if needed and count one request in flight; returns an error text or None."""
        with self.cond:
            if (self.proc is None or self.proc.poll() is not None) and not self._up():
                # shortcut: a worker left over from a previous proxy is used (above) but never idle-stopped by us.
                log("starting worker")
                self.tail.clear()
                self.proc = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, text=True, errors="replace")
                threading.Thread(target=self._pump, args=(self.proc.stdout,), daemon=True).start()
                deadline = time.time() + 900
                while not self._up():
                    if self.proc.poll() is not None or time.time() > deadline:
                        time.sleep(0.2)  # let the pump read the last lines
                        why = [t for t in self.tail if t.startswith("lmc:")] or list(self.tail)[-3:]
                        if self.proc.poll() is None:
                            self.proc.terminate()
                        log(f"worker failed to start (exit {self.proc.poll()})")
                        return " | ".join(why) or f"worker exited {self.proc.returncode}"
                    time.sleep(0.5)
                log(f"worker pid {self.proc.pid} ready")
            self.active += 1
            return None

    def release(self):
        with self.cond:
            self.active -= 1
            self.last = time.time()

    def _slots_idle(self):
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request("GET", "/slots")
            return not any(s.get("is_processing") for s in json.load(c.getresponse()))
        except Exception:  # unknown state: never stop on a guess
            return False

    def reaper(self):
        while True:
            time.sleep(min(30, self.idle / 3))
            with self.cond:
                p = self.proc
                if (p is None or p.poll() is not None or self.active
                        or time.time() - self.last < self.idle or not self._slots_idle()):
                    continue
                log(f"idle {time.time() - self.last:.0f}s: stopping worker pid {p.pid}")
                p.terminate()
                try:
                    p.wait(60)
                except subprocess.TimeoutExpired:
                    log(f"worker pid {p.pid} still running 60 s after SIGTERM")


def make_handler(worker):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _forward(self):
            if self.path == "/health":
                return self._send(200, {"status": "ok"})
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            err = worker.acquire()
            if err:
                return self._send(503, {"error": {"message": f"model not started: {err}", "type": "unavailable"}})
            try:
                up = http.client.HTTPConnection("127.0.0.1", worker.port)  # no timeout: long generations are normal
                up.request(self.command, self.path, body,
                           {k: v for k, v in self.headers.items() if k.lower() not in HOP})
                r = up.getresponse()
                self.send_response(r.status)
                for k, v in r.getheaders():
                    if k.lower() not in HOP and k.lower() != "content-length":
                        self.send_header(k, v)
                self.end_headers()  # HTTP/1.0: the body ends when we close, so streamed (SSE) replies pass as-is
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError as e:
                log(f"forward {self.command} {self.path}: {type(e).__name__}: {e}")
            finally:
                worker.release()

        do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = _forward

        def log_message(self, format, *args):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, required=True)
    ap.add_argument("--upstream", type=int, required=True)
    ap.add_argument("--idle", type=float, default=1200)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("worker command required after --")
    worker = Worker(cmd, a.upstream, a.idle)
    threading.Thread(target=worker.reaper, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.listen), make_handler(worker))
    log(f"127.0.0.1:{a.listen} -> :{a.upstream} on demand, idle stop {a.idle:.0f}s")
    srv.serve_forever()


if __name__ == "__main__":
    main()
