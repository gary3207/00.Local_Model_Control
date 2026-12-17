#!/bin/bash
# LTX 백엔드 시작/상태/종료 통합 스크립트 (맥 전용, LTX Desktop 앱 없이 ltx2_server.py 직접 실행)
# 사용: scripts/ltx-backend.sh start | status | stop
# start: 잠금(media-run.sh) 하에 백엔드 기동 → health 확인
# stop : 백엔드 종료 → 잠금 해제 확인
set -u
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
LTX_DIR="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/ltx-desktop/backend"
TOKEN_FILE="$HOME/.hermes/local-ai/ltx-token"
LOG="$ROOT/logs/ltx-backend.log"
LTX_PORT=41954
LMC="/Users/garylee/Hermes/Projects/00.Agent/00.Local_Model_Control/source/lmc.py"
# 백엔드 python만 맞춘다. lmc 래퍼(argv에 ltx2_server.py가 들어 있음)는 /usr/bin/python3 -I로 시작해 제외된다.
PROC_PATTERN='^[^ ]*python[0-9.]* [^ ]*ltx2_server\.py'

health() { curl -s -o /dev/null -w "%{http_code}" --max-time 3 "http://127.0.0.1:$LTX_PORT/health"; }
running() { pgrep -f "$PROC_PATTERN" >/dev/null 2>&1; }

ensure_token() {
  umask 077; mkdir -p "$(dirname "$TOKEN_FILE")"
  [ -s "$TOKEN_FILE" ] || python3 -c "import secrets;print(secrets.token_urlsafe(32))" > "$TOKEN_FILE"
}

cmd_status() {
  if running; then echo "backend: running (pid $(pgrep -f "$PROC_PATTERN" | head -1))"; else echo "backend: stopped"; fi
  echo "ltx health: $(health)  (401=up but needs token, 200=up with token check, 000=down)"
  [ -e "$HOME/.hermes/local-ai/media-busy" ] && echo "lock: present" || echo "lock: none"
}

cmd_start() {
  if running; then echo "backend already running"; cmd_status; return 0; fi
  ensure_token
  # 잠금 하에 백엔드 기동 (래퍼가 jev-router용 media-busy를 잡고 종료 시 해제). 메모리 승인은 lmc가 한다(거부 시 75).
  cd "$LTX_DIR" || return 1
  PATH="$PWD/.venv/bin:$PATH" \
    LTX_APP_DATA_DIR="$HOME/Library/Application Support/LTXDesktop" \
    LTX_PORT="$LTX_PORT" LTX_AUTH_TOKEN="$(cat "$TOKEN_FILE")" \
    nohup "$ROOT/scripts/media-run.sh" /usr/bin/python3 -I "$LMC" run ltx -- .venv/bin/python ltx2_server.py > "$LOG" 2>&1 &
  local pid=$!
  # health 대기 (토큰 없이 401이면 기동 완료). 래퍼가 끝나면(lmc 거부·기동 실패) 바로 알린다.
  for i in $(seq 1 60); do
    [ "$(health)" = "401" ] || [ "$(health)" = "200" ] && break
    kill -0 "$pid" 2>/dev/null || { echo "backend did not start:" >&2; tail -3 "$LOG" >&2; return 75; }
    sleep 3
  done
  grep -m1 "picked=" "$LOG" | cut -c1-160
  cmd_status
}

cmd_stop() {
  # pgrep prints only numeric PIDs; lmc rechecks process identity before requesting shutdown.
  set -- $(pgrep -f "$PROC_PATTERN")
  if [ "$#" -gt 0 ]; then
    /usr/bin/python3 -I "$LMC" stop "$@" || return $?
  fi
  running && { echo "backend still running" >&2; return 1; }
  # 래퍼가 종료되면서 잠금을 지우는지 확인
  sleep 2
  [ -e "$HOME/.hermes/local-ai/media-busy" ] && { echo "lock still present" >&2; return 1; }
  echo "backend: stopped, lock released"
}

case "${1:-}" in
  start) cmd_start ;;
  status) cmd_status ;;
  stop) cmd_stop ;;
  *) echo "usage: $0 start|status|stop" >&2; exit 64 ;;
esac
