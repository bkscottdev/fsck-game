"""FakeBackend: a pretend world for testing pure logic. Never used to play."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from fsck.protocol import ExecResult, WorldUnreachable

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


@dataclass
class FakeClock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class FakeBackend:
    """alive=False makes every exec raise WorldUnreachable, as a dead world does.
    restore() brings it back after `restore_revives_after` more execs (0 = at once),
    unless restore_fails is set."""

    report: str = field(default_factory=lambda: fixture("report_etc.json"))
    alive: bool = True
    exit_code: int = 0
    restore_fails: bool = False
    restore_revives: bool = True
    clock: FakeClock | None = None
    restore_takes_s: float = 3.0
    execs: list[str] = field(default_factory=list)
    restores: list[str] = field(default_factory=list)
    _next_checkpoint: int = 1

    async def exec(self, script: str, *, timeout: float, cwd: str | None = None,
                   as_root: bool = True) -> ExecResult:
        self.execs.append(script)
        if not self.alive:
            raise WorldUnreachable("fake world is down")
        return ExecResult(self.exit_code, self.report if self.exit_code == 0 else "", "")

    async def checkpoint(self, comment: str = "") -> str:
        cid = f"v{self._next_checkpoint}"
        self._next_checkpoint += 1
        return cid

    async def restore(self, checkpoint_id: str) -> None:
        self.restores.append(checkpoint_id)
        if self.clock:
            self.clock.now += self.restore_takes_s
        if self.restore_fails:
            raise WorldUnreachable("fake restore failed")
        if self.restore_revives:
            self.alive = True
