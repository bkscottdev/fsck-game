"""Only one game at a time on the game Sprite.

Closing the terminal does not end the game: the sprite exec session keeps it
running in the background. Two games on one world fight: each round starts by
clearing every attack process, so they kill each other's threats (28 Nov: 26
copies were found running). A new start therefore ends any older one first.
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

PID_FILE = Path.home() / ".fsck" / "game.pid"


def _is_game(pid: int) -> bool:
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except OSError:
        return False
    return b"fsck-game" in cmdline or b"fsck.cli" in cmdline


def take_over(pid_file: Path = PID_FILE, wait_s: float = 5.0) -> str | None:
    """End an older game if one is running, then record this one.
    Returns a message for the player, or None if nothing was running."""
    message = None
    try:
        old = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        old = 0
    if old and old != os.getpid() and _is_game(old):
        os.kill(old, signal.SIGTERM)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and _is_game(old):
            time.sleep(0.1)
        if _is_game(old):
            os.kill(old, signal.SIGKILL)
        message = "An older fsck-game was still running (closing a terminal does not end it); it has been stopped."
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))
    return message


def release(pid_file: Path = PID_FILE) -> None:
    try:
        if pid_file.read_text().strip() == str(os.getpid()):
            pid_file.unlink()
    except OSError:
        pass
