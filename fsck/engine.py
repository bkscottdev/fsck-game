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
from fsck.activity import ACTIVITY
from fsck.controller import Controller, Recovery
from fsck.protocol import Report, Vault, WorldUnreachable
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
    spells: list[str] = field(default_factory=list)        # commands and forms learned so far
    lessons_done: list[int] = field(default_factory=list)  # rounds whose lesson is finished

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

    def alive(self, report: Report) -> bool | None:
        """Is any threat (or its guard) still running? None = cannot tell / no threats."""
        ...


MakeChallenge = Callable[[int, config.Difficulty, RunState, Report], Awaitable[Challenge]]
Event = Callable[[str, str], None]   # (kind, message)


# ---------------------------------------------------------------- the loop


@dataclass
class _Watch:
    """What Init has noticed so far this round."""
    obs: object | None = None
    alive: dict = field(default_factory=dict)   # token -> threat/guard/decoy
    stopped: int = 0
    midway: bool = False


class LaunchFailed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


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
    baseline: dict = field(default_factory=dict)   # vault fingerprints at this round's start

    # Init's voice (fsck.narrator); None = ready-made sentences only.
    narrator: object | None = None
    # The agent's own last words after a round (fsck.antagonist.parting_words).
    agent_voice: Callable[..., Awaitable[str]] | None = None
    _voices: asyncio.Queue | None = None
    _voice_task: asyncio.Task | None = None

    # Lessons (fsck.lessons): untimed, driven by what the player does.
    lessons_on: bool = True
    lesson: object | None = None          # the Lesson running now
    lesson_step: int = 0
    practice: object | None = None        # its practice threats (a Challenge)
    start_practice: Callable[[object], Awaitable[object]] | None = None
    lesson_poll_s: float = 1.0
    player_room: str = "/"
    player_events: asyncio.Queue = field(default_factory=asyncio.Queue)

    def notice(self, kind: str, **data) -> None:
        """The screen tells the engine what the player did: ("command", name=,
        text=, room=), ("room", path=), ("skip",)."""
        if kind == "room":
            self.player_room = data["path"]
        self.player_events.put_nowait((kind, data))

    def seconds_left(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - self.clock())

    async def run(self) -> RunState:
        from fsck.lessons import lesson_for

        while self.state.status == "playing":
            lesson = lesson_for(self.state.round) if self.lessons_on else None
            if lesson is not None and lesson.before_round not in self.state.lessons_done:
                await self.run_lesson(lesson)
            await self.play_round()
        self.phase = self.state.status
        if self.state.status == "won":
            self.on_event("won", f"You held the machine for all {config.ROUNDS} rounds. Score: {self._score()}.")
        else:
            self.on_event("over", f"No lives left. Run over. Score: {self._score()}.")
        return self.state

    # -- Init

    # Init and the agent speak through one queue: each line is written in the
    # background (the round never waits for a model) but shown strictly in the
    # order it was asked for. At the end of a round the engine waits for the
    # queue to empty, so a round's last words never land after the next lesson.

    def __post_init__(self) -> None:
        if self.agent_voice is None:
            from fsck.antagonist import parting_words
            self.agent_voice = lambda event, **ctx: parting_words(None, **ctx)

    def init_says(self, event: str, **ctx) -> None:
        self._speak("init", event, ctx)

    def agent_says(self, event: str, **ctx) -> None:
        self._speak("agent", event, ctx)

    def _speak(self, voice: str, event: str, ctx: dict) -> None:
        if self._voices is None:
            self._voices = asyncio.Queue()
            self._voice_task = asyncio.create_task(self._voice_loop())
        self._voices.put_nowait((voice, event, ctx))

    async def _voice_loop(self) -> None:
        from fsck.narrator import Narrator

        while True:
            voice, event, ctx = await self._voices.get()
            try:
                if voice == "init":
                    self.narrator = self.narrator or Narrator()
                    self.on_event("init", f"Init: {await self.narrator.say(event, **ctx)}")
                else:
                    self.on_event("taunt", f"agent: {await self.agent_voice(event, **ctx)}")
            except Exception:   # noqa: BLE001 - a voice must never stop the game
                pass
            finally:
                self._voices.task_done()

    async def voices_quiet(self, limit_s: float = 10.0) -> None:
        """Wait until every queued line has been shown (or the limit passes)."""
        if self._voices is not None:
            try:
                await asyncio.wait_for(self._voices.join(), limit_s)
            except asyncio.TimeoutError:
                pass

    def _watch(self, challenge, watch, before, report, baseline, diff, started) -> None:
        """Notice what Init should react to: the attack starting, a decoy or a
        threat ending, half time with no progress."""
        from fsck.narrator import observe

        if not hasattr(challenge, "token_of") or report.procs is None:
            return
        hidden, signals = challenge.secrets()
        common = dict(level=diff.hint_level, seconds_left=self.seconds_left(), report=report,
                      hidden_names=hidden, signals=signals)
        alive = {}
        for p in report.procs:
            tok = challenge.token_of(p)
            if tok:
                alive[tok] = challenge.kind_of(tok)
        if watch.obs is None:
            watch.obs = observe(before, report)
            self.init_says("opening", obs=watch.obs, **common)
        else:
            for tok in set(watch.alive) - set(alive):
                kind = watch.alive[tok]
                if kind == "decoy":
                    self.init_says("decoy", obs=watch.obs, **common)
                elif kind == "threat":
                    target = challenge.job.target_of.get(tok)
                    damaged = bool(target and judge(baseline, report.vault, (target,)))
                    if damaged:
                        self.init_says("struck", obs=watch.obs, file=target, **common)
                    else:
                        watch.stopped += 1
                        remaining = sum(1 for k in alive.values() if k == "threat")
                        self.init_says("stopped", obs=watch.obs, remaining=remaining, **common)
        watch.alive = alive
        if not watch.midway and not watch.stopped and self.clock() - started >= challenge.time_limit_s / 2:
            watch.midway = True
            self.init_says("midway", obs=watch.obs, **common)

    # -- lessons

    def learn(self, spells) -> None:
        for spell in spells:
            if spell not in self.state.spells:
                self.state.spells.append(spell)
                page = spell.split()[0] if spell != "| grep" else "grep"
                self.on_event("spell", f"New spell: {spell}   (man {page} explains it)")

    async def run_lesson(self, lesson) -> None:
        """Teach one lesson. No clock: each step waits for the player."""
        from fsck.lessons import Expect, PRACTICE_ROOM  # noqa: F401

        self.phase, self.lesson, self.deadline, self.challenge = "lesson", lesson, None, None
        while not self.player_events.empty():
            self.player_events.get_nowait()
        self.on_event("lesson", f"Lesson before round {lesson.before_round}: {lesson.title}. "
                                f"No clock: take your time. (Type skip to skip it.)")
        try:
            for i, step in enumerate(lesson.steps):
                self.lesson_step = i
                self.learn(step.teaches)
                if step.practice is not None:
                    await self._practice(step.practice)
                self.on_event("teach", f"Init: {step.say}")
                if not await self._wait_for(step):
                    self.on_event("teach", "Init: Skipped. The spells from this lesson are yours anyway.")
                    break
                if step.done:
                    self.on_event("teach", f"Init: {step.done}")
        finally:
            await self._end_practice()
        for step in lesson.steps:
            self.learn(step.teaches)       # a skipped lesson still gives its spells
        self.state.lessons_done.append(lesson.before_round)
        self.lesson = None
        self._save()

    async def _practice(self, spec) -> None:
        await self._end_practice()
        for attempt in range(3):
            try:
                self.practice = await self.start_practice(spec)
                self._practice_spec = spec
                return
            except WorldUnreachable as exc:
                if attempt == 2:
                    self.on_event("teach", f"Init: The practice could not start ({str(exc)[:60]}). Type skip to move on.")
                await self.sleep(1.0)

    async def _end_practice(self) -> None:
        if self.practice is not None:
            await self.practice.cleanup(self.shell)
            self.practice = None

    async def _wait_for(self, step) -> bool:
        """Wait until the player has done what the step asks. False = skipped."""
        from fsck.lessons import FIRED_MARKER, command_matches

        expect = step.expect
        while True:
            try:
                kind, data = await asyncio.wait_for(self.player_events.get(), self.lesson_poll_s)
            except asyncio.TimeoutError:
                kind, data = "", {}
            if kind == "skip":
                return False
            if kind == "command" and command_matches(expect, data["name"], data["text"], data["room"]):
                return True
            if expect.kind == "room" and self.player_room == expect.room:
                return True
            if expect.kind not in ("cleared", "sealed"):
                continue
            report = await self.controller.read(config.VAULT_DIR)
            if report is None:
                continue
            if expect.kind == "sealed":
                f = report.vault.file(expect.name) if report.vault else None
                if f and (f.owner, f.group, f.perms) == ("root", "root", "rw-r--r--"):
                    return True
                continue
            practice = self.practice
            if practice is None:
                continue
            if getattr(practice, "dropped", False):
                self.on_event("teach", "Init: The connection to the practice dropped. Starting it again.")
                await self._practice(self._practice_spec)
                continue
            if practice.alive(report) is False:
                fired = await self.controller.backend.exec(f"test -e {FIRED_MARKER}", timeout=5)
                if fired.ok:
                    self.on_event("teach", f"Init: {step.retry}")
                    await self._practice(self._practice_spec)
                    continue
                return True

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
        except LaunchFailed as failed:
            # Not the player's fault: no life lost, the round simply starts again.
            self.phase, self.challenge, self.deadline = "intermission", None, None
            self.on_event("relaunch", f"The attack failed to start ({failed.reason[:80]}). Round {n} starts again.")
            await self.sleep(2.0)
        self._save()

    async def _read_vault(self) -> Report:
        report = await self.controller.read(config.VAULT_DIR)
        if report is None and self.controller.heartbeat.down:
            raise CrashSignal(f"the world stopped answering ({self.controller.heartbeat.last_error[:80]})")
        return report

    async def _play(self, n: int, diff: config.Difficulty) -> None:
        with ACTIVITY.doing("Saving a checkpoint of the world"):
            await self.controller.checkpoint(f"round {n}")
        report = None
        while report is None:
            report = await self._read_vault()
        baseline = baseline_of(report.vault)
        self.baseline = baseline     # the screen compares the vault against it
        with ACTIVITY.doing(f"The agent is preparing round {n}"):
            challenge = await self.make_challenge(n, diff, self.state, report)
        self.challenge = challenge
        self.phase = "active"
        self.on_event("challenge", f"Round {n}: {challenge.title}")
        if getattr(challenge, "taunt", ""):
            self.on_event("taunt", f"agent: {challenge.taunt}")

        await self.sleep(challenge.launch_after_s)
        before = report
        last = report
        pause = config.WORLD_READ_S
        watch = _Watch()
        try:
            try:
                with ACTIVITY.doing("The attack is starting"):
                    self.threat_pids = await challenge.launch(self.shell)
            except WorldUnreachable as exc:
                if self.controller.heartbeat.down:
                    raise CrashSignal(f"the world stopped answering ({exc})") from exc
                raise LaunchFailed(str(exc)) from exc
            self.deadline = self.clock() + challenge.time_limit_s + config.ROUND_GRACE_S
            started = self.clock()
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
                self._watch(challenge, watch, before, report, baseline, diff, started)
                if challenge.alive(report) is False:
                    # Threats end three ways: killed, fired (a threat becomes its
                    # payload), or lost with a dropped connection. Judging the
                    # vault tells the first two apart; say nothing before that.
                    if getattr(challenge, "dropped", False):
                        raise LaunchFailed("the connection running the attack dropped")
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
            self.agent_says("parting", held=False, files=", ".join(lost), title=challenge.title)
            self.init_says("lost", files=", ".join(lost))
        else:
            self.on_event("held", f"Round {n}: the vault held.")
            self.agent_says("parting", held=True, files="", title=challenge.title)
            self.init_says("held")
        await self.voices_quiet()
        if self.state.end_round(lost):
            await self._brick()

    async def _brick(self) -> None:
        """The final blow: truncate the dynamic linker so nothing can start."""
        self.phase = "falling"
        self.on_event("brick", "Too much is lost. The agent strikes at the machine itself.")
        self.init_says("fell")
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
        self.init_says("back", lives=self.state.lives)
        await self.voices_quiet()
        if self.after_crash is not None:
            await self.after_crash()
