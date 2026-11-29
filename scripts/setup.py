"""Interactive setup, run by ./setup.sh after the sprite CLI is installed and
logged in. Asks only for what it cannot find, checks every answer, writes
.env for you, and creates or reuses everything. Safe to run again.

What it asks for (only when missing):
  - which Fly.io organization to use (only if you belong to several)
  - a Sprites API token limited to Sprite names starting with fsck-
    (the only token that goes on the game Sprite)
  - your OpenRouter API key (only if no OpenRouter connector exists yet);
    it is handed to the Sprites connector, which stores it encrypted.
    It is never written to .env or put on a Sprite.

Full-access steps (creating Sprites, registering the connector) go through
your `sprite login`, via `sprite api` and `sprite create`.
"""

from __future__ import annotations

import argparse
import getpass
import os
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from fsck import provision  # noqa: E402

API = "https://api.sprites.dev/v1"
ENV_FILE = REPO / ".env"
REMOTE_ENV = ".fsck/env"     # on the game Sprite, relative to its home
TOKEN_PAGE = "https://sprites.dev/account"
OPENROUTER_KEYS = "https://openrouter.ai/keys"

BOLD, CYAN, GREEN, RED, DIM, RESET = "\033[1m", "\033[36m", "\033[32m", "\033[31m", "\033[2m", "\033[0m"


def step(msg: str) -> None:
    print(f"{CYAN}==>{RESET} {msg}", flush=True)


def fail(msg: str) -> None:
    sys.exit(f"{RED}setup stopped:{RESET} {msg}")


# ---------------------------------------------------------------- .env


def read_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)=(.*)$", line)
            if m:
                value = m.group(2).strip()
                try:
                    value = shlex.split(value)[0] if value else ""
                except ValueError:
                    pass
                out[m.group(1)] = value
    return out


def write_env(env: dict[str, str]) -> None:
    """Write .env (readable only by you). Keeps any other keys already there."""
    lines = ["# Written by ./setup.sh. Never committed (.gitignore).", ""]
    notes = {
        "FLY_ORG": "Fly.io organization your Sprites live in",
        "SPRITE_TOKEN": "Sprites token limited to names starting with fsck- (also on the game Sprite)",
        "FSCK_CONNECTOR_ID": "OpenRouter connector: the Sprites API holds the key, encrypted",
        "FSCK_GAME_SPRITE": "Sprite that runs the game",
        "FSCK_WORLD_SPRITE": "Sprite the game defends (the player's commands run here)",
    }
    for key, value in env.items():
        if key in notes:
            lines.append(f"# {notes[key]}")
        lines.append(f"{key}={shlex.quote(value)}")
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)


# ---------------------------------------------------------------- the sprite CLI


def sprite_cli(org: str, *args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["sprite", "-o", org, *args]
    # The CLI uses a SPRITE_TOKEN in the environment instead of your login;
    # these calls need the login's full access (found 29 Nov: HTTP 403).
    env = {k: v for k, v in os.environ.items() if k not in ("SPRITE_TOKEN", "SPRITE_API_TOKEN")}
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=600, env=env)
    if check and r.returncode != 0:
        fail(f"`{' '.join(cmd[:5])} …` exited {r.returncode}: {(r.stderr or r.stdout).strip()[:400]}")
    return r


def sprite_api(org: str, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    """An API call with the full access of your `sprite login`. The body goes
    through standard input, so secrets never appear in the process list."""
    args = ["api", path, "--", "-s", "-X", method, "-w", "\n%{http_code}"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
    r = sprite_cli(org, *args, stdin=json.dumps(body) if body is not None else None, check=False)
    text, _, code = r.stdout.rstrip().rpartition("\n")
    return (int(code) if code.isdigit() else 0), text


def logged_in_orgs() -> list[str]:
    r = subprocess.run(["sprite", "org", "list"], capture_output=True, text=True, timeout=60)
    return re.findall(r"^\s*\d+\.\s+(\S+)", r.stdout, flags=re.M)


def choose_org(env: dict[str, str]) -> str:
    orgs = logged_in_orgs()
    if not orgs:
        fail("the sprite CLI is not logged in. Run: sprite login   then ./setup.sh again.")
    if env.get("FLY_ORG") in orgs:
        step(f"Organization: {env['FLY_ORG']} (from .env)")
        return env["FLY_ORG"]
    if len(orgs) == 1:
        step(f"Organization: {orgs[0]}")
        return orgs[0]
    print("You belong to several organizations:")
    for i, o in enumerate(orgs, 1):
        print(f"  {i}. {o}")
    while True:
        pick = input(f"Which one should hold the game's Sprites? [1-{len(orgs)}]: ").strip()
        if pick.isdigit() and 1 <= int(pick) <= len(orgs):
            return orgs[int(pick) - 1]


# ---------------------------------------------------------------- secrets


def token_status(token: str) -> str:
    """'restricted', 'full' or 'bad' (does not work)."""
    headers = {"Authorization": f"Bearer {token}"}
    try:
        if httpx.get(f"{API}/sprites", headers=headers, timeout=30).status_code != 200:
            return "bad"
        conns = httpx.get(f"{API}/oauth/connections", headers=headers, timeout=30).status_code
    except httpx.HTTPError:
        return "bad"
    return "full" if conns == 200 else "restricted"


def ask_sprite_token(env: dict[str, str]) -> str:
    token = env.get("SPRITE_TOKEN", "")
    if token and token_status(token) != "bad":
        step("Sprites token: found in .env, it works")
        return token
    print(f"""
{BOLD}A Sprites API token for the game{RESET}
The game Sprite uses this token to run commands on the world Sprite, take
checkpoints and restore them. Limit it to Sprites whose names start with
fsck-, so it cannot touch your other Sprites.

  1. Open {TOKEN_PAGE}
  2. Create an API token, limited to Sprite names starting with: fsck-
  3. Copy it and paste it here (it is not shown as you type).
""")
    while True:
        token = getpass.getpass("Sprites token: ").strip()
        status = token_status(token) if token else "bad"
        if status == "bad":
            print(f"{RED}That token did not work{RESET} (the Sprites API refused it). Check it was copied whole, "
                  "then paste it again, or press Ctrl+C to stop.")
            continue
        if status == "full":
            print("This token has full access to your organization. The game Sprite would hold it, so anyone "
                  "with a shell there could use it on all your Sprites.")
            if input("Use it anyway? [y/N]: ").strip().lower() != "y":
                continue
        step(f"Sprites token: works ({status})")
        return token


def openrouter_key_ok(key: str) -> bool:
    try:
        return httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"},
                         timeout=30).status_code == 200
    except httpx.HTTPError:
        return False


def ensure_connector(org: str, env: dict[str, str], game_name: str) -> str:
    """The OpenRouter connector's id. Only the game Sprite may use it
    (the world Sprite gets HTTP 403: tested 27 Nov)."""
    code, text = sprite_api(org, "GET", "/oauth/connections")
    if code != 200:
        fail(f"could not list connectors (HTTP {code}). Is `sprite login` for {org} still valid? "
             f"Run: sprite login   then ./setup.sh again.")
    found = [c for c in json.loads(text).get("connections", []) if c.get("provider") == "openrouter"]
    policy = {"access_policy": {"name_prefix": game_name}}
    for conn in found:
        if conn["id"] == env.get("FSCK_CONNECTOR_ID") or len(found) == 1:
            sprite_api(org, "PUT", f"/oauth/connections/{conn['id']}", policy)
            step(f"OpenRouter connector: reusing {conn['id']}, usable only by {game_name}")
            return conn["id"]
    print(f"""
{BOLD}Your OpenRouter API key{RESET}
The AI characters (the agent, Init, the quest writer) use OpenRouter.
Create a key at {OPENROUTER_KEYS} and paste it here (not shown as you type).
It goes straight to the Sprites connector, which stores it encrypted. It is
not written to .env and never put on a Sprite.
""")
    while True:
        key = getpass.getpass("OpenRouter key: ").strip()
        if key and openrouter_key_ok(key):
            break
        print(f"{RED}OpenRouter refused that key.{RESET} Check it was copied whole, then paste it again.")
    code, text = sprite_api(org, "POST", "/oauth/connections/api_key",
                            {"provider": "openrouter", "api_key": key, **policy})
    if code != 201:
        fail(f"creating the OpenRouter connector failed: HTTP {code}: {text[:300]}")
    conn_id = json.loads(text)["connection"]["id"]
    step(f"OpenRouter connector: created {conn_id}, usable only by {game_name}")
    return conn_id


# ---------------------------------------------------------------- Sprites


def ensure_sprite(org: str, client, name: str):
    """Reuse the Sprite, or create it with your login (not the fsck- token:
    that token may create only 2 Sprites in its life, kept for rebuilds)."""
    from sprites.exceptions import NotFoundError

    try:
        sprite = client.get_sprite(name)
        step(f"{name}: exists, reusing it")
        return sprite, False
    except NotFoundError:
        step(f"{name}: creating (about a minute)")
        sprite_cli(org, "create", "--skip-console", name)
        return client.get_sprite(name), True


def run_on(sprite, script: str, timeout: float = 300) -> str:
    result = sprite.run("bash", "-lc", script, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        fail(f"command failed on {sprite.name} (exit {result.returncode}): {script}\n"
             f"{(result.stderr or b'').decode(errors='replace')[:400]}")
    return (result.stdout or b"").decode().strip()


AUTOSTART = """
# fsck: `sprite console` opens the game. FSCK_SHELL=1 sprite console gives a plain shell.
if [[ $- == *i* && -z "${FSCK_SHELL:-}" && -z "${FSCK_STARTED:-}" && -d ~/fsck ]]; then
  export FSCK_STARTED=1 PATH=$HOME/.local/bin:$PATH
  cd ~/fsck && uv run --quiet fsck-game
fi
"""


def prepare_game(game, env: dict[str, str]) -> None:
    home = run_on(game, 'printf %s "$HOME"')
    step(f"{game.name}: installing uv if missing")
    run_on(game, "command -v uv >/dev/null || [ -x ~/.local/bin/uv ] || curl -LsSf https://astral.sh/uv/install.sh | sh")
    step(f"{game.name}: writing ~/{REMOTE_ENV} (readable only by its owner)")
    run_on(game, f"mkdir -p {home}/.fsck && chmod 700 {home}/.fsck")
    target = game.filesystem("/").path(f"{home}/{REMOTE_ENV}")
    target.write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()))
    target.chmod(0o600)
    step(f"{game.name}: `sprite console` will open the game")
    run_on(game, f"grep -q 'fsck: `sprite console` opens the game' ~/.bashrc || "
                 f"printf %s {shlex.quote(AUTOSTART)} >> ~/.bashrc")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rebuild-world", action="store_true", help="destroy and recreate the world Sprite")
    args = parser.parse_args()

    env = read_env()
    org = choose_org(env)
    env["FLY_ORG"] = org
    env.setdefault("FSCK_GAME_SPRITE", "fsck-game")
    env.setdefault("FSCK_WORLD_SPRITE", "fsck-world")
    game_name, world_name = env["FSCK_GAME_SPRITE"], env["FSCK_WORLD_SPRITE"]
    env["SPRITE_TOKEN"] = ask_sprite_token(env)
    write_env(env)
    env["FSCK_CONNECTOR_ID"] = ensure_connector(org, env, game_name)
    write_env(env)
    step(f".env written ({ENV_FILE}, readable only by you)")

    client = provision.client(env["SPRITE_TOKEN"])
    if args.rebuild_world:
        step(f"{world_name}: destroying it (--rebuild-world)")
        sprite_cli(org, "destroy", "--force", world_name)
    game, _ = ensure_sprite(org, client, game_name)
    world, _ = ensure_sprite(org, client, world_name)
    step(f"{world_name}: installing tools and users, locking its network")
    provision.prepare_world(world)
    prepare_game(game, {k: env[k] for k in ("SPRITE_TOKEN", "FLY_ORG", "FSCK_GAME_SPRITE",
                                            "FSCK_WORLD_SPRITE", "FSCK_CONNECTOR_ID")})


if __name__ == "__main__":
    main()
