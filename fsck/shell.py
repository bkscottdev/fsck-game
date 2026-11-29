"""The one way any command reaches the world: run it, and log it.

Every command, whether the player typed it, walking fired it, or the
antagonist or engine sent it, goes through Shell.run. The action log on screen
shows the exact command that ran, so the player learns the bash under the
motion. (Layer 5 puts the allowed-command check in front of player input.)
"""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass, field
from typing import Callable, Literal

from fsck.protocol import ExecResult, WorldBackend, WorldUnreachable

Who = Literal["you", "agent", "engine"]

_SHELL_ONLY = ("cd", ":", "true", "false", "exit")
_OPERATORS = ("|", "&", ";", ">", "<", "$(", "`")


def _can_exec(command: str) -> bool:
    """A single program with arguments (no pipes, redirections or shell built-ins)."""
    words = command.split()
    return bool(words) and words[0] not in _SHELL_ONLY and not any(op in command for op in _OPERATORS)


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
    user: str | None = None        # adventure mode: run as this ordinary user, with limits
    history: list[LogLine] = field(default_factory=list)
    listeners: list[Callable[[LogLine], None]] = field(default_factory=list)
    keep: int = 200

    async def run(self, command: str, *, cwd: str, who: Who = "you", timeout: float = 10.0,
                  as_root: bool = True) -> LogLine:
        """Run `command` with bash in `cwd` on the world. Never raises for a dead
        world: the returned line has result None, and the heartbeat notices."""
        # Enter the room inside the script rather than asking the API to start
        # there: if the room has gone (a restore removed it), bash says so
        # plainly instead of the command failing to start at all.
        # 2>&1: merge the two output channels in the order the command writes
        # them, as a terminal shows them (fuser -v writes its PIDs and its table
        # to different channels; shown apart, the PID left its row).
        script = f"cd -- {shlex.quote(cwd)} && {{ {command}\n}} 2>&1"
        if _can_exec(command):
            # A simple command takes over the shell (exec), so fsck's own shell
            # does not stand in the room and show up in fuser -v . or lsof +D .
            script = f"cd -- {shlex.quote(cwd)} && exec 2>&1 && exec {command}"
        if self.user:
            from fsck.adventure import as_adventurer
            script = as_adventurer(f"exec {command}" if _can_exec(command) else command, cwd)
        from fsck.activity import ACTIVITY

        result: ExecResult | None = None
        marker = ACTIVITY.doing(f"Running: {command[:40]}") if who == "you" else ACTIVITY.doing("Working", background=True)
        marker.__enter__()
        try:
            result = await self._attempts(command, script, timeout, as_root)
        finally:
            marker.__exit__(None, None, None)
        line = LogLine(who, cwd, command, result)
        self.history.append(line)
        del self.history[:-self.keep]
        for listener in self.listeners:
            listener(line)
        return line

    async def _attempts(self, command: str, script: str, timeout: float, as_root: bool) -> ExecResult | None:
        result: ExecResult | None = None
        for attempt in range(2):
            # One retry: connections to the world sometimes drop (seen on 28 Nov).
            # Every command fsck allows is safe to run twice.
            try:
                result = await self.backend.exec(script, timeout=timeout, cwd="/", as_root=as_root)
                break
            except WorldUnreachable:
                if attempt == 0:
                    await asyncio.sleep(0.3)
        return result
