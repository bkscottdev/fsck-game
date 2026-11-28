"""The one way any command reaches the world: run it, and log it.

Every command, whether the player typed it, walking fired it, or the
antagonist or engine sent it, goes through Shell.run. The action log on screen
shows the exact command that ran, so the player learns the bash under the
motion. (Layer 5 puts the allowed-command check in front of player input.)
"""

from __future__ import annotations

import asyncio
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
        result: ExecResult | None = None
        for attempt in range(2):
            # One retry: connections to the world sometimes drop (seen on 28 Nov).
            # Every command fsck allows is safe to run twice.
            try:
                result = await self.backend.exec(command, timeout=timeout, cwd=cwd, as_root=as_root)
                break
            except WorldUnreachable:
                if attempt == 0:
                    await asyncio.sleep(0.3)
        line = LogLine(who, cwd, command, result)
        self.history.append(line)
        del self.history[:-self.keep]
        for listener in self.listeners:
            listener(line)
        return line
