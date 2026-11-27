"""Create or reuse the game and world Sprites, and prepare the game Sprite.

Run through scripts/up.sh, which loads .env first. Every step checks what
already exists before acting, so running it twice changes nothing.

Tokens (see .env.example):
  SPRITE_TOKEN       limited to Sprites named fsck-*. Required. Used for
                     everything here and copied to the game Sprite.
  SPRITE_SETUP_TOKEN full-access. Needed only once, to register the
                     OpenRouter connector. Never copied to a Sprite. Not
                     needed when FSCK_CONNECTOR_ID is already in .env.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from pathlib import Path

import httpx
from sprites import SpritesClient
from sprites.exceptions import NotFoundError

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from fsck import provision  # noqa: E402

API = "https://api.sprites.dev"
ENV_FILE = REPO / ".env"

# Where things live on the game Sprite, relative to its home directory.
REMOTE_ENV = ".fsck/env"


def need(name: str, why: str = "") -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"{name} is missing from .env.{' ' + why if why else ''} Add it, then run scripts/up.sh again.")
    return value


def step(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def ensure_game(client: SpritesClient, name: str):
    try:
        sprite = client.get_sprite(name)
        step(f"{name}: exists, reusing it")
        return sprite
    except NotFoundError:
        step(f"{name}: creating")
        return client.create_sprite(name, wait_for_capacity=True)


def ensure_world(client: SpritesClient, name: str, rebuild: bool):
    if rebuild:
        step(f"{name}: destroying it (--rebuild-world)")
        provision.destroy_world(client, name)
    try:
        sprite = client.get_sprite(name)
        step(f"{name}: exists, checking tools and agent user")
        provision.prepare_world(sprite)
        return sprite
    except NotFoundError:
        step(f"{name}: creating, installing tools, taking base checkpoint")
        return provision.create_world(client, name)


def ensure_connector(game_name: str) -> str:
    """Return the OpenRouter connector id, registering the key if needed.

    The access policy admits only the Sprite named like the game Sprite, so the
    world Sprite can never spend the key (tested: the world gets HTTP 403).
    """
    existing = os.environ.get("FSCK_CONNECTOR_ID", "").strip()
    if existing:
        step(f"OpenRouter connector: {existing} (from .env), reusing it")
        return existing

    setup_token = need(
        "SPRITE_SETUP_TOKEN",
        "Registering the OpenRouter connector needs a full-access token, once.",
    )
    openrouter_key = need("OPENROUTER_API_KEY")
    policy = {"name_prefix": game_name}
    headers = {"Authorization": f"Bearer {setup_token}"}
    with httpx.Client(base_url=API, headers=headers, timeout=30) as http:
        listing = http.get("/v1/oauth/connections")
        listing.raise_for_status()
        found = [c for c in listing.json().get("connections", []) if c.get("provider") == "openrouter"]
        if found:
            conn_id = found[0]["id"]
            step(f"OpenRouter connector: exists ({conn_id}), reusing it, setting access to {game_name}")
            http.put(f"/v1/oauth/connections/{conn_id}", json={"access_policy": policy}).raise_for_status()
        else:
            step("OpenRouter connector: creating")
            created = http.post(
                "/v1/oauth/connections/api_key",
                json={"provider": "openrouter", "api_key": openrouter_key, "access_policy": policy},
            )
            if created.status_code != 201:
                sys.exit(f"Creating the OpenRouter connector failed: HTTP {created.status_code}: {created.text}")
            conn_id = created.json()["connection"]["id"]

    with ENV_FILE.open("a") as env:
        env.write(f"FSCK_CONNECTOR_ID={conn_id}\n")
    step(f"Saved FSCK_CONNECTOR_ID to .env. SPRITE_SETUP_TOKEN and OPENROUTER_API_KEY are no longer needed")
    return conn_id


def run(sprite, script: str, timeout: float = 300) -> str:
    result = sprite.run("bash", "-lc", script, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        sys.exit(
            f"Command failed on {sprite.name} (exit {result.returncode}):\n  {script}\n"
            f"{(result.stderr or b'').decode(errors='replace')}"
        )
    return (result.stdout or b"").decode().strip()


def prepare_game(game, env: dict[str, str]) -> None:
    home = run(game, "printf %s \"$HOME\"")

    step(f"{game.name}: installing uv if missing")
    run(game, "command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh")

    step(f"{game.name}: writing ~/{REMOTE_ENV} (readable only by its owner)")
    env_text = "".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items())
    fs = game.filesystem("/")
    run(game, f"mkdir -p {home}/.fsck && chmod 700 {home}/.fsck")
    target = fs.path(f"{home}/{REMOTE_ENV}")
    target.write_text(env_text)
    target.chmod(0o600)



def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rebuild-world", action="store_true", help="destroy and recreate the world Sprite")
    args = parser.parse_args()

    token = need("SPRITE_TOKEN")
    org = os.environ.get("FLY_ORG", "").strip()
    game_name = os.environ.get("FSCK_GAME_SPRITE", "fsck-game")
    world_name = os.environ.get("FSCK_WORLD_SPRITE", "fsck-world")

    # Creating Sprites counts against a limited token's creation limit, so use
    # the setup token for it when there is one.
    setup_token = os.environ.get("SPRITE_SETUP_TOKEN", "").strip()
    client = SpritesClient(token=setup_token or token)
    game = ensure_game(client, game_name)
    world = ensure_world(client, world_name, rebuild=args.rebuild_world)
    connector_id = ensure_connector(game.name)

    prepare_game(
        game,
        {
            "SPRITE_TOKEN": token,
            "FLY_ORG": org,
            "FSCK_GAME_SPRITE": game.name,
            "FSCK_WORLD_SPRITE": world.name,
            "FSCK_CONNECTOR_ID": connector_id,
        },
    )

    step("Sprites ready. scripts/up.sh now runs scripts/push.sh to copy the code over")


if __name__ == "__main__":
    main()
