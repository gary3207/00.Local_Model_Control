#!/usr/bin/python3 -I
"""Transcribe a 16 kHz mono WAV with the resident STT server, or a one-shot transcribe-cli under lmc when the
server is down, busy with another model, or fails. Prints transcribe-cli style output either way.

  stt_client.py -m MODEL.gguf [-l ko] [--style verbatim] [-o TEXT_OUT] [--cli transcribe-cli] audio.wav

Exit: 0 ok, 1 partial/failed run (words may still be printed), 75 lmc refused the one-shot fallback.
"""
import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
LMC = HERE.parent / "lmc.py"
CLI = Path.home() / "Hermes/Projects/00.Agent/00.Hermes/source/local-ai/bin/transcribe.cpp/build/bin/transcribe-cli"
PORT = int(os.environ.get("STT_PORT", "8090"))


def via_server(args):
    body = json.dumps({"wav": os.path.abspath(args.wav), "model": os.path.abspath(args.model),
                       "language": args.language, "style": args.style}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/transcribe", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3600) as r:
        return json.load(r)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("-m", "--model", required=True)
    ap.add_argument("-l", "--language", default="ko")
    ap.add_argument("--style", default="verbatim")
    ap.add_argument("-o", "--output")
    ap.add_argument("--cli", default=str(CLI))
    ap.add_argument("wav")
    args = ap.parse_args(argv)
    try:
        res = via_server(args)
    except Exception:  # down, stopped for a bigger model, other model (409), or error (500): one-shot instead
        cmd = ["/usr/bin/python3", "-I", str(LMC), "run", "stt", "--", args.cli, "-q", "-m", args.model,
               "-l", args.language, "--timestamps", "word", "--style", args.style]
        cmd += (["-o", args.output] if args.output else []) + [args.wav]
        os.execv(cmd[0], cmd)
    sys.stdout.write(res["out"])
    if args.output:
        Path(args.output).write_text(res["text"], encoding="utf-8")
    return 0 if res["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
