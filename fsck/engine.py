"""Rounds, judging, lives, the crash and the restore.

A run is ROUNDS rounds and LIVES lives. Each round:
    1. pause (INTERMISSION_S), then checkpoint the world
    2. fingerprint the vault (the baseline)
    3. the challenge launches its threats after its own short delay
    4. the player defends until every threat is gone or the time limit passes
    5. judge: a targeted vault file whose fingerprint changed, or that is gone, is lost

A lost file stays lost (a scorch mark in the vault) in later rounds. When
FILES_LOST_FOR_CRASH files are lost, the engine lands the final blow: it
truncates the world's dynamic linker, every program stops, and the heartbeat
fails. Any heartbeat failure is a crash. A crash restores the round's
checkpoint (or rebuilds the world), puts the pristine vault back, costs a
life and replays the round. 0 lives ends the run; clearing round ROUNDS wins it.

Score = rounds cleared (no file lost), tie-broken by vault files never lost.

The rules (judge, RunState) are pure. Engine does the I/O, driven by its
own loop, and reports what happens through `on_event`.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Literal, Protocol

from fsck import config, provision
from fsck.controller import Controller, Recovery
from fsck.protocol import Report, Vault
from fsck.shell import Shell

Status = Literal["playing", "won", "over"]

# ---------------------------------------------------------------- pure rules


def baseline_of(vault: Vault | None) -> dict[str, str | None]:
    """Fingerprints at round start. Missing files are None."""
    if vault is None:
        return {}
    return {f.name: (f.sha256 if f.exists else None) for f in vault.files}


def judge(baseline: dict[str, str | None], vault: Vault | None, targets: tuple[str, ...]) -> list[str] | None:
    """Which targeted files were lost. None when the vault cannot be read to tell.

    A file is lost when it is gone, or when its fingerprint differs from the
    baseline. Without sha256sum the reporter cannot fingerprint, so only
    "gone" can be judged.
    """
    if vault is None:
        return None
    lost = []
    for name in targets:
        f = vault.file(name)
        before = baseline.get(name)
        if f is None or not f.exists:
            if before is not None:
                lost.append(name)
        elif vault.fingerprints and before is not None and f.sha256 != before:
            lost.append(name)
    return lost


@dataclass
class RoundResult:
    round: int
    lost: list[str]
    crashed: bool = False
    cause: str = ""
    recovery: str = ""       # "restored" / "rebuilt"


@dataclass
class RunState:
    round: int = 1
    lives: int = config.LIVES
    lost_since_crash: list[str] = field(default_factory=list)
    ever_lost: list[str] = field(default_factory=list)
    rounds_cleared: int = 0
    status: Status = "playing"
    results: list[RoundResult] = field(default_factory=list)

    @property
    def score(self) -> tuple[int, int]:
        return self.rounds_cleared, len(config.VAULT_FILES) - len(self.ever_lost)

    def end_round(self, lost: list[str]) -> bool:
        """Record a judged round. Returns True when the losses call for the crash."""
        self.results.append(RoundResult(self.round, list(lost)))
        for name in lost:
            if name not in self.lost_since_crash:
                self.lost_since_crash.append(name)
            if name not in self.ever_lost:
                self.ever_lost.append(name)
        if len(self.lost_since_crash) >= config.FILES_LOST_FOR_CRASH:
            return True
        if not lost:
            self.rounds_cleared += 1
        self.round += 1
        if self.round > config.ROUNDS:
            self.status = "won"
        return False

    def crash(self, cause: str, recovery: str, lost: list[str] | None = None) -> None:
        """Record a crash: a life lost, the vault whole again, the round replayed."""
        self.results.append(RoundResult(self.round, list(lost or []), True, cause, recovery))
        self.lives -= 1
        self.lost_since_crash = []
        if self.lives <= 0:
            self.status = "over"

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, text: str) -> "RunState":
        raw = json.loads(text)
        raw["results"] = [RoundResult(**r) for r in raw.get("results", [])]
        return cls(**raw)


def load_progress(path: Path) -> RunState | None:
    try:
        state = RunState.from_json(path.read_text())
    except (OSError, ValueError, TypeError):
        return None
    return state if state.status == "playing" else None


def save_progress(path: Path, state: RunState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(state.to_json())
    tmp.replace(path)


# ---------------------------------------------------------------- challenges


class Challenge(Protocol):
    """One round's attack. Layer 7 builds these from the antagonist's JSON."""

    title: str
    targets: tuple[str, ...]       # vault files it attacks
    time_limit_s: float
    launch_after_s: float

    async def launch(self, shell: Shell) -> set[int]:
        """Start the threats; return their process IDs (empty if none)."""
        ...

    async def cleanup(self, shell: Shell) -> None:
        """Stop anything still running from this challenge."""
        ...


MakeChallenge = Callable[[int, config.Difficulty, RunState, Report], Awaitable[Challenge]]
Event = Callable[[str, str], None]   # (kind, message)


# ---------------------------------------------------------------- the loop


class CrashSignal(Exception):
    def __init__(self, cause: str):
        super().__init__(cause)
        self.cause = cause


@dataclass
class Engine:
    controller: Controller
    shell: Shell
    make_challenge: MakeChallenge
    on_event: Event = lambda kind, msg: None
    progress_path: Path | None = config.PROGRESS_FILE
    state: RunState = field(default_factory=RunState)
    intermission_s: float = config.INTERMISSION_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    # Called after a crash once the world is back; the run waits for it, so the
    # player can read what happened before the next round starts.
    after_crash: Callable[[], Awaitable[None]] | None = None

    # What the screen shows while a round runs.
    challenge: Challenge | None = None
    deadline: float | None = None
    threat_pids: set[int] = field(default_factory=set)
    phase: str = "starting"

    def seconds_left(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - self.clock())

    async def run(self) -> RunState:
        while self.state.status == "playing":
            await self.play_round()
        self.phase = self.state.status
        if self.state.status == "won":
            self.on_event("won", f"You held the machine for all {config.ROUNDS} rounds. Score: {self._score()}.")
        else:
            self.on_event("over", f"No lives left. Run over. Score: {self._score()}.")
        return self.state

    def _score(self) -> str:
        cleared, kept = self.state.score
        return f"{cleared} rounds cleared, {kept} of {len(config.VAULT_FILES)} vault files never lost"

    def _save(self) -> None:
        if self.progress_path is not None:
            save_progress(self.progress_path, self.state)

    async def play_round(self) -> None:
        n = self.state.round
        diff = config.difficulty(n)
        self.phase, self.challenge, self.deadline, self.threat_pids = "intermission", None, None, set()
        self.on_event("round", f"Round {n} of {config.ROUNDS} starts in {self.intermission_s:.0f} seconds.")
        await self.sleep(self.intermission_s)
        try:
            await self._play(n, diff)
        except CrashSignal as crash:
            await self._crash(crash.cause)
        self._save()

    async def _read_vault(self) -> Report:
        report = await self.controller.read(config.VAULT_DIR)
        if report is None and self.controller.heartbeat.down:
            raise CrashSignal(f"the world stopped answering ({self.controller.heartbeat.last_error[:80]})")
        return report

    async def _play(self, n: int, diff: config.Difficulty) -> None:
        await self.controller.checkpoint(f"round {n}")
        report = None
        while report is None:
            report = await self._read_vault()
        baseline = baseline_of(report.vault)
        challenge = await self.make_challenge(n, diff, self.state, report)
        self.challenge = challenge
        self.phase = "active"
        self.on_event("challenge", f"Round {n}: {challenge.title}")

        await self.sleep(challenge.launch_after_s)
        self.threat_pids = await challenge.launch(self.shell)
        self.deadline = self.clock() + challenge.time_limit_s + config.ROUND_GRACE_S

        last = report
        pause = config.WORLD_READ_S
        try:
            while self.clock() < self.deadline:
                await self.sleep(pause)
                report = await self._read_vault()
                if report is None:
                    # Check again soon: a broken world (passwd or the linker
                    # gone) fails every read at once, so waiting only adds lag.
                    pause = config.RECHECK_S
                    continue
                pause = config.WORLD_READ_S
                last = report
                if self.threat_pids and report.procs is not None:
                    alive = {p.pid for p in report.procs} & self.threat_pids
                    if not alive:
                        self.on_event("cleared", "Every threat is gone.")
                        break
        finally:
            await challenge.cleanup(self.shell)

        lost = judge(baseline, last.vault, challenge.targets)
        if lost is None:
            lost = []   # vault unreadable to the very end: give the player the benefit
        self.deadline = None
        if lost:
            self.on_event("lost", f"Lost: {', '.join(lost)}. "
                                  f"{len(set(self.state.lost_since_crash) | set(lost))} of "
                                  f"{config.FILES_LOST_FOR_CRASH} lost files and the machine falls.")
        else:
            self.on_event("held", f"Round {n}: the vault held.")
        if self.state.end_round(lost):
            await self._brick()

    async def _brick(self) -> None:
        """The final blow: truncate the dynamic linker so nothing can start."""
        self.phase = "falling"
        self.on_event("brick", "Too much is lost. The agent strikes at the machine itself.")
        await self.shell.run(f": > {config.LINKER_PATH}", cwd="/", who="agent", timeout=5)
        for _ in range(10):
            await self._read_vault()   # raises CrashSignal once the heartbeat fails
            await self.sleep(0.5)
        raise CrashSignal("the dynamic linker was destroyed")

    async def _crash(self, cause: str) -> None:
        self.phase = "crashed"
        self.deadline = None
        self.on_event("crash", f"The world crashed: {cause}. Restoring it…")
        outcome = await self.controller.recover()
        # The world is back as it was at round start (or brand new): put the
        # vault back whole too, so the lost-file count can start again.
        line = await self.shell.run(provision.restore_vault_script(), cwd="/", who="engine", timeout=30)
        if not line.ok:
            # Never carry on with a broken vault: start the world over.
            self.on_event("crash", "The vault could not be put back. Rebuilding the world from scratch…")
            await self.controller.rebuild()
            self.controller.checkpoints.clear()
            outcome = Recovery.REBUILT
            await self.controller.wake()
        lost_now = list(self.state.lost_since_crash)
        self.state.crash(cause, outcome.value, lost_now)
        how = "restored from the round's checkpoint" if outcome is Recovery.RESTORED else "rebuilt from scratch"
        self.on_event("restored", f"The world is back ({how}). Lives left: {self.state.lives}.")
        if self.after_crash is not None:
            await self.after_crash()
