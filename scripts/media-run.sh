#!/bin/bash
# 미디어 작업 래퍼: 잠금 파일을 만든 뒤 명령을 실행하고, 종료 시 잠금을 반드시 제거한다.
# 사용: scripts/media-run.sh <명령> [인자...]
# 잠금은 이 래퍼로 시작한 작업(LTX 백엔드)에만 생긴다. jev-router가 이 파일이 있으면 로컬 위임을 피한다. 메모리 승인은 lmc가 한다.
set -u
LOCK="$HOME/.hermes/local-ai/media-busy"
if [ $# -eq 0 ]; then echo "usage: media-run.sh <command> [args...]" >&2; exit 64; fi
mkdir -p "$(dirname "$LOCK")"
if [ -e "$LOCK" ]; then echo "media-busy already held: $LOCK" >&2; exit 75; fi
# 명령 인자에는 인증 정보가 들어갈 수 있으므로 잠금에는 남기지 않는다.
echo "$$ $(date '+%Y-%m-%dT%H:%M:%S')" > "$LOCK"
trap 'rm -f "$LOCK"' EXIT INT TERM HUP
"$@"
