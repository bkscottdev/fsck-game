#!/usr/bin/env bash
# One command from a fresh clone to a working game:
#
#   ./setup.sh                  set up, or check and repair an existing setup
#   ./setup.sh --rebuild-world  also replace the world Sprite with a fresh one
#
# What you do by hand:
#   1. log in to Fly.io in your browser (only if the sprite CLI is not logged in)
#   2. paste a Sprites token limited to names starting with fsck-
#   3. paste your OpenRouter API key (only the first time)
# Everything else is automatic, and .env is written for you. Safe to run again:
# what already exists is reused.
set -euo pipefail
cd "$(dirname "$0")"

say()  { printf '\033[36m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[31msetup stopped:\033[0m %s\n' "$*" >&2; exit 1; }
yes_no() {   # yes_no "question"   (default yes)
  local answer
  read -r -p "$1 [Y/n] " answer
  [[ -z $answer || $answer == [Yy]* ]]
}

echo
printf '\033[1mfsck setup\033[0m  a game Sprite and a world Sprite on Fly.io\n\n'

# 1. Tools on this machine
for tool in git curl tar; do
  command -v "$tool" >/dev/null || fail "$tool is not installed. Install it with your package manager, then run ./setup.sh again."
done
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  yes_no "uv (the Python tool that runs setup) is not installed. Install it now?" \
    || fail "uv is needed. Install it from https://docs.astral.sh/uv/ and run ./setup.sh again."
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
if ! command -v sprite >/dev/null; then
  yes_no "The sprite CLI (Fly.io's tool for Sprites) is not installed. Install it now?" \
    || fail "The sprite CLI is needed. Install it from https://sprites.dev and run ./setup.sh again."
  curl -fsSL https://sprites.dev/install.sh | sh
  hash -r
  command -v sprite >/dev/null || fail "the sprite CLI was installed but is not on PATH. Open a new terminal and run ./setup.sh again."
fi
say "tools: git, curl, uv and sprite are installed"

# 2. Log in to Fly.io (browser), unless already logged in
if ! sprite org list 2>/dev/null | grep -qE '^[[:space:]]*[0-9]+\.'; then
  say "logging in to Fly.io: a browser window opens; approve the sprite CLI there"
  sprite login
fi

# 3. Secrets, .env, the connector, both Sprites (asks only for what is missing)
uv sync --quiet
uv run --quiet python scripts/setup.py "$@"

# 4. Code onto the game Sprite; tools and the base checkpoint on the world
scripts/push.sh

# 5. Lock the game Sprite's network (the world locked itself in step 3),
#    then prove that everything works
set -a; . ./.env; set +a
GAME=(sprite -o "$FLY_ORG" exec -s "$FSCK_GAME_SPRITE" --no-stdin --)
say "locking the game Sprite's network"
"${GAME[@]}" bash -lc 'cd ~/fsck && uv run --quiet python -m fsck.provision lock' 2>&1 | grep -v 'bind: warning'
say "checking the setup"
if "${GAME[@]}" bash -lc 'cd ~/fsck && uv run --quiet python -m fsck.provision check' 2>&1 | grep -v 'bind: warning'; then
  echo
  printf '\033[32mReady.\033[0m Play with:\n'
  echo "  scripts/play.sh                         (from this folder)"
  echo "  sprite -o $FLY_ORG console -s $FSCK_GAME_SPRITE   (from anywhere)"
else
  fail "a check failed (see FAIL above). Run ./setup.sh again; it repairs what it can."
fi
