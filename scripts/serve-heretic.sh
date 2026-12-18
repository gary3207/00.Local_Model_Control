#!/bin/bash
# 8082 Qwen4-35B-A3B-Heretic (LaunchAgent com.hermes.local-heretic), 이미지·비디오 입력(mmproj) 켬. ADT 작업용.
# 로그인 시 가벼운 on_demand.py만 8082를 잡고, 첫 요청에서 `serve-heretic.sh worker`(내부 18082)를 lmc 승인으로 띄운다.
# 진행 중 요청 없이 20분(IDLE_S) 지나면 워커를 내려 lmc 예약 80 GiB(미측정 잠정값)를 돌려준다. lmc 거부 시 요청은 503 + 이유.
# 프록시 재기동: launchctl kickstart -k gui/$(id -u)/com.hermes.local-heretic   워커 즉시 종료: lmc stop <pid> (사용 중이면 거부)
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LMC="/Users/garylee/Hermes/Projects/00.Agent/00.Local_Model_Control/source/lmc.py"
D="$ROOT/models/Qwen4-35B-A3B-Heretic-GGUF"
PORT=8082 WORKER_PORT=18082
export PATH="/opt/homebrew/bin:$PATH"  # 비디오 입력의 ffmpeg/ffprobe: launchd 기본 PATH에 없음
if [ "${1:-}" != worker ]; then
  if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then echo "port $PORT already in use" >&2; exit 75; fi
  exec /usr/bin/python3 -I "$(dirname "$LMC")/scripts/on_demand.py" --listen $PORT --upstream $WORKER_PORT \
    --idle "${IDLE_S:-1200}" -- /bin/bash "$(dirname "$LMC")/scripts/serve-heretic.sh" worker
fi
if lsof -nP -iTCP:$WORKER_PORT -sTCP:LISTEN >/dev/null 2>&1; then echo "port $WORKER_PORT already in use" >&2; exit 75; fi
# 컨텍스트는 모델 최대 262,144, 출력 상한 없음(-n -1): 로컬이라 넉넉하게.
exec /usr/bin/python3 -I "$LMC" run heretic-qwen4 -- "$ROOT/bin/llama.cpp-qwen4/build/bin/llama-server" \
  -m "$D/Qwen4-35B-A3B-Heretic-Q4_K_M.gguf" --mmproj "$D/mmproj-Qwen4-35B-A3B-Heretic-BF16.gguf" \
  --host 127.0.0.1 --port $WORKER_PORT --jinja -np 1 -c 262144 -n -1 -ngl 999 --no-webui --media-path "$HOME"
