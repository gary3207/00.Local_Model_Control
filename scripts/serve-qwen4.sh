#!/bin/bash
# 8081 상주 서버(LaunchAgent com.hermes.local-qwen4). 모델은 ~/.hermes/local-ai/llm-model이 고른다(현재 qwen4만, 2026-12-12 Qwen3.8 삭제).
# llama.cpp b13146, 127.0.0.1:8081, 슬롯 1개, 추측 디코딩 off. CTX/출력 상한은 모델별(아래 case). 교대는 llm-switch.sh로만 한다.
# 사용: serve-qwen4.sh (LaunchAgent). 메모리 승인은 lmc(00.Local_Model_Control)가 한다: 거부 시 exit 75, 로그 ~/.hermes/local-ai/lmc.log
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LMC="/Users/garylee/Hermes/Projects/00.Agent/00.Local_Model_Control/source/lmc.py"
# launchd's default PATH omits Homebrew's ffmpeg and ffprobe, required for video input.
export PATH="/opt/homebrew/bin:$PATH"
TARGET="$(cat "$HOME/.hermes/local-ai/llm-model" 2>/dev/null)"
# 출력 상한: 모델 카드 권장(추론 262,144 + 최종 131,072 = 393,216). 입력+출력은 CTX를 넘지 못한다.
case "$TARGET" in
  *) PROFILE=qwen4  # lmc profiles.json 이름
     MODEL="$ROOT/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
     EXTRA=(--lora "$ROOT/models/Qwen4-35B-A3B-GGUF/qwen4-35b-a3b-multilingual-fix.gguf"
            --mmproj "$ROOT/models/Qwen4-35B-A3B-GGUF/mmproj-Qwen4-35B-A3B-Q8_0.gguf")
     CTX="${CTX:-524288}"; NPRED="${NPRED:-393216}" ;;  # 입력 약 131k + 권장 출력 393k
esac
if lsof -nP -iTCP:8081 -sTCP:LISTEN >/dev/null 2>&1; then echo "port 8081 already in use; refusing to start" >&2; exit 75; fi
# 다른 포트에 수동으로 띄운 llama-server가 있으면 두 모델이 겹치므로 거부.
if pgrep -f '^[^ ]*/llama-server ' >/dev/null 2>&1; then echo "another llama-server running; refusing to start" >&2; exit 75; fi
exec /usr/bin/python3 -I "$LMC" run "$PROFILE" -- "$ROOT/bin/llama.cpp-b13146/build/bin/llama-server" -m "$MODEL" \
  --host 127.0.0.1 --port 8081 --jinja -np 1 -c "$CTX" -n "$NPRED" \
  --spec-type none -ngl 999 --no-webui "${EXTRA[@]}"
