#!/usr/bin/env bash
# Create (or reuse) the game and world Sprites and prepare the game Sprite.
# Safe to run again: anything that already exists is reused.
#
#   scripts/up.sh                  create or reuse both Sprites
#   scripts/up.sh --rebuild-world  destroy the world Sprite and create a fresh one
#
# Reads .env in the repo root: SPRITE_TOKEN, OPENROUTER_API_KEY, FLY_ORG.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ ! -f .env ]]; then
  echo "No .env file in $(pwd). Create one with SPRITE_TOKEN and OPENROUTER_API_KEY, then run this again." >&2
  exit 1
fi
set -a; . ./.env; set +a

uv run python scripts/up.py "$@"
scripts/push.sh

org_flag=${FLY_ORG:+ -o $FLY_ORG}
echo
echo "Run the platform probe with:"
echo "  sprite$org_flag exec -s ${FSCK_GAME_SPRITE:-fsck-game} -- bash -lc 'cd ~/fsck && uv run scripts/probe.py'"
