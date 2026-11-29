"""Challenges: the JSON the antagonist writes, checked, built and run.

A challenge JSON (Layer 8's antagonist writes these; challenges/cache holds
hand-written ones):

{
  "title": "The Quiet Shredder",
  "taunt": "Your passwords look tired.",
  "hint": "Something new is listening in /etc.",        (fallback Init hint)
  "launch_after_s": 3,
  "setup": ["mkdir /var/tmp/fsck/den"],                   (root, antagonist rules)
  "threats": [{"name": "corruptor", "target": "passwd", "room": "/etc",
               "payload": "shred -u /etc/passwd",
               "guard": "none" | "respawn" | "warden",
               "guard_name": "warden", "guard_room": "/etc", "signal": "USR1"}],
  "decoys": [{"name": "corruptor", "room": "/var/tmp"}],
  "after_launch": ["echo $THREAT_1 > /etc/.corruptor"],   (clues; $THREAT_n $GUARD_n $DECOY_n)
  "solution": ["cd /etc", "cat .corruptor", "kill $THREAT_1"]
}

Each process the job starts runs /opt/fsck/bin/<name> <token> (see
world/runner.sh). The token is a short random code that also appears on
decoys, so it tells the player nothing; the engine uses it to know which
processes are the threats.
"""

from __future__ import annotations

import asyncio
import json
import posixpath
import random
import re
import secrets
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from fsck import config, rules
from fsck.protocol import Report, WorldBackend, WorldUnreachable
from fsck.shell import Shell
from fsck.world import depth, sealed_reason

RUN_DIR = "/opt/fsck/run"
BIN_DIR = "/opt/fsck/bin"
RUNNER = "/opt/fsck/runner.sh"
LAUNCHER = "/opt/fsck/fsck-launcher"
LAIR_ROOT = "/var/tmp/fsck"
CACHE_DIR = config.REPO_ROOT / "challenges" / "cache"

# Rooms a threat or decoy may stand in, besides the vault and under LAIR_ROOT.
LAIR_ROOMS = ("/srv", "/mnt", "/media", "/home", "/tmp", "/var/tmp", LAIR_ROOT)
WARDEN_SIGNALS = ("USR1", "USR2", "HUP", "INT", "QUIT")
NAME = re.compile(r"[a-z][a-z0-9-]{1,14}")   # process names are cut to 15 characters
RESERVED_NAMES = set(rules.PLAYER_RULES) | {
    "fsck-launcher", "sudo", "bash", "sh", "tini", "tail", "sleep", "init", "systemd", "kill", "ps",
}
PLACEHOLDER = re.compile(r"\$(THREAT|GUARD|DECOY)_([0-9]+)")


class ChallengeError(ValueError):
    pass


@dataclass(frozen=True)
class Threat:
    name: str
    target: str
    room: str
    payload: str
    guard: str = "none"
    guard_name: str = ""
    guard_room: str = ""
    signal: str = ""


@dataclass(frozen=True)
class Decoy:
    name: str
    room: str


@dataclass(frozen=True)
class Spec:
    title: str
    taunt: str
    hint: str
    launch_after_s: float
    setup: tuple[str, ...]
    threats: tuple[Threat, ...]
    decoys: tuple[Decoy, ...]
    after_launch: tuple[str, ...]
    solution: tuple[str, ...]


# ---------------------------------------------------------------- parsing


def parse_spec(raw: dict | str) -> Spec:
    """Read challenge JSON. Raises ChallengeError naming what is wrong."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ChallengeError(f"not JSON: {exc.msg}") from None
    if not isinstance(raw, dict):
        raise ChallengeError("a challenge must be a JSON object")

    def text(obj, key, default=None):
        value = obj.get(key, default)
        if not isinstance(value, str):
            raise ChallengeError(f"'{key}' must be text")
        return value

    def lines(key):
        value = raw.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ChallengeError(f"'{key}' must be a list of command lines")
        return tuple(value)

    threats_raw = raw.get("threats")
    if not isinstance(threats_raw, list) or not threats_raw:
        raise ChallengeError("'threats' must be a non-empty list")
    threats = []
    for i, t in enumerate(threats_raw, 1):
        if not isinstance(t, dict):
            raise ChallengeError(f"threat {i} must be an object")
        threats.append(Threat(
            name=text(t, "name"), target=text(t, "target"), room=text(t, "room"), payload=text(t, "payload"),
            guard=text(t, "guard", "none"), guard_name=text(t, "guard_name", ""),
            guard_room=text(t, "guard_room", ""), signal=text(t, "signal", "").upper().removeprefix("SIG"),
        ))
    decoys = []
    for i, d in enumerate(raw.get("decoys", []), 1):
        if not isinstance(d, dict):
            raise ChallengeError(f"decoy {i} must be an object")
        decoys.append(Decoy(name=text(d, "name"), room=text(d, "room")))
    delay = raw.get("launch_after_s", 3)
    if not isinstance(delay, (int, float)) or isinstance(delay, bool):
        raise ChallengeError("'launch_after_s' must be a number of seconds")
    return Spec(
        title=text(raw, "title"), taunt=text(raw, "taunt", ""), hint=text(raw, "hint", ""),
        launch_after_s=float(delay), setup=lines("setup"), threats=tuple(threats), decoys=tuple(decoys),
        after_launch=lines("after_launch"), solution=lines("solution"),
    )


# ---------------------------------------------------------------- checking


def _room_problem(room: str) -> str | None:
    if not room.startswith("/") or posixpath.normpath(room) != room:
        return f"room '{room}' must be a clean absolute path"
    if sealed_reason(room) or room.startswith("/opt/fsck"):
        return f"room '{room}' cannot be entered by the player"
    if depth(room) > config.MAX_DEPTH:
        return f"room '{room}' is deeper than {config.MAX_DEPTH} levels"
    allowed = room == config.VAULT_DIR or room in LAIR_ROOMS or room.startswith(LAIR_ROOT + "/")
    if not allowed:
        return f"room '{room}' is not allowed; use {config.VAULT_DIR}, {', '.join(LAIR_ROOMS)} or a room under {LAIR_ROOT}"
    return None


def _fill(line: str, spec: Spec) -> str:
    """Replace $THREAT_n etc. with sample process IDs, for checking."""
    return PLACEHOLDER.sub(lambda m: str({"THREAT": 4100, "GUARD": 4200, "DECOY": 4300}[m.group(1)] + int(m.group(2))), line)


def validate(spec: Spec, diff: config.Difficulty, present: set[str]) -> list[str]:
    """Everything wrong with a challenge for this round. Empty = playable."""
    problems: list[str] = []
    techniques = set(diff.techniques)

    def need(technique: str, why: str) -> None:
        if technique not in techniques:
            problems.append(f"{why} uses '{technique}', which is not unlocked until a later round")

    if len(spec.threats) != diff.threats:
        problems.append(f"round {diff.round} needs exactly {diff.threats} threat(s), not {len(spec.threats)}")
    if len(spec.decoys) > diff.decoys:
        problems.append(f"round {diff.round} allows at most {diff.decoys} decoys, not {len(spec.decoys)}")
    if spec.decoys:
        need("decoys", "a decoy")
    if not 0 <= spec.launch_after_s <= 10:
        problems.append("launch_after_s must be between 0 and 10")

    targets = [t.target for t in spec.threats]
    if len(set(targets)) != len(targets) and len(present) >= len(targets):
        problems.append("two threats target the same file")
    names_in_use = {t.name for t in spec.threats} | {t.guard_name for t in spec.threats if t.guard != "none"}

    for i, t in enumerate(spec.threats, 1):
        where = f"threat {i}"
        if not NAME.fullmatch(t.name) or t.name in RESERVED_NAMES:
            problems.append(f"{where}: name '{t.name}' must be 2-15 lowercase letters/digits/dashes and not a real command")
        if t.target not in config.VAULT_FILES:
            problems.append(f"{where}: target '{t.target}' is not a vault file ({', '.join(config.VAULT_FILES)})")
        elif t.target not in present:
            problems.append(f"{where}: target '{t.target}' is already gone")
        if (p := _room_problem(t.room)):
            problems.append(f"{where}: {p}")
        elif t.room != config.VAULT_DIR:
            need("lair", f"{where} standing outside the vault")
        check = rules.check_agent_line(t.payload)
        if not check.ok:
            problems.append(f"{where}: payload refused: {check.message}")
        vault_paths = re.findall(rf"{re.escape(config.VAULT_DIR)}/[^\s'\"]+", t.payload)
        if vault_paths != [f"{config.VAULT_DIR}/{t.target}"]:
            problems.append(f"{where}: payload must act on {config.VAULT_DIR}/{t.target} and nothing else in the vault")
        if t.guard not in ("none", "respawn", "warden"):
            problems.append(f"{where}: guard must be none, respawn or warden")
        if t.guard != "none":
            need(t.guard, where)
            if not NAME.fullmatch(t.guard_name) or t.guard_name in RESERVED_NAMES or t.guard_name == t.name:
                problems.append(f"{where}: guard_name '{t.guard_name}' must be a new valid name")
            if (p := _room_problem(t.guard_room)):
                problems.append(f"{where}: guard {p}")
            elif t.guard_room != config.VAULT_DIR:
                need("lair", f"{where}'s guard standing outside the vault")
        if t.guard == "warden":
            if t.signal not in WARDEN_SIGNALS:
                problems.append(f"{where}: warden signal must be one of {', '.join(WARDEN_SIGNALS)}")
            elif not any(t.signal in line for line in spec.after_launch):
                problems.append(f"{where}: no clue names the signal {t.signal}; the player could only guess")

    for i, d in enumerate(spec.decoys, 1):
        if not NAME.fullmatch(d.name) or d.name in RESERVED_NAMES:
            problems.append(f"decoy {i}: name '{d.name}' must be 2-15 lowercase letters/digits/dashes and not a real command")
        if (p := _room_problem(d.room)):
            problems.append(f"decoy {i}: {p}")
        elif d.room != config.VAULT_DIR:
            need("lair", f"decoy {i} standing outside the vault")
        if d.name in names_in_use:
            need("lookalike", f"decoy {i} sharing a threat's name")

    counts = {"THREAT": len(spec.threats), "GUARD": len(spec.threats), "DECOY": len(spec.decoys)}
    for where, group, as_root in (("setup", spec.setup, True), ("after_launch", spec.after_launch, True)):
        for line in group:
            for kind, n in PLACEHOLDER.findall(line):
                if not 1 <= int(n) <= counts[kind]:
                    problems.append(f"{where}: ${kind}_{n} does not exist")
                if kind == "GUARD" and spec.threats[int(n) - 1].guard == "none":
                    problems.append(f"{where}: ${kind}_{n} has no guard")
                if kind == "DECOY":
                    need("false_clue", f"{where} line naming a decoy")
            check = rules.check_agent_line(PLACEHOLDER.sub(lambda m: f"$THREAT_{m.group(2)}", line))
            if not check.ok:
                problems.append(f"{where}: '{line}' refused: {check.message}")
            for path in re.findall(r"(/[^\s'\"]+)", line):
                if path.startswith(config.VAULT_DIR + "/") and posixpath.basename(path) in config.VAULT_FILES:
                    problems.append(f"{where}: '{line}' touches a vault file directly; only payloads may")
    if "lair" not in techniques:
        for line in spec.after_launch:
            words = line.split()
            if words and words[-1].startswith("/") and posixpath.dirname(words[-1]) != config.VAULT_DIR:
                problems.append(f"after_launch: '{line}' leaves a clue outside {config.VAULT_DIR}; "
                                f"other rooms are not taught until a later round")
    problems += _clue_problems(spec, techniques)
    if spec.after_launch and not any(_hidden_target(l) for l in spec.after_launch):
        problems.append("after_launch must leave at least one hidden clue file (a name starting with .)")

    problems += _check_solution(spec)
    return problems


def _clue_problems(spec: Spec, techniques: set[str]) -> list[str]:
    """Clues must be enough to find every threat (playtest 28 Nov: a clue that
    only said 'look' made a round unwinnable)."""
    problems = []
    if not any(posixpath.dirname(l.split()[-1]) == config.VAULT_DIR for l in spec.after_launch if l.split()):
        problems.append(f"no clue in {config.VAULT_DIR}: the player is taught to start looking in the vault")
    # Every threat must be traceable from the vault, exactly: a clue in /etc
    # names its PID (from the lookalike round, its room is enough), or a clue in
    # /etc gives the exact folder of the clue that does. "Look in tmp for a
    # hidden note" left a player stuck one room away (playtest 28 Nov).
    room_is_enough = "lookalike" in techniques

    def where(line: str) -> str:
        return posixpath.dirname(line.split()[-1]) if line.split() else ""

    in_vault = [l for l in spec.after_launch if where(l) == config.VAULT_DIR]
    for n, t in enumerate(spec.threats, 1):
        def names_it(line: str, n=n, t=t) -> bool:
            return f"$THREAT_{n}" in line or (room_is_enough and t.room in line)

        direct = any(names_it(l) for l in in_vault)
        pointed = any(names_it(l) and any(re.search(rf"{re.escape(where(l))}(?![\w/.-])", v) for v in in_vault)
                      for l in spec.after_launch if where(l) not in ("", config.VAULT_DIR))
        if not (direct or pointed):
            how = f"$THREAT_{n} (its PID)" + (f" or its room {t.room}" if room_is_enough else "")
            problems.append(f"threat {n}: no clue names {how} in {config.VAULT_DIR}, or in a folder that a clue "
                            f"in {config.VAULT_DIR} names exactly; the player could not find it")
    return problems


def _hidden_target(line: str) -> bool:
    words = line.split()
    return bool(words) and posixpath.basename(words[-1]).startswith(".")


def _check_solution(spec: Spec) -> list[str]:
    """Walk the claimed solution: every line must be a command the player may
    type, kills must happen in the target's room, guards before their threats,
    wardens' threats with the right signal."""
    problems = []
    room = "/"
    killed: list[str] = []
    for raw in spec.solution:
        line = _fill(raw, spec)
        check = rules.check_player(line, cwd=room)
        if not check.ok:
            problems.append(f"solution: '{raw}' would be refused: {check.message}")
            continue
        if check.name == "cd":
            arg = line.split(maxsplit=1)[1] if " " in line else "/"
            room = posixpath.normpath(arg if arg.startswith("/") else posixpath.join(room, arg))
        elif check.name == "kill":
            sig = line.split()[1].lstrip("-").upper().removeprefix("SIG") if line.split()[1].startswith("-") else "TERM"
            if sig == "S":
                sig = line.split()[2].upper()
            for kind, n in PLACEHOLDER.findall(raw):
                t = spec.threats[int(n) - 1] if kind in ("THREAT", "GUARD") and int(n) <= len(spec.threats) else None
                if t is None:
                    continue
                where = t.room if kind == "THREAT" else t.guard_room
                if room != where:
                    problems.append(f"solution: '{raw}' is typed in {room}, but ${kind}_{n} stands in {where}")
                if kind == "THREAT" and t.guard == "warden" and sig != t.signal:
                    problems.append(f"solution: ${kind}_{n} needs kill -{t.signal}; any other signal fires it")
                if kind == "THREAT" and t.guard == "respawn" and f"GUARD_{n}" not in killed:
                    problems.append(f"solution: kills $THREAT_{n} before its guardian $GUARD_{n}; it would respawn")
                if kind == "GUARD" and t.guard == "warden":
                    problems.append(f"solution: kills the warden $GUARD_{n}; that fires the threat")
                killed.append(f"{kind}_{n}")
    for n in range(1, len(spec.threats) + 1):
        if f"THREAT_{n}" not in killed:
            problems.append(f"solution never kills $THREAT_{n}")
    return problems


# ---------------------------------------------------------------- building


@dataclass
class Job:
    job_id: str
    script: str
    threat_tokens: set[str]        # threats and their guards: alive = still dangerous
    all_tokens: set[str]
    clue_paths: list[str]
    target_of: dict[str, str] = field(default_factory=dict)   # threat token -> vault file


def build_job(spec: Spec, time_limit_s: float, job_id: str | None = None, seed: int | None = None) -> Job:
    """The bash script, run as root under the launcher, that starts a challenge."""
    rnd = random.Random(seed)
    job_id = job_id or secrets.token_hex(4)

    def token() -> str:
        return f"{rnd.getrandbits(16):04x}"

    q = shlex.quote
    lines = ["#!/bin/bash", f"# fsck challenge job {job_id}", "set -u", "umask 022", "cd /",
             f"D=$((EPOCHSECONDS + {int(round(time_limit_s))}))",
             f"mkdir -p {RUN_DIR} {BIN_DIR} {LAIR_ROOT} && chmod 700 {RUN_DIR}",
             # The agent's group number, from /etc/passwd (still readable when /etc/group is lost).
             "AGENT_GID=$(getent passwd agent | cut -d: -f4)"]
    names = sorted({t.name for t in spec.threats} | {d.name for d in spec.decoys}
                   | {t.guard_name for t in spec.threats if t.guard != "none"})
    for name in names:
        lines.append(f"install -m 755 {RUNNER} {BIN_DIR}/{name}")
    rooms = sorted({t.room for t in spec.threats} | {d.room for d in spec.decoys}
                   | {t.guard_room for t in spec.threats if t.guard != "none"})
    for room in rooms:
        if room.startswith(LAIR_ROOT + "/"):
            lines.append(f"mkdir -p {q(room)}")

    def conf(tok: str, **values: str) -> None:
        body = "\n".join(f"{k}={q(v)}" for k, v in values.items())
        lines.append(f"cat > {RUN_DIR}/{tok}.conf <<'FSCK_CONF'\n{body}\nFSCK_CONF")
        lines.append(f'echo "DEADLINE=$D" >> {RUN_DIR}/{tok}.conf')

    starts: list[str] = []
    threat_tokens, all_tokens = set(), set()
    target_of: dict[str, str] = {}
    for i, t in enumerate(spec.threats, 1):
        # By number: if /etc/group has been destroyed, the name "agent" no longer resolves.
        lines.append(f"chown 0:$AGENT_GID {config.VAULT_DIR}/{t.target} && chmod 664 {config.VAULT_DIR}/{t.target}")
        child = token()
        threat_tokens.add(child)
        target_of[child] = t.target
        if t.guard == "none":
            conf(child, ROLE="threat", PAYLOAD=t.payload)
            starts.append(f"( cd {q(t.room)} && exec {BIN_DIR}/{t.name} {child} ) & THREAT_{i}=$!")
            continue
        guard = token()
        threat_tokens.add(guard)
        role = "warded" if t.guard == "warden" else "threat"
        conf(child, ROLE=role, PAYLOAD=t.payload, SIGNAL=t.signal or "USR1")
        conf(guard, ROLE="warden" if t.guard == "warden" else "guardian", PAYLOAD=t.payload,
             SIGNAL=t.signal or "USR1", CHILD_NAME=t.name, CHILD_TOKEN=child, CHILD_ROOM=t.room)
        starts.append(
            f"( cd {q(t.guard_room)} && exec {BIN_DIR}/{t.guard_name} {guard} ) & GUARD_{i}=$!; "
            f"for _ in $(seq 40); do THREAT_{i}=$(pgrep -P $GUARD_{i} | head -1) && [ -n \"$THREAT_{i}\" ] && break; sleep 0.05; done"
        )
    for i, d in enumerate(spec.decoys, 1):
        tok = token()
        conf(tok, ROLE="decoy", PAYLOAD="")
        starts.append(f"( cd {q(d.room)} && exec {BIN_DIR}/{d.name} {tok} ) & DECOY_{i}=$!")
        all_tokens.add(tok)
    all_tokens |= threat_tokens
    rnd.shuffle(starts)   # start order would otherwise give away which PID is real
    lines += list(spec.setup)
    lines += starts
    lines += list(spec.after_launch)
    pid_vars = [f"THREAT_{i}" for i in range(1, len(spec.threats) + 1)]
    pid_vars += [f"GUARD_{i}" for i, t in enumerate(spec.threats, 1) if t.guard != "none"]
    pid_vars += [f"DECOY_{i}" for i in range(1, len(spec.decoys) + 1)]
    lines.append(f"{{ {'; '.join(f'echo {v}=${v}' for v in pid_vars)}; }} > {RUN_DIR}/{job_id}.pids")
    lines.append("wait")
    clue_paths = [line.split()[-1] for line in spec.after_launch if line.split()]
    return Job(job_id, "\n".join(lines) + "\n", threat_tokens, all_tokens, clue_paths, target_of)


# ---------------------------------------------------------------- running


@dataclass
class LaunchedChallenge:
    """A checked challenge, run on the world for one round (engine.Challenge)."""

    spec: Spec
    backend: WorldBackend
    time_limit_s: float
    seed: int | None = None
    job: Job | None = None
    pids: dict[str, int] = field(default_factory=dict)
    _task: asyncio.Task | None = None

    @property
    def title(self) -> str:
        return self.spec.title

    @property
    def targets(self) -> tuple[str, ...]:
        return tuple(t.target for t in self.spec.threats)

    @property
    def launch_after_s(self) -> float:
        return self.spec.launch_after_s

    @property
    def taunt(self) -> str:
        return self.spec.taunt

    @property
    def hint(self) -> str:
        return self.spec.hint

    def token_of(self, proc) -> str | None:
        if self.job is None or not proc.is_attack:
            return None
        tok = proc.args.rsplit(" ", 1)[-1]
        return tok if tok in self.job.all_tokens else None

    def kind_of(self, token: str) -> str:
        """threat, guard or decoy."""
        if token in self.job.target_of:
            return "threat"
        return "guard" if token in self.job.threat_tokens else "decoy"

    def secrets(self) -> tuple[set[str], set[str]]:
        """What a hint must never name: the clue files and the wardens' signals."""
        import posixpath
        names = {posixpath.basename(p) for p in (self.job.clue_paths if self.job else [])}
        signals = {t.signal for t in self.spec.threats if t.guard == "warden" and t.signal}
        return names, signals

    def target_of(self, proc) -> str | None:
        """The vault file a threat process is after (None for decoys and guards)."""
        if self.job is None or not proc.is_attack:
            return None
        return self.job.target_of.get(proc.args.rsplit(" ", 1)[-1])

    async def _root(self, script: str, timeout: float = 15) -> str:
        """Engine-internal commands: not shown in the player's terminal."""
        r = await self.backend.exec(script, timeout=timeout)
        if not r.ok:
            raise WorldUnreachable(f"challenge step failed (exit {r.code}): {r.stderr.strip()[:200]}")
        return r.stdout

    async def launch(self, shell: Shell) -> set[int]:
        self.job = build_job(self.spec, self.time_limit_s, seed=self.seed)
        path = f"{RUN_DIR}/{self.job.job_id}.sh"
        # Clear anything an earlier round left behind (a cleanup that could not
        # reach the world, or a launch that failed halfway): only one round runs at a time.
        await self._root(f"pkill -KILL -f '{BIN_DIR}/[a-z0-9-]+ [0-9a-f]{{4}}$'; "
                         f"mkdir -p {RUN_DIR} && find {RUN_DIR} -mindepth 1 -delete; true")
        await self._root(f"mkdir -p {RUN_DIR} && chmod 700 {RUN_DIR} && cat > {path} <<'FSCK_JOB'\n"
                         f"{self.job.script}FSCK_JOB\nchmod 700 {path}")
        def start() -> asyncio.Task:
            return asyncio.create_task(self.backend.exec(
                f"{LAUNCHER} {path}", timeout=self.time_limit_s + 300, as_root=False))

        self._task = start()
        starts = 1
        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            try:
                out = (await self.backend.exec(f"cat {RUN_DIR}/{self.job.job_id}.pids 2>/dev/null", timeout=5)).stdout
            except WorldUnreachable:
                out = ""   # one slow status check is not a failed launch
            if out.strip():
                self.pids = {k: int(v) for k, v in (l.split("=", 1) for l in out.split() if "=" in l) if v.isdigit()}
                break
            if self._task.done() and starts < 3:
                # The launcher's connection failed before the job ran: run it again.
                self._task = start()
                starts += 1
            await asyncio.sleep(0.1)
        else:
            raise WorldUnreachable("the challenge did not start within 15 seconds")
        return {pid for name, pid in self.pids.items() if not name.startswith("DECOY")}

    @property
    def dropped(self) -> bool:
        """The connection running the job failed. The world ends a command's
        processes when its connection goes, so the threats died with it: that
        is not the player's doing."""
        task = self._task
        return task is not None and task.done() and not task.cancelled() and task.exception() is not None

    def _ours(self, proc, tokens: set[str]) -> bool:
        return proc.is_attack and proc.args.rsplit(" ", 1)[-1] in tokens

    def alive(self, report: Report) -> bool | None:
        """Is any threat or guard still running? None if the table is unreadable."""
        if self.job is None or report.procs is None:
            return None
        return any(self._ours(p, self.job.threat_tokens) for p in report.procs)

    def threat_rooms(self, report: Report) -> set[str]:
        """Rooms with a live threat or guard in them (for door alerts)."""
        if self.job is None or report.procs is None:
            return set()
        return {p.cwd for p in report.procs if p.cwd and self._ours(p, self.job.threat_tokens)}

    async def cleanup(self, shell: Shell) -> None:
        if self.job is None:
            return
        pattern = "|".join(sorted(self.job.all_tokens))
        clues = " ".join(shlex.quote(p) for p in self.job.clue_paths if p.startswith("/"))
        try:
            await self._root(f"pkill -KILL -f '^/bin/bash {BIN_DIR}/[a-z0-9-]+ ({pattern})$'; "
                             f"rm -f {RUN_DIR}/{self.job.job_id}.* {' '.join(f'{RUN_DIR}/{t}.conf' for t in self.job.all_tokens)} {clues}; true")
        except WorldUnreachable:
            pass
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


# ---------------------------------------------------------------- the cache


GENERATED_DIR = Path.home() / ".fsck" / "generated"   # challenges the antagonist wrote that passed


def cached(round_number: int, generated: bool = False) -> list[Spec]:
    """Hand-written challenges for a round (the first is the example given to
    the antagonist), plus, with generated=True, ones the antagonist wrote earlier."""
    out = []
    dirs = [CACHE_DIR] + ([GENERATED_DIR] if generated else [])
    for d in dirs:
        for path in sorted(d.glob(f"round{round_number:02d}*.json")):
            try:
                out.append(parse_spec(path.read_text()))
            except ChallengeError:
                continue
    return out


def retarget(spec: Spec, present: set[str]) -> Spec:
    """Point threats whose file is already gone at files still there.
    Two threats may share a file only when too few files are left."""
    from dataclasses import replace

    if not present:
        return spec
    taken = {t.target for t in spec.threats if t.target in present}
    spare = [f for f in config.VAULT_FILES if f in present and f not in taken]
    pool = sorted(present)
    threats = []
    for i, t in enumerate(spec.threats):
        if t.target in present:
            threats.append(t)
            continue
        new = spare.pop(0) if spare else pool[i % len(pool)]
        payload = t.payload.replace(f"{config.VAULT_DIR}/{t.target}", f"{config.VAULT_DIR}/{new}")
        threats.append(replace(t, target=new, payload=payload))
    return replace(spec, threats=tuple(threats))


def make_from_cache(backend_of, seed: int | None = None):
    """Engine challenge factory: a valid cached challenge for the round.
    backend_of() returns the world backend (known only once connected)."""

    async def make(n: int, diff: config.Difficulty, state, report: Report):
        present = {f.name for f in report.vault.files if f.exists} if report.vault else set(config.VAULT_FILES)
        options = [r for r in (retarget(s, present) for s in cached(n)) if not validate(r, diff, present)]
        if not options:
            raise ChallengeError(f"no valid cached challenge for round {n} with {sorted(present)} present")
        spec = random.Random(seed).choice(options)
        return LaunchedChallenge(spec, backend_of(), float(diff.time_limit_s), seed=seed)

    return make
