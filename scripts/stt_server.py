#!/usr/bin/python3 -I
"""Resident STT: keep one transcribe.cpp model loaded and serve 127.0.0.1 requests one at a time.

  stt_server.py --port 8090 -m MODEL.gguf      (started by LaunchAgent com.hermes.local-stt via `lmc run stt-server`)

GET  /status      {"busy": bool, "model": path}            (lmc stop refuses while busy)
POST /transcribe  {"wav", "model", "language", "style"} -> {"out": transcribe-cli style stdout, "text", "status"}
A request for another model gets 409, so the caller falls back to a one-shot transcribe-cli.
"""
import argparse
import array
import json
import os
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCAL_AI = Path.home() / "Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
TC = LOCAL_AI / "bin/transcribe.cpp"


def read_pcm(path):
    """16 kHz mono 16-bit WAV -> float32 samples (what transcribe-cli is fed by PLAUD and the Hermes STT command)."""
    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise ValueError("need 16 kHz mono 16-bit PCM WAV")
        ints = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder != "little":
        ints.byteswap()
    return array.array("f", (x / 32768 for x in ints))


def cli_output(status, result):
    """Same lines transcribe-cli prints, so existing parsers (PLAUD parse_words) read it unchanged."""
    lines = [f"run: {status}"]
    if result is not None:
        lines.append(f"text: {result.text or '(empty)'}")
        lines.append(f"words: {len(result.words)}")
        lines += [f"  [{w.t0_ms / 1000:7.2f} -> {w.t1_ms / 1000:7.2f}] {w.text}" for w in result.words]
    return "\n".join(lines) + "\n"


def transcribe(session, errors, req):
    """-> (status, result). A truncated/aborted run keeps its partial transcript, like transcribe-cli."""
    try:
        return "ok", session.run(read_pcm(req["wav"]), language=req.get("language") or None,
                                 timestamps="word", transcript_style=req.get("style") or "default")
    except (errors.OutputTruncated, errors.Aborted) as e:
        return str(e), e.partial_result


def make_handler(session, errors, model_path):
    lock = threading.Lock()  # one model, one inference at a time (transcribe.h)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != "/status":
                return self.reply(404, {"error": "not found"})
            self.reply(200, {"busy": lock.locked(), "model": model_path})

        def do_POST(self):
            if self.path != "/transcribe":
                return self.reply(404, {"error": "not found"})
            try:
                req = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 16)))
                if os.path.realpath(req.get("model") or model_path) != model_path:
                    return self.reply(409, {"error": "different model", "model": model_path})
                with lock:
                    status, result = transcribe(session, errors, req)
            except Exception as e:  # bad WAV/JSON or a model error: the caller falls back to transcribe-cli
                return self.reply(500, {"error": f"{type(e).__name__}: {e}"})
            self.reply(200, {"status": status, "text": result.text if result else "", "out": cli_output(status, result)})

        def log_message(self, format, *args):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("-m", "--model", required=True)
    args = ap.parse_args()
    os.environ.setdefault("TRANSCRIBE_LIBRARY", str(TC / "build-shared/src/libtranscribe.dylib"))
    sys.path.insert(0, str(TC / "bindings/python/src"))
    import transcribe_cpp
    from transcribe_cpp import errors
    transcribe_cpp.set_log_callback(lambda level, msg: level == 3 and print(msg, file=sys.stderr, flush=True))
    model_path = os.path.realpath(args.model)
    session = transcribe_cpp.Model(model_path).session()
    # shortcut: any local process may ask it to read a WAV path this user can read; fine on a single-user Mac.
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(session, errors, model_path))
    print(f"stt_server: {model_path} on 127.0.0.1:{args.port}", file=sys.stderr, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
