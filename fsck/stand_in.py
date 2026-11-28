"""Stand-in challenges so rounds can be played before Layer 7 exists.

QuietRound:  nothing attacks; the round runs out its time and the vault holds.
DamageRound: at the deadline, destroys one vault file from the game side
             (FSCK_DEMO_DAMAGE=1). It cannot be defended; it exists to show
             a loss, the crash and the restore.

Layer 7 replaces these with real challenges started on the world.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from dataclasses import dataclass, field

from fsck import config
from fsck.engine import RunState
from fsck.protocol import Report
from fsck.shell import Shell


@dataclass
class QuietRound:
    title: str = "a quiet round (no attacks until Layer 7)"
    targets: tuple[str, ...] = ()
    time_limit_s: float = 10.0
    launch_after_s: float = 0.0

    async def launch(self, shell: Shell) -> set[int]:
        return set()

    async def cleanup(self, shell: Shell) -> None:
        pass

    def alive(self, report: Report) -> bool | None:
        return None


@dataclass
class DamageRound:
    target: str
    time_limit_s: float = 10.0
    launch_after_s: float = 0.0
    _task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def title(self) -> str:
        return f"demo damage: {self.target} will be destroyed in {self.time_limit_s:.0f}s"

    @property
    def targets(self) -> tuple[str, ...]:
        return (self.target,)

    async def launch(self, shell: Shell) -> set[int]:
        async def strike():
            await asyncio.sleep(self.time_limit_s)
            path = shlex.quote(f"{config.VAULT_DIR}/{self.target}")
            await shell.run(f"shred -u {path}", cwd=config.VAULT_DIR, who="agent")
        self._task = asyncio.create_task(strike())
        return set()

    async def cleanup(self, shell: Shell) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    def alive(self, report: Report) -> bool | None:
        return None


def make_stand_in(time_limit_s: float | None = None):
    """Challenge factory for the engine. Damage mode picks the first vault file
    still present, avoiding passwd until last (losing passwd crashes at once)."""
    damage = os.environ.get("FSCK_DEMO_DAMAGE") == "1"

    async def make(n: int, diff: config.Difficulty, state: RunState, report: Report):
        limit = time_limit_s if time_limit_s is not None else float(diff.time_limit_s)
        if not damage:
            return QuietRound(time_limit_s=limit)
        present = [f.name for f in report.vault.files if f.exists] if report.vault else []
        order = [f for f in config.VAULT_FILES if f != "passwd"] + ["passwd"]
        target = next((f for f in order if f in present), config.VAULT_FILES[0])
        return DamageRound(target=target, time_limit_s=limit)

    return make
