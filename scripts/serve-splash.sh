#!/bin/bash
# 8081 Splash 1.8.1: LaunchAgent 진입점은 serve-qwen4.sh. LMC 예약은 Splash 프런트엔드 PID에 귀속.
set -eu
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LMC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/lmc.py"
SPLASH="$ROOT/bin/splash-1.8.1/splash"
DRAFT="$HOME/.cache/huggingface/hub/models--incoai--Qwen4-35B-A3B-DFlash2/snapshots/c5a9152602aa9af9165e518f1df3aa09688217fe"
port=8081
model="$ROOT/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
lora="$ROOT/models/Qwen4-Multilingual-Fix-LoRA-v2.0/peft"
if /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port $port already in use; refusing to start" >&2
  exit 75
fi
exec /usr/bin/python3 -I "$LMC" run splash-qwen4 -- "$SPLASH" serve \
  --model unsloth/Qwen4-35B-A3B-GGUF --model-dir "$model" --draft-model "$DRAFT" \
  --served-model-name Qwen4-35B-A3B --announce-served-name --host 127.0.0.1 --port "$port" \
  --no-webui --max-memory 72G --max-context "${CTX:-1000000}" --max-concurrent-requests 1 \
  --lora "$lora" --language-only
