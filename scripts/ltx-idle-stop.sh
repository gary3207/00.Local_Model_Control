#!/bin/bash
# LTX 백엔드가 마지막 작업 후 IDLE_S초(기본 1200초=20분) 동안 쓰이지 않으면 종료해 GPU 메모리와 media-busy 잠금을 푼다.
# launchd(com.hermes.ltx-idle-stop)가 120초마다 실행하고 끝난다(상주 아님).
# 생성·다운로드 중이거나 상태를 알 수 없으면 절대 종료하지 않는다: 로그를 남기지 않는 긴 생성도 끝까지 유지.
# 판정: GET /api/generation/progress status=running(로딩·디노이즈·디코드·취소 정리 포함), 모델/LoRA 다운로드 session_id.
# 생성 중이 아닐 때만 최근 활동 시각(백엔드 로그, 최신 출력 영상 중 늦은 것)으로 유휴를 잰다.
set -u
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
OUT_DIR="$HOME/Library/Application Support/LTXDesktop/outputs"
LOG="$ROOT/logs/ltx-backend.log"
IDLE_S="${IDLE_S:-1200}"
LTX_PORT="${LTX_PORT:-41954}"
TOKEN_FILE="$HOME/.hermes/local-ai/ltx-token"
PROC_PATTERN='^[^ ]*python[0-9.]* [^ ]*ltx2_server\.py'
now() { date '+%F %T'; }

pgrep -f "$PROC_PATTERN" >/dev/null 2>&1 || exit 0   # 백엔드가 꺼져 있으면 할 일 없음

ltx_state() {  # 한 줄 출력: busy ... | idle ... | unknown ...
  /usr/bin/python3 -I - "$LTX_PORT" "$TOKEN_FILE" <<'EOF'
import json, sys, urllib.request
port, token_file = sys.argv[1], sys.argv[2]
def get(path):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)
try:
    token = open(token_file).read().strip()
    gen = get("/api/generation/progress")
    if gen["status"] == "running":
        print(f"busy generation phase={gen.get('phase')} step={gen.get('currentStep')}/{gen.get('totalSteps')}")
        sys.exit()
    for path in ("/api/models/download/active", "/api/loras/download/active"):
        if get(path).get("session_id"):
            print(f"busy download {path}")
            sys.exit()
    print(f"idle status={gen['status']}")
except Exception as e:  # 상태를 모르면 유지
    print(f"unknown {type(e).__name__}: {e}")
EOF
}

state="$(ltx_state)"
case "$state" in idle*) ;; *) echo "$(now) keep: $state"; exit 0 ;; esac

last=0
for f in "$LOG" "$OUT_DIR"/*.mp4; do
  [ -e "$f" ] || continue
  m=$(stat -f %m "$f"); [ "$m" -gt "$last" ] && last=$m
done
idle=$(( $(date +%s) - last ))
if [ "$idle" -lt "$IDLE_S" ]; then
  echo "$(now) keep: recent activity idle=${idle}s < ${IDLE_S}s ($state)"; exit 0
fi
state="$(ltx_state)"   # 종료 직전 재확인
case "$state" in idle*) ;; *) echo "$(now) keep: $state"; exit 0 ;; esac
echo "$(now) idle=${idle}s >= ${IDLE_S}s ($state), stopping LTX backend"
"$ROOT/scripts/ltx-backend.sh" stop
