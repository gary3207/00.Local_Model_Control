#!/bin/bash
# 8081 모델 교대: llm-switch.sh status | qwen4  (모델 추가 시 file_of·case에 등록)
# 순서: 작업 중이면 거부 → bootout → 이전 프로세스·포트 해제 대기 → 상태 파일 → bootstrap(serve-qwen4.sh가 lmc 메모리 승인) → /health → /props 확인.
# 실패하면 이전 모델로 되돌린다. 종료 코드 75 = 거부(아무것도 바꾸지 않음).
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
STATE="$HOME/.hermes/local-ai/llm-model"
LABEL="com.hermes.local-qwen4"; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"; DOMAIN="gui/$(id -u)"

file_of() { case "$1" in qwen4) echo Qwen4-35B-A3B ;; esac; }
loaded() {
  curl -fsS -m 5 http://127.0.0.1:8081/v1/models 2>/dev/null |
    /usr/bin/python3 -c 'import json,sys;print(json.load(sys.stdin)["data"][0]["id"])' 2>/dev/null
}

start() {  # $1 = target; 0 = 기동·확인 성공
  echo "$1" > "$STATE"
  launchctl bootstrap "$DOMAIN" "$PLIST" || return 1
  for _ in $(seq 1 180); do
    sleep 2
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8081/health)" = 200 ] && break
    launchctl list "$LABEL" 2>/dev/null | grep -q '"PID"' || { echo "server exited (guard refusal or crash), see logs/qwen-server.log" >&2; return 1; }
  done
  loaded | grep -q "$(file_of "$1")"
}

case "${1:-}" in
  status) p="$(loaded)"; case "$p" in *Qwen4-35B-A3B*) echo qwen4 ;; '') echo none ;; *) echo "unknown $p" ;; esac; exit 0 ;;
  qwen4) ;;
  *) echo "usage: llm-switch.sh status|qwen4" >&2; exit 64 ;;
esac
want="$1"
[ "$(bash "$0" status)" = "$want" ] && { echo "already $want"; exit 0; }
curl -s -m 5 http://127.0.0.1:8081/slots | grep -q '"is_processing":true' && { echo "slot busy; refusing to switch" >&2; exit 75; }
prev=qwen4

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
# 이전 서버 종료·포트 해제만 기다린다. 메모리 판단은 다음 기동 때 lmc가 한다(LLM 자리는 항상 예약되어 있음).
for _ in $(seq 1 120); do
  pgrep -f '^[^ ]*/llama-server .*Qwen4-35B-A3B-GGUF/' >/dev/null || lsof -nP -iTCP:8081 -sTCP:LISTEN >/dev/null || break
  sleep 1
done
if pgrep -f '^[^ ]*/llama-server .*Qwen4-35B-A3B-GGUF/' >/dev/null || lsof -nP -iTCP:8081 -sTCP:LISTEN >/dev/null; then echo "old server or port still running; not starting $want" >&2
elif start "$want"; then echo "switched to $want"; exit 0
else echo "start of $want failed (see logs/qwen-server.log, ~/.hermes/local-ai/lmc.log)" >&2; fi
echo "restoring $prev" >&2
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null; sleep 3
start "$prev" && echo "restored $prev" >&2
exit 1
