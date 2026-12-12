#!/bin/bash
# Heretic 비전 모델 수동 기동: serve-heretic.sh 1  -> 8082 (Qwen4-35B-A3B-Heretic)
#                             serve-heretic.sh 4  -> 8083 (Qwen3.5-9B Defiant-Fable Heretic)
# 이미지·비디오 입력(mmproj) 켬. 메모리 승인은 lmc 프로필 heretic-qwen4 / heretic-9b (거부 시 exit 75).
# 종료: kill $(lsof -tiTCP:8082 -sTCP:LISTEN)   로그: logs/heretic-<포트>.log
# shortcut: 수동 기동이라 재부팅·크래시 후 자동 재시작 없음, 상주가 필요하면 LaunchAgent로 올린다.
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LMC="/Users/garylee/Hermes/Projects/00.Agent/00.Local_Model_Control/source/lmc.py"
case "${1:-}" in
  1) PORT=8082; PROFILE=heretic-qwen4; D="$ROOT/models/Qwen4-35B-A3B-Heretic-GGUF"
     MODEL="$D/Qwen4-35B-A3B-Heretic-Q4_K_M.gguf"; MMPROJ="$D/mmproj-Qwen4-35B-A3B-Heretic-BF16.gguf" ;;
  4) PORT=8083; PROFILE=heretic-9b; D="$ROOT/models/Qwen3.5-9B-Defiant-Fable-Heretic-GGUF"
     MODEL="$D/Qwen3.5-9B-The-Defiant-Fable-Uncnr-Heretic-NEO-MAX-Q4_K_M.gguf"; MMPROJ="$D/mmproj-BF16.gguf" ;;
  *) echo "usage: serve-heretic.sh 1|4" >&2; exit 64 ;;
esac
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then echo "port $PORT already in use" >&2; exit 75; fi
mkdir -p "$ROOT/logs"
# 컨텍스트는 모델 기본 최대 262,144, 출력 상한 없음(-n -1): 로컬이라 넉넉하게.
nohup /usr/bin/python3 -I "$LMC" run "$PROFILE" -- "$ROOT/bin/llama.cpp-qwen4/build/bin/llama-server" \
  -m "$MODEL" --mmproj "$MMPROJ" --host 127.0.0.1 --port $PORT --jinja -np 1 -c 262144 -n -1 \
  -ngl 999 --no-webui --media-path "$HOME" > "$ROOT/logs/heretic-$PORT.log" 2>&1 &
PID=$!
for _ in $(seq 1 180); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:$PORT/health)" = 200 ] && { echo "up on $PORT (pid $PID)"; exit 0; }
  kill -0 $PID 2>/dev/null || { echo "server exited; see logs/heretic-$PORT.log" >&2; tail -5 "$ROOT/logs/heretic-$PORT.log" >&2; exit 1; }
  sleep 2
done
echo "timeout waiting for $PORT" >&2; exit 1
