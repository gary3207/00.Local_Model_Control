#!/bin/bash
# launchd checks every 120s; the backend itself must approve a safe shutdown.
set -u
ROOT="/Users/garylee/Hermes/Projects/00.Agent/00.Hermes/source/local-ai"
OUT_DIR="$HOME/Library/Application Support/LTXDesktop/outputs"
LOG="$ROOT/logs/ltx-backend.log"
IDLE_S="${IDLE_S:-1200}"
PROC_PATTERN='^[^ ]*python[0-9.]* [^ ]*ltx2_server\.py'
now() { date '+%F %T'; }

pgrep -f "$PROC_PATTERN" >/dev/null 2>&1 || exit 0
last=0
for f in "$LOG" "$OUT_DIR"/*.mp4; do
  [ -e "$f" ] || continue
  m=$(stat -f %m "$f") || exit 0
  [ "$m" -gt "$last" ] && last=$m
done
[ "$last" -gt 0 ] || exit 0
idle=$(( $(date +%s) - last ))
[ "$idle" -ge "$IDLE_S" ] || exit 0

result=$("$ROOT/scripts/ltx-backend.sh" stop 2>&1)
rc=$?
case "$rc" in
  0)  echo "$(now) idle=${idle}s: $result" ;;
  75) echo "$(now) keep: $result" ;;
  *)  echo "$(now) stop failed: $result" >&2; exit "$rc" ;;
esac
