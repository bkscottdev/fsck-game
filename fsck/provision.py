"""Create, prepare and rebuild the world Sprite.

Used by scripts/up.py during setup, and by the controller on the game Sprite
when the world stops answering and a restore does not bring it back.
Rebuilding loses nothing that matters: the world holds no player progress.
Progress lives on the game Sprite.
"""

from __future__ import annotations

import shlex
from pathlib import Path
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


def client(token: str) -> SpritesClient:
    """A client that keeps one connection open per Sprite (control mode).
    Opening a new connection per command timed out on about 1 in 15 commands."""
    return SpritesClient(token=token, control_mode=True)


def root(sprite, script: str, timeout: float = 600, attempts: int = 5) -> str:
    """Run a script as root on a Sprite and return stdout, or raise on failure.
    Connection failures are retried: a Sprite that has just been created or
    woken can refuse the first few commands."""
    for attempt in range(attempts):
        try:
            result = sprite.run("sudo", "-n", "bash", "-c", script, capture_output=True, timeout=timeout)
            break
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(2 * (attempt + 1))
    if result.returncode != 0:
        err = (result.stderr or b"").decode(errors="replace").strip()
        raise ProvisionError(f"exit {result.returncode} on {sprite.name}: {script}\n{err}")
    return (result.stdout or b"").decode(errors="replace").strip()


WORLD_FILES = (   # (file in this checkout, where it goes on the world)
    ("world/reporter.sh", "/opt/fsck/reporter.sh"),
    ("world/runner.sh", "/opt/fsck/runner.sh"),
    ("world/fsck-launcher", "/opt/fsck/fsck-launcher"),
)


def install_world_files(sprite) -> None:
    """Copy the world's scripts from this checkout to /opt/fsck on the world."""
    from fsck.config import REPO_ROOT

    home = root(sprite, 'getent passwd "$SUDO_USER" | cut -d: -f6')
    for source, target in WORLD_FILES:
        staging = f"{home}/.fsck-{Path(source).name}"
        for attempt in range(4):   # the file API sometimes fails with an empty error; retry
            try:
                sprite.filesystem("/").path(staging).write_text((REPO_ROOT / source).read_text())
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))
        root(sprite, f"install -o 0 -g 0 -m 755 {shlex.quote(staging)} {target} && rm -f {shlex.quote(staging)}")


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
    # Adventure mode: the player's commands run as this ordinary user (no sudo).
    root(sprite, "id -u adventurer >/dev/null 2>&1 || useradd --create-home --shell /bin/bash adventurer; "
                 "mkdir -p /home/adventurer/quests && chown -R adventurer:adventurer /home/adventurer")
    root(sprite, "mkdir -p /opt/fsck && chmod 755 /opt/fsck")
    install_world_files(sprite)
    save_pristine_vault(sprite)


def save_pristine_vault(sprite) -> None:
    """Keep a clean copy of the vault files, taken once (after the agent user
    exists, so passwd includes it). After a crash the engine puts these back."""
    from fsck.config import PRISTINE_VAULT_DIR, VAULT_DIR, VAULT_FILES

    copies = " ".join(
        f"[ -e {PRISTINE_VAULT_DIR}/{f} ] || cp -p {VAULT_DIR}/{f} {PRISTINE_VAULT_DIR}/{f};" for f in VAULT_FILES
    )
    root(sprite, f"mkdir -p {PRISTINE_VAULT_DIR} && chmod 700 {PRISTINE_VAULT_DIR} && {copies} true")
    # Accounts added after the first copy (adventurer, for adventure mode) must
    # survive a crash restore, which reinstalls these copies. Refresh them, but
    # only from healthy files that already hold every game account.
    refresh = " ".join(
        f"grep -q '^agent:' {VAULT_DIR}/{f} && grep -q '^adventurer:' {VAULT_DIR}/{f} && "
        f"! grep -q '^adventurer:' {PRISTINE_VAULT_DIR}/{f} && cp -p {VAULT_DIR}/{f} {PRISTINE_VAULT_DIR}/{f};"
        for f in ("passwd", "group") if f in VAULT_FILES
    )
    root(sprite, f"{refresh} true")


def restore_vault_script() -> str:
    """Root script that puts every vault file back from the pristine copy.

    Owner and group are numeric (0 = root): looking up the name "root" needs
    /etc/passwd and /etc/group, which may be the very files being put back.
    passwd and group go first for the same reason.
    """
    from fsck.config import PRISTINE_VAULT_DIR, VAULT_DIR, VAULT_FILES

    first = [f for f in ("passwd", "group") if f in VAULT_FILES]
    order = first + [f for f in VAULT_FILES if f not in first]
    return " && ".join(
        f"install -o 0 -g 0 -m 644 {PRISTINE_VAULT_DIR}/{f} {VAULT_DIR}/{f}" for f in order
    )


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
    sprites = client(settings.sprite_token)
    if action == "prepare":
        world = sprites.get_sprite(settings.world_sprite)
        prepare_world(world)
        print(f"{world.name}: prepared, base checkpoint {base_checkpoint(world)}")
    elif action == "rebuild":
        start = time.monotonic()
        world = rebuild_world(sprites, settings.world_sprite)
        print(f"{world.name}: rebuilt in {time.monotonic() - start:.1f}s")
    else:
        raise SystemExit(main.__doc__)


if __name__ == "__main__":
    main()
