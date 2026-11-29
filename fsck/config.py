"""Every setting and game constant, in one place.

Settings come from environment variables. On the game Sprite, setup writes
them to ~/.fsck/env; this module loads that file, and real environment
variables take precedence over it.
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

ENV_FILE = Path(os.environ.get("FSCK_ENV_FILE", Path.home() / ".fsck" / "env"))
REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------- the world

REPORTER_SOURCE = REPO_ROOT / "world" / "reporter.sh"
REPORTER_PATH = "/opt/fsck/reporter.sh"  # installed on the world Sprite

VAULT_DIR = "/etc"
# The world has no /etc/crontab (the spec's third file), so /etc/group
# replaces it. All three are plain text that only our own commands change.
VAULT_FILES = ("passwd", "fstab", "group")
PRISTINE_VAULT_DIR = "/opt/fsck/vault"  # clean copies; the engine reinstalls them after a crash

# Virtual filesystems: read for process data, never shown as rooms.
UNRENDERED_ROOTS = ("/proc", "/sys", "/dev")
MAX_DEPTH = 4  # "/" is depth 0, "/etc" depth 1

# The world's dynamic linker. Truncating it is the crash ("the brick"):
# every program stops starting at once, and only a restore fixes it.
LINKER_PATH = "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"

# ---------------------------------------------------------------- screen

# Screen layout in an 80x24 terminal (the spec's 60x24 room leaves no space
# for anything else, and the player needs a real terminal history):
#   1 status line, 13-row room + 20-column side panel, 9-row terminal pane
#   showing every command and its output, 1 command bar = 24 rows.
TERMINAL_COLS = 80
TERMINAL_ROWS = 24
GRID_COLS = 60
GRID_ROWS = 13
TERMINAL_PANE_ROWS = 9
PANEL_COLS = TERMINAL_COLS - GRID_COLS
DOOR_CAP = 8
FILE_CAP = 12
REPORTER_ENTRY_CAP = 500  # rooms with more entries are reported as truncated

# ---------------------------------------------------------------- timing

TICK_S = 0.5               # local movement
WORLD_READ_S = 1.0         # reporter run, doubles as the heartbeat
HEARTBEAT_TIMEOUT_S = 3.0
HEARTBEAT_MISSES = 2       # misses in a row that mean "world down"
UNREACHABLE_DOWN_S = 30.0  # only this long with no answer at all counts as a crash
RECHECK_S = 0.25           # after a failed read, check again this soon
WAKE_LIMIT_S = 60.0        # how long startup waits for a sleeping world to wake

# ---------------------------------------------------------------- the run

ROUNDS = 10
LIVES = 3
FILES_LOST_FOR_CRASH = 3
ROUND_GRACE_S = 2.0        # judged this long after the deadline
CHECKPOINTS_KEPT = 2
INTERMISSION_S = 5.0       # pause between rounds
PROGRESS_FILE = Path.home() / ".fsck" / "progress.json"   # on the game Sprite


@dataclass(frozen=True)
class Difficulty:
    round: int
    time_limit_s: int
    threats: int
    decoys: int
    techniques: tuple[str, ...]
    hint_level: int  # 3 = names technique and place, 2 = place only, 1 = only urgency


# Techniques a challenge may use, in the order they unlock:
#   hidden_clue  a hidden file in a room names the threat's process ID
#   decoys       harmless processes alongside the threat
#   lair         the threat sits outside the vault (kill only works in its room)
#   lookalike    decoys share the threat's name; only room or clue tells them apart
#   respawn      a guardian restarts the threat when it dies; kill the guardian first
#   false_clue   a second hidden file names a decoy's process ID
#   warden       only the signal named in a clue stops the threat; any other fires it
TECHNIQUES = ("hidden_clue", "decoys", "lair", "lookalike", "respawn", "false_clue", "warden")


def _upto(n: int) -> tuple[str, ...]:
    return TECHNIQUES[:n]


# Time limits (seconds) are far longer than the spec's 25 s -> 12 s: this is a
# game for learning bash, kills only work in the threat's own room, and the
# player needs time to read clues and output. Playtest on 28 Nov: 45 s and then
# 180 -> 90 s were too short; now 180 s in round 1, 5 s less each round.
DIFFICULTY: tuple[Difficulty, ...] = (
    Difficulty(1, 180, 1, 0, _upto(1), 3),
    Difficulty(2, 175, 1, 2, _upto(2), 3),
    Difficulty(3, 170, 1, 2, _upto(3), 3),
    Difficulty(4, 165, 1, 3, _upto(4), 2),
    Difficulty(5, 160, 1, 3, _upto(5), 2),
    Difficulty(6, 155, 2, 4, _upto(6), 2),
    Difficulty(7, 150, 2, 4, _upto(7), 2),
    Difficulty(8, 145, 2, 5, _upto(7), 1),
    Difficulty(9, 140, 3, 6, _upto(7), 1),
    Difficulty(10, 135, 3, 6, _upto(7), 1),
)
assert len(DIFFICULTY) == ROUNDS and [d.round for d in DIFFICULTY] == list(range(1, ROUNDS + 1))


def difficulty(round_number: int) -> Difficulty:
    return DIFFICULTY[round_number - 1]


# ---------------------------------------------------------------- settings


def _load_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        parts = shlex.split(raw) if raw else [""]
        values[key.strip()] = parts[0] if parts else ""
    return values


@dataclass(frozen=True)
class Settings:
    sprite_token: str
    game_sprite: str
    world_sprite: str
    connector_id: str
    model: str
    rebuild_after_s: float
    review_model: str = "qwen/qwen3-32b"

    @property
    def gateway_url(self) -> str:
        return f"https://api.sprites.dev/v1/gateway/openrouter/{self.connector_id}/v1/chat/completions"


class ConfigError(RuntimeError):
    pass


def load_settings() -> Settings:
    env = {**_load_env_file(ENV_FILE), **os.environ}
    token = env.get("SPRITE_TOKEN", "").strip()
    if not token:
        raise ConfigError(
            f"SPRITE_TOKEN is not set. On the game Sprite it comes from {ENV_FILE}; "
            "run scripts/up.sh on your machine to write it."
        )
    return Settings(
        sprite_token=token,
        game_sprite=env.get("FSCK_GAME_SPRITE", "fsck-game"),
        world_sprite=env.get("FSCK_WORLD_SPRITE", "fsck-world"),
        connector_id=env.get("FSCK_CONNECTOR_ID", ""),
        # Measured 28 Nov over 20 generated challenges: llama-3.3-70b 19/20 valid
        # (median 1.7 s), gpt-oss-120b 5/10, the spec's llama-3.1-8b 3/10.
        model=env.get("FSCK_MODEL", "meta-llama/llama-3.3-70b-instruct"),
        rebuild_after_s=float(env.get("FSCK_REBUILD_AFTER_S", "45")),
        # Measured 29 Nov on a muddled quest and 8 clear ones: qwen3-32b caught the
        # muddle (1 of 8 clear ones wrongly failed, which only costs a rewrite);
        # llama-3.3-70b, gpt-oss-120b and gpt-oss-20b passed it.
        review_model=env.get("FSCK_REVIEW_MODEL", "qwen/qwen3-32b"),
    )
