#!/bin/bash
# 8082 상주 서버(LaunchAgent com.hermes.local-heretic): Qwen4-35B-A3B-Heretic, 이미지·비디오 입력(mmproj) 켬.
# 메모리 승인은 lmc 프로필 heretic-qwen4(거부 시 exit 75, 로그 ~/.hermes/local-ai/lmc.log). 예약 80 GiB는 미측정 잠정값.
# 시작: launchctl kickstart gui/$(id -u)/com.hermes.local-heretic   종료: lmc stop <pid> (사용 중이면 거부)
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LMC="/Users/garylee/Hermes/Projects/00.Agent/00.Local_Model_Control/source/lmc.py"
D="$ROOT/models/Qwen4-35B-A3B-Heretic-GGUF"
export PATH="/opt/homebrew/bin:$PATH"  # 비디오 입력의 ffmpeg/ffprobe: launchd 기본 PATH에 없음
if lsof -nP -iTCP:8082 -sTCP:LISTEN >/dev/null 2>&1; then echo "port 8082 already in use" >&2; exit 75; fi
# 컨텍스트는 모델 최대 262,144, 출력 상한 없음(-n -1): 로컬이라 넉넉하게.
exec /usr/bin/python3 -I "$LMC" run heretic-qwen4 -- "$ROOT/bin/llama.cpp-qwen4/build/bin/llama-server" \
  -m "$D/Qwen4-35B-A3B-Heretic-Q4_K_M.gguf" --mmproj "$D/mmproj-Qwen4-35B-A3B-Heretic-BF16.gguf" \
  --host 127.0.0.1 --port 8082 --jinja -np 1 -c 262144 -n -1 -ngl 999 --no-webui --media-path "$HOME"
