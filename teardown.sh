#!/usr/bin/env bash
# Remove what ./setup.sh created. Asks before each step.
#
#   ./teardown.sh
#
# Destroying a Sprite deletes it for good: its files, checkpoints and the
# game's saved progress (kept on the game Sprite). Your OpenRouter key stays
# valid at OpenRouter; only the copy held by the Sprites connector is removed.
set -euo pipefail
cd "$(dirname "$0")"

[[ -f .env ]] || { echo "No .env here: nothing was set up from this folder."; exit 0; }
set -a; . ./.env; set +a
# The sprite CLI would use this token instead of your login; deleting the
# connector needs the login's full access.
unset SPRITE_TOKEN
ORG=${FLY_ORG:?FLY_ORG missing from .env}
GAME=${FSCK_GAME_SPRITE:-fsck-game}
WORLD=${FSCK_WORLD_SPRITE:-fsck-world}

yes_no() {   # yes_no "question"   (default no)
  local answer
  read -r -p "$1 [y/N] " answer
  [[ $answer == [Yy]* ]]
}

echo "This removes the fsck game from organization $ORG."
for name in "$WORLD" "$GAME"; do
  if sprite -o "$ORG" list 2>/dev/null | grep -qw "$name"; then
    if yes_no "Destroy the Sprite $name? It cannot be undone."; then
      sprite -o "$ORG" destroy --force "$name"
      echo "  $name destroyed"
    fi
  else
    echo "  $name: not found, nothing to destroy"
  fi
done

if [[ -n ${FSCK_CONNECTOR_ID:-} ]] && yes_no "Delete the OpenRouter connector $FSCK_CONNECTOR_ID (the Sprites copy of your key)?"; then
  code=$(sprite -o "$ORG" api "/oauth/connections/$FSCK_CONNECTOR_ID" -- -s -o /dev/null -X DELETE -w '%{http_code}')
  if [[ $code == 2* ]]; then echo "  connector deleted"; else echo "  deleting the connector failed: HTTP $code"; fi
fi

if yes_no "Delete .env (your Sprites token and settings) from this folder?"; then
  rm -f .env
  echo "  .env deleted. Revoke the fsck- token at https://sprites.dev/account if you will not use it again."
fi
echo "Done."
