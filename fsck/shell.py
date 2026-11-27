"""The one way any command reaches the world: run it, and log it.

Every command, whether the player typed it, walking fired it, or the
antagonist or engine sent it, goes through Shell.run. The action log on screen
shows the exact command that ran, so the player learns the bash under the
motion. (Layer 5 puts the allowed-command check in front of player input.)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal

from fsck.protocol import ExecResult, WorldBackend, WorldUnreachable

Who = Literal["you", "agent", "engine"]


@dataclass(frozen=True)
class LogLine:
    who: Who
    cwd: str
    command: str
    result: ExecResult | None   # None when the world did not answer

    @property
    def ok(self) -> bool:
        return self.result is not None and self.result.ok


@dataclass
class Shell:
    backend: WorldBackend
    history: list[LogLine] = field(default_factory=list)
    listeners: list[Callable[[LogLine], None]] = field(default_factory=list)
    keep: int = 200

    async def run(self, command: str, *, cwd: str, who: Who = "you", timeout: float = 10.0,
                  as_root: bool = True) -> LogLine:
        """Run `command` with bash in `cwd` on the world. Never raises for a dead
        world: the returned line has result None, and the heartbeat notices."""
        try:
            result: ExecResult | None = await self.backend.exec(command, timeout=timeout, cwd=cwd, as_root=as_root)
        except WorldUnreachable:
            result = None
        line = LogLine(who, cwd, command, result)
        self.history.append(line)
        del self.history[:-self.keep]
        for listener in self.listeners:
            listener(line)
        return line
