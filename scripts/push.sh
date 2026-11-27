#!/usr/bin/env bash
# Copy this checkout to the game Sprite, install its dependencies there, and
# bring the world Sprite up to date (tools, agent user, reporter, base checkpoint).
#
#   scripts/push.sh             push and prepare the world
#   scripts/push.sh --no-world  push only (faster, when world/ is unchanged)
#
# Run scripts/up.sh once first; it creates the Sprites and ~/.fsck/env.
set -euo pipefail
cd "$(dirname "$0")/.."

[[ -f .env ]] && { set -a; . ./.env; set +a; }
GAME=${FSCK_GAME_SPRITE:-fsck-game}
SPRITE=(sprite ${FLY_ORG:+-o "$FLY_ORG"} exec -s "$GAME" --no-stdin)
SPRITE_IN=(sprite ${FLY_ORG:+-o "$FLY_ORG"} exec -s "$GAME" --stdin)

prepare_world=true
[[ ${1:-} == --no-world ]] && prepare_world=false

# Every file git would track (committed or not), minus ignored ones.
mapfile -t files < <(git ls-files --cached --others --exclude-standard)
echo "==> copying ${#files[@]} files to $GAME:~/fsck"

# Unpack into a fresh directory, keep the old virtualenv, then swap, so files
# deleted here are deleted there too.
tar -czf - "${files[@]}" | "${SPRITE_IN[@]}" -- bash -c '
  set -e
  rm -rf ~/fsck.new && mkdir -p ~/fsck.new && tar -xzf - -C ~/fsck.new
  [ -d ~/fsck/.venv ] && mv ~/fsck/.venv ~/fsck.new/.venv
  rm -rf ~/fsck && mv ~/fsck.new ~/fsck'

echo "==> uv sync on $GAME"
"${SPRITE[@]}" -- bash -lc 'cd ~/fsck && uv sync --quiet' 2>&1 | grep -v 'bind: warning' || true

if $prepare_world; then
  echo "==> preparing the world from $GAME"
  "${SPRITE[@]}" -- bash -lc 'cd ~/fsck && uv run --quiet python -m fsck.provision prepare' 2>&1 | grep -v 'bind: warning'
fi
echo "==> done"
