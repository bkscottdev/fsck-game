#!/usr/bin/env bash
# Push the code, then run the live tests on the game Sprite against the world.
#   scripts/test-live.sh [pytest args...]
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f .env ]] && { set -a; . ./.env; set +a; }
scripts/push.sh "${FSCK_PUSH_ARGS:---no-world}"
args=$(printf '%q ' "$@")
sprite ${FLY_ORG:+-o "$FLY_ORG"} exec -s "${FSCK_GAME_SPRITE:-fsck-game}" --no-stdin -- \
  bash -lc "cd ~/fsck && uv run pytest -m live $args" 2>&1 | grep -v 'bind: warning'
exit "${PIPESTATUS[0]}"
