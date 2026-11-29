#!/usr/bin/env bash
# Start the game on the game Sprite, in this terminal.
#
#   scripts/play.sh              a menu: challenge or adventure
#   scripts/play.sh --challenge  resume a run, or start one (no menu)
#   scripts/play.sh --new        start a new run (no menu)
#   scripts/play.sh --adventure  adventure mode (no menu)
#   scripts/play.sh --no-lessons --explore ...   (any fsck-game option)
#
# Why TERM is changed: in terminal mode the sprite CLI first asks the terminal
# for its background colour and waits up to 5 seconds for an answer that many
# terminals never send. With a tmux terminal type it skips that question
# (measured 28 Nov: 5.7 s -> 0.7 s before the loading screen). The game keeps
# full colour: COLORTERM=truecolor is passed through.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f .env ]] && { set -a; . ./.env; set +a; }

args=""
(( $# )) && args=$(printf '%q ' "$@")   # with no options, printf would still print an empty '' word
export TERM=tmux-256color
export COLORTERM=${COLORTERM:-truecolor}
# bash -c, not -lc: the login files only print warnings about line editing.
exec sprite ${FLY_ORG:+-o "$FLY_ORG"} exec -s "${FSCK_GAME_SPRITE:-fsck-game}" --tty -- \
  bash -c "export PATH=\$HOME/.local/bin:\$PATH; cd ~/fsck && exec uv run --quiet fsck-game $args"
