"""FakeBackend: a pretend world for testing pure logic. Never used to play."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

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
    on_exec: Callable[[str], None] | None = None   # react to a command (e.g. the brick)
    fails: Callable[[str], bool] | None = None     # commands that exit 1
    execs: list[str] = field(default_factory=list)
    restores: list[str] = field(default_factory=list)
    _next_checkpoint: int = 1

    async def exec(self, script: str, *, timeout: float, cwd: str | None = None,
                   as_root: bool = True) -> ExecResult:
        self.execs.append(script)
        if self.on_exec is not None and self.alive:
            self.on_exec(script)
        if not self.alive:
            raise WorldUnreachable("fake world is down")
        if self.fails is not None and self.fails(script):
            return ExecResult(1, "", "fake failure")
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
            self.exit_code = 0


def edit_report(backend: FakeBackend, change: Callable[[dict], None]) -> None:
    """Change the fake world's next reports, e.g. a vault file's fingerprint."""
    raw = json.loads(backend.report)
    change(raw)
    backend.report = json.dumps(raw)


def set_vault_file(backend: FakeBackend, name: str, *, sha256: str | None = "changed", exists: bool = True) -> None:
    def change(raw):
        for f in raw["vault"]["files"]:
            if f["name"] == name:
                f["exists"] = exists
                f["sha256"] = sha256 if exists else None
    edit_report(backend, change)
