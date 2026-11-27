"""Create, prepare and rebuild the world Sprite.

Used by scripts/up.py during setup, and by the controller on the game Sprite
when the world stops answering and a restore does not bring it back.
Rebuilding loses nothing that matters: the world holds no player progress.
Progress lives on the game Sprite.
"""

from __future__ import annotations

import shlex
import time

from sprites import SpritesClient
from sprites.exceptions import NotFoundError

# Packages the player's commands need that the base image lacks.
WORLD_PACKAGES = ("lsof", "psmisc")

# The antagonist's challenge scripts run as this unprivileged user, so a vault
# file owned by root with mode 644 is sealed against it. Only the engine
# (the crash) and the player's relayed commands run as root.
AGENT_USER = "agent"

BASE_CHECKPOINT_COMMENT = "fsck base"


class ProvisionError(RuntimeError):
    pass


def root(sprite, script: str, timeout: float = 600) -> str:
    """Run a script as root on a Sprite and return stdout, or raise on failure."""
    result = sprite.run(
        "sudo", "-n", "bash", "-c", script, capture_output=True, timeout=timeout
    )
    if result.returncode != 0:
        err = (result.stderr or b"").decode(errors="replace").strip()
        raise ProvisionError(f"exit {result.returncode} on {sprite.name}: {script}\n{err}")
    return (result.stdout or b"").decode(errors="replace").strip()


def install_reporter(sprite) -> None:
    """Copy world/reporter.sh from this checkout to REPORTER_PATH on the world."""
    from fsck.config import REPORTER_PATH, REPORTER_SOURCE

    result = sprite.run("bash", "-c", 'printf %s "$HOME"', capture_output=True, timeout=30)
    staging = f"{(result.stdout or b'').decode().strip()}/.fsck-reporter.sh"
    sprite.filesystem("/").path(staging).write_text(REPORTER_SOURCE.read_text())
    root(sprite, f"install -o root -g root -m 755 {shlex.quote(staging)} {REPORTER_PATH} && rm -f {shlex.quote(staging)}")


def prepare_world(sprite) -> None:
    """Install missing tools, the agent user and the reporter. Safe to run twice."""
    packages = " ".join(WORLD_PACKAGES)
    root(
        sprite,
        f"missing=; for p in {packages}; do dpkg -s $p >/dev/null 2>&1 || missing=\"$missing $p\"; done; "
        f"if [ -n \"$missing\" ]; then apt-get update -qq && "
        f"DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing >/dev/null; fi",
    )
    user = shlex.quote(AGENT_USER)
    root(sprite, f"id -u {user} >/dev/null 2>&1 || useradd --no-create-home --shell /usr/sbin/nologin {user}")
    root(sprite, "mkdir -p /opt/fsck && chmod 755 /opt/fsck")
    install_reporter(sprite)


def base_checkpoint(sprite) -> str:
    """Take the checkpoint every run starts from, and return its id (vN)."""
    for msg in sprite.create_checkpoint(BASE_CHECKPOINT_COMMENT):
        if msg.type == "error":
            raise ProvisionError(f"checkpoint failed on {sprite.name}: {msg.error or msg.data}")
    return newest_checkpoint_id(sprite)


def newest_checkpoint_id(sprite) -> str:
    # The list also holds a "Current" entry for the live state; only vN ids restore.
    numbered = [c.id for c in sprite.list_checkpoints() if c.id[:1] == "v" and c.id[1:].isdigit()]
    if not numbered:
        raise ProvisionError(f"{sprite.name} has no checkpoints")
    return max(numbered, key=lambda cid: int(cid[1:]))


def create_world(client: SpritesClient, name: str):
    """Create a fresh world Sprite, prepare it, take the base checkpoint."""
    # No labels: the game Sprite's restricted token cannot set them, and the
    # world needs none (only the game label is used, by the connector policy).
    sprite = client.create_sprite(name, wait_for_capacity=True)
    prepare_world(sprite)
    base_checkpoint(sprite)
    return sprite


def destroy_world(client: SpritesClient, name: str, wait: float = 120) -> None:
    """Destroy the world Sprite and wait until its name is free again."""
    try:
        client.destroy_sprite(name)
    except NotFoundError:
        return
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            client.get_sprite(name)
        except NotFoundError:
            return
        time.sleep(2)
    raise ProvisionError(f"{name} was still listed {wait:.0f}s after destroy")


def rebuild_world(client: SpritesClient, name: str):
    """Last resort when the world will not answer and restore does not help."""
    destroy_world(client, name)
    return create_world(client, name)


def main() -> None:
    """Command line, run on the game Sprite by scripts/push.sh:

    python -m fsck.provision prepare   install tools/user/reporter, take base checkpoint
    python -m fsck.provision rebuild   destroy the world and create it from scratch
    """
    import sys

    from fsck.config import load_settings

    action = sys.argv[1] if len(sys.argv) > 1 else ""
    settings = load_settings()
    client = SpritesClient(token=settings.sprite_token)
    if action == "prepare":
        world = client.get_sprite(settings.world_sprite)
        prepare_world(world)
        print(f"{world.name}: prepared, base checkpoint {base_checkpoint(world)}")
    elif action == "rebuild":
        start = time.monotonic()
        world = rebuild_world(client, settings.world_sprite)
        print(f"{world.name}: rebuilt in {time.monotonic() - start:.1f}s")
    else:
        raise SystemExit(main.__doc__)


if __name__ == "__main__":
    main()
