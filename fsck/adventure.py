"""Adventure mode: untimed quests that teach bash as a developer uses it.

Init hands out treasure-hunt quests, each built around one practical skill
(find, grep -r, pipes, sort | uniq -c, tar, base64, scripts...). Now and then
the antagonist throws in a sabotage quest. Either can be skipped. Completing
one earns coins.

Safety: in adventure mode every command the player types runs as the ordinary
user `adventurer`, with limits on processes, memory and run time. Real bash,
but like any non-admin user it cannot change system files or use sudo; if the
world crashes anyway, it is restored as usual.

A quest (JSON, written by the model or by hand in challenges/quests):
    title, story, goal, reward (coins), skill, hints (3, gentlest first)
    setup:    bash run as adventurer inside the quest folder; it may print
              lines "ANSWER=<value>": the game keeps them and hands them to
              the check only, so the player cannot read the answer
    check:    bash run as adventurer in the quest folder; exit 0 = done
    solution: the commands a player would type, one per line

Before a quest is shown it is proven: set up in a scratch folder, the check
must fail, the solution runs, the check must pass. A quest that fails the
proof is never shown.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import re
import secrets
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from fsck import config, rules
from fsck.activity import ACTIVITY
from fsck.protocol import WorldBackend, WorldUnreachable

ADVENTURER = "adventurer"
HOME = f"/home/{ADVENTURER}"
QUEST_ROOT = f"{HOME}/quests"
PROOF_ROOT = "/var/tmp/.fsck-proof"
QUEST_DIR = config.REPO_ROOT / "challenges" / "quests"
STATE_FILE = Path.home() / ".fsck" / "adventure.json"
QUEST_LOG = Path.home() / ".fsck" / "quest-log"   # every quest handed out, to look up a confusing one
DEBUG_LOG = Path.home() / ".fsck" / "adventure.log"  # what happened behind the scenes (not shown to the player)


def debug(message: str) -> None:
    try:
        DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DEBUG_LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass
HINT_COST = 2
ADVENTURE_DEPTH = 8           # quests nest folders; rooms may be deeper than in rounds
SABOTAGE_EVERY = 3            # every third quest comes from the antagonist

# Limits on everything the adventurer runs: processes, CPU seconds, memory (KB), file size (KB).
LIMITS = "ulimit -u 256 -t 30 -v 4000000 -f 200000"


class QuestError(ValueError):
    pass


@dataclass(frozen=True)
class Quest:
    title: str
    story: str
    goal: str
    reward: int
    skill: str
    hints: tuple[str, ...]
    setup: str
    check: str
    solution: str
    by: str = "init"             # "init" or "agent" (a sabotage quest)


def parse_quest(raw: dict | str, by: str = "init") -> Quest:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise QuestError(f"not JSON: {exc.msg}") from None
    if not isinstance(raw, dict):
        raise QuestError("a quest must be a JSON object")

    def text(key: str, limit: int = 2000) -> str:
        value = raw.get(key)
        if isinstance(value, list):
            value = "\n".join(str(v) for v in value)
        if not isinstance(value, str) or not value.strip():
            raise QuestError(f"'{key}' must be non-empty text")
        if len(value) > limit:
            raise QuestError(f"'{key}' is too long")
        return value.strip()

    hints = raw.get("hints", [])
    if not isinstance(hints, list) or not all(isinstance(h, str) for h in hints):
        raise QuestError("'hints' must be a list of sentences")
    reward = raw.get("reward", 10)
    if not isinstance(reward, int) or isinstance(reward, bool):
        raise QuestError("'reward' must be a whole number of coins")
    return Quest(
        title=text("title", 60), story=text("story", 400), goal=text("goal", 300),
        reward=max(5, min(60, reward)), skill=text("skill", 80), hints=tuple(h.strip() for h in hints[:3]),
        setup=text("setup", 4000), check=text("check", 1500), solution=text("solution", 1500),
        by=by,
    )


# ---------------------------------------------------------------- checking


FORBIDDEN = [
    (re.compile(r"\bsudo\b|\bsu\b|\brunuser\b"), "no sudo or su: quests run as the ordinary user"),
    (re.compile(r"/opt/fsck"), "/opt/fsck is fsck's machinery"),
    (re.compile(r"\b(curl|wget|nc|ssh|apt|apt-get|pip)\b"), "the world has no network"),
    (re.compile(r":\(\)\s*\{"), "no fork bombs"),
    (re.compile(r"rm\s+-[a-zA-Z]*r[a-zA-Z]*\s+(/|~|\$HOME)(\s|$)"), "never remove whole folders like / or ~"),
]
# Only for the solution (commands a player types): setup may use words like "top" as variable names.
FULL_SCREEN = re.compile(r"(^|[|;&]\s*)(vim?|nano|less|more|top|htop|man)\b", re.M)


def solution_commands(solution: str) -> list[str]:
    """The solution's commands as bash reads them: lines are joined while a
    quote is still open (a command may span lines inside quotes)."""
    out, buffer = [], ""
    for line in solution.splitlines():
        buffer = f"{buffer}\n{line}" if buffer else line
        try:
            shlex.split(buffer, comments=True)
        except ValueError:
            continue                      # quote still open: keep reading
        if buffer.strip() and not buffer.strip().startswith("#"):
            out.append(buffer.strip())
        buffer = ""
    if buffer.strip():
        out.append(buffer.strip())        # unclosed to the end: let the checker say so
    return out


def quest_problems(q: Quest) -> list[str]:
    """What is wrong with a quest before it is even tried (pure logic)."""
    problems = []
    for name, script in (("setup", q.setup), ("check", q.check), ("solution", q.solution)):
        for pattern, why in FORBIDDEN:
            if pattern.search(script):
                problems.append(f"{name}: {why}")
    if FULL_SCREEN.search(q.solution):
        problems.append("solution: no full-screen programs (vim, less, top, man...)")
    for line in solution_commands(q.solution):
        c = rules.check_adventure(line, cwd=QUEST_ROOT)
        if not c.ok:
            problems.append(f"solution: '{line}' would be refused: {c.message}")
    if "ANSWER" in q.solution:
        problems.append("solution: the player cannot see ANSWER; find the value the way a player would")
    for name, text in (("goal", q.goal), ("story", q.story), ("hints", " ".join(q.hints))):
        if "ANSWER" in text or "$" in text and re.search(r"\$[A-Z_]{3,}", text):
            problems.append(f"{name}: mentions a placeholder like $ANSWER, which the player would see literally; "
                            f"describe what to look for in plain words instead")
    if len(q.hints) < 2:
        problems.append("give at least two hints, gentlest first")
    return problems


# ---------------------------------------------------------------- running on the world


def as_adventurer(script: str, cwd: str, env: dict[str, str] | None = None) -> str:
    """A root script that runs `script` as the adventurer, inside `cwd`, with limits."""
    exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in (env or {}).items())
    inner = (f"export HOME={HOME} USER={ADVENTURER} LOGNAME={ADVENTURER} {exports}; {LIMITS}; "
             f"cd -- {shlex.quote(cwd)} && {{ {script}\n}} 2>&1")
    return f"runuser -u {ADVENTURER} -- bash -c {shlex.quote(inner)}"


@dataclass
class Prepared:
    quest: Quest
    folder: str
    answers: dict[str, str]
    started: str = ""        # world time when set up: files newer than this are the player's work


async def _run(backend: WorldBackend, script: str, timeout: float = 40):
    return await backend.exec(script, timeout=timeout)


def _answers(output: str) -> dict[str, str]:
    out = {}
    for line in output.splitlines():
        m = re.match(r"^(ANSWER[A-Z0-9_]*)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


TREE = "find . -mindepth 1 -maxdepth 3 \\( -type f -printf '%p (%s bytes)\\n' -o -type d -printf '%p/\\n' \\) | sort | head -30"


def _tail(text: str, n: int = 500) -> str:
    text = text.strip()
    return text if len(text) <= n else "..." + text[-n:]


async def _report(backend: WorldBackend, scratch: str, what: str, setup_out: str, solution=None,
                  check_script: str = "", answers: dict | None = None) -> str:
    """What a developer would look at when a test fails: the files, the
    outputs, and a trace of the check showing the values it compared."""
    tree = await _run(backend, as_adventurer(TREE, scratch), timeout=20)
    parts = [what,
             f"setup printed: {_tail(setup_out, 300) or '(nothing)'}",
             f"files now:\n{_tail(tree.stdout, 900) or '(none)'}"]
    if solution is not None:
        parts.append(f"solution exited {solution.code}, printed: {_tail(solution.stdout, 400) or '(nothing)'}")
    if check_script:
        trace = await _run(backend, as_adventurer("set -x\n" + check_script, scratch, answers or {}), timeout=20)
        parts.append(f"check exited {trace.code}; its trace (set -x shows the values compared):\n"
                     f"{_tail(trace.stdout, 700)}")
    return "\n".join(parts)


async def prove(backend: WorldBackend, q: Quest) -> list[str]:
    """Set up in a scratch folder, check must fail, run the solution, check must pass.
    A failure comes with a report of what actually happened (for the model to fix it)."""
    scratch = f"{PROOF_ROOT}/{secrets.token_hex(4)}"
    try:
        made = await _run(backend, as_adventurer(f"mkdir -p {scratch} && chmod 700 {PROOF_ROOT} {scratch}", "/"))
        if not made.ok:
            return [f"could not make a scratch folder: {made.stdout[-200:]}"]
        setup = await _run(backend, as_adventurer(q.setup, scratch))
        if not setup.ok:
            return [await _report(backend, scratch, f"setup failed with exit {setup.code}.", setup.stdout)]
        answers = _answers(setup.stdout)
        before = await _run(backend, as_adventurer(q.check, scratch, answers))
        if before.ok:
            return [await _report(backend, scratch, "the check already passes before the player does anything.",
                                  setup.stdout, check_script=q.check, answers=answers)]
        solved = await _run(backend, as_adventurer(q.solution, scratch))
        after = await _run(backend, as_adventurer(q.check, scratch, answers))
        if not after.ok:
            return [await _report(backend, scratch, "after running the solution, the check still fails.",
                                  setup.stdout, solution=solved, check_script=q.check, answers=answers)]
        return []
    except WorldUnreachable as exc:
        return [f"the world did not answer ({exc})"]
    finally:
        try:
            await _run(backend, as_adventurer(f"rm -rf {scratch}", "/"), timeout=20)
        except WorldUnreachable:
            pass


def slug_of(title: str) -> str:
    """A folder name from a quest title: "The Lost Rune!" -> "the-lost-rune"."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "quest"


async def prepare(backend: WorldBackend, q: Quest, folder: str | None = None) -> Prepared:
    """Set the quest (or a lesson unit) up in its folder; keep its answers."""
    folder = folder or f"{QUEST_ROOT}/{slug_of(q.title)}"
    r = await _run(backend, as_adventurer(f"rm -rf {shlex.quote(folder)} && mkdir -p {shlex.quote(folder)}", "/"))
    if not r.ok:
        raise WorldUnreachable(f"could not make the quest folder: {r.stdout[-200:]}")
    setup = await _run(backend, as_adventurer(q.setup, folder))
    if not setup.ok:
        raise WorldUnreachable(f"the quest's setup failed: {setup.stdout[-200:]}")
    now = await _run(backend, "date +%s.%N", timeout=10)
    return Prepared(q, folder, _answers(setup.stdout), now.stdout.strip())


def outside(cwd: str | None, folder: str) -> bool:
    """The player stands outside the task's folder (None: not known, so no)."""
    if not cwd:
        return False
    cwd, folder = cwd.rstrip("/") or "/", folder.rstrip("/")
    return cwd != folder and not cwd.startswith(folder + "/")


def wrong_folder(cwd: str, folder: str) -> str:
    return f"You are in {cwd}, but this task's files are in {folder}. Nothing there changed. Type: cd {folder}"


async def player_changes(backend: WorldBackend, p: Prepared) -> str:
    """The files the player has created or changed in the quest folder, with the
    start of each one's contents (for Init's feedback)."""
    if not p.started:
        return ""
    script = (f"find . -type f -newermt @{p.started} -size -8k | head -8 | while read -r f; do "
              f"echo \"== $f\"; head -c 300 \"$f\"; echo; done")
    try:
        r = await _run(backend, as_adventurer(script, p.folder), timeout=20)
    except WorldUnreachable:
        return ""
    return r.stdout[-2500:]


FEEDBACK_SYSTEM = """You are Init, the spirit of PID 1, guiding a player who is learning bash in a treasure-hunt game.
The player just tried to complete a quest, but the check says the goal is not met.
Tell them specifically what is wrong with their attempt, in one or two plain sentences, so they can fix it themselves.
Point at the mistake (e.g. "you counted the folders as well as the files", "the code went into the wrong file",
"there is an extra space after the number", "your script was never run").
NEVER state the answer itself or any of its values, and never give a complete command that solves the quest.
Naming a command or option to look at is fine. Speak plainly, no figures of speech.
Answer as JSON: {"line": "..."}"""


def feedback_leaks(line: str, p: Prepared) -> bool:
    """A feedback line that gives the answer away."""
    for value in p.answers.values():
        v = value.strip()
        if len(v) >= 2 and v.lower() in line.lower():
            return True
    for cmd in p.quest.solution.splitlines():
        c = " ".join(cmd.split())
        if len(c) >= 12 and c in " ".join(line.split()):
            return True
    return False


async def explain_miss(settings, p: Prepared, recent: list[tuple[str, str]], changes: str) -> str | None:
    """The model's specific, answer-free feedback on a missed attempt, or None."""
    from fsck.llm import chat, json_from

    tried = "\n".join(f"$ {cmd}\n{out[:400]}" for cmd, out in recent[-5:]) or "(no commands yet)"
    user = (f"Quest goal: {p.quest.goal}\n"
            f"The check that decides success (bash, run in the quest folder):\n{p.quest.check}\n"
            f"Secret values the check compares against (NEVER reveal these): {p.answers or 'none'}\n"
            f"The player's last commands and their output:\n{tried}\n"
            f"Files the player created or changed, with their contents:\n{changes or '(none)'}")
    try:
        reply = await chat([{"role": "system", "content": FEEDBACK_SYSTEM}, {"role": "user", "content": user}],
                           settings=settings, timeout=10, temperature=0.4, max_tokens=150)
        line = " ".join(str(json_from(reply.text).get("line", "")).split())
    except Exception:   # noqa: BLE001 - feedback must never stop the game
        return None
    if not line or len(line) > 300 or feedback_leaks(line, p):
        return None
    return line


async def folder_state(backend: WorldBackend, p: Prepared) -> str:
    """A fingerprint of the quest folder: names, sizes and times of everything in it.
    It changes when the player writes, creates or removes something there."""
    try:
        r = await _run(backend, as_adventurer("find . -printf '%p %s %T@\\n' | sort | sha256sum", p.folder), timeout=20)
    except WorldUnreachable:
        return ""
    return r.stdout.strip()


async def is_done(backend: WorldBackend, p: Prepared) -> bool:
    try:
        r = await _run(backend, as_adventurer(p.quest.check, p.folder, p.answers), timeout=20)
    except WorldUnreachable:
        return False
    return r.ok


# ---------------------------------------------------------------- hand-written quests


def catalog(by: str | None = None) -> list[Quest]:
    out = []
    for path in sorted(QUEST_DIR.glob("*.json")):
        try:
            raw = json.loads(path.read_text())
            q = parse_quest(raw, by=raw.get("by", "init"))
        except (QuestError, ValueError):
            continue
        if by is None or q.by == by:
            out.append(q)
    return out


# ---------------------------------------------------------------- the model writes quests

SKILLS = (
    "find files by name or type with find",
    "search inside many files with grep -r and grep -n",
    "count with wc -l and pipes",
    "find the most common item with sort | uniq -c | sort -n",
    "pick columns with cut or awk",
    "read a specific line with head, tail or sed -n",
    "unpack an archive with tar -xzf",
    "decode text with base64 -d",
    "compare two files with diff",
    "build a file with echo, > and >>",
    "find files by size or age with find -size / -newer",
    "write a small script with a for loop, chmod +x and run it",
    "loop over files with for or xargs",
    "make a shortcut with ln -s",
    "transform text with tr or sed s///",
    "check a file's fingerprint with sha256sum",
)

QUEST_SYSTEM = """You design quests for fsck's adventure mode: a game where the player learns bash by doing things a developer really does.
Make it a game, not a chore: treasure, secret codes, locked chests, scrolls, runes, maps, ciphers. The skill must be real and practical.
Answer with ONE JSON object and nothing else:
{
 "title": 2-5 words in Title Case,
 "story": 1-2 sentences that set the scene (in character as %(voice)s),
 "goal": exactly what to do, in one or two plain sentences, including any file the player must create,
 "reward": coins, 10 to 40 (harder = more),
 "skill": the bash skill this teaches,
 "hints": [3 hints, gentlest first; the last may name the command],
 "setup": bash that builds the quest's files inside the current folder (relative paths only); it may print ANSWER=<value> lines: the game keeps them secret and gives them to the check,
 "check": bash run in the quest folder that exits 0 only when the goal is met; it may use $ANSWER (or $ANSWER_1 ...) from setup,
 "solution": the exact commands a player would type to meet the goal, one per line, run in the quest folder
}
Rules:
- Everything runs as an ordinary user with no network; never use sudo, su, curl, wget, apt, vim, less, man or top.
- setup and solution use relative paths inside the quest folder; reading system files such as /etc/passwd is fine.
- The answer must not be readable directly: hide it in the puzzle (inside many files, an archive, base64, a column...), never in a file named answer or solution.
- Every part of the goal must change the result: no steps that cannot affect what the check tests
  (e.g. "remove characters, then count the lines" is wrong: removing characters does not change the count).
- The goal must be exact: say precisely what to count, find or write and in what form (e.g. "count only the
  files, not folders, anywhere under hidden/", "write just the number into vault/combination").
  The check must test exactly what the goal says, nothing more.
- The check must fail before the player acts, and pass after the solution. Test your solution in your head:
  grep on several files prints "file:line", so use grep -h when only the line is wanted.
- Use random values in setup (e.g. $RANDOM, shuf) so each quest is different, and pass them to the check with ANSWER=.
- Teach this skill: %(skill)s.
- Do not repeat these quest titles: %(used)s.
Example:
%(example)s"""

SABOTAGE_VOICE = ("the antagonist, a cold, clever AI that has sabotaged the player's files and dares them to undo it "
                  "(the 'treasure' is undoing the damage)")
INIT_VOICE = "Init, the machine's guardian spirit, who rewards the player with treasure"


REVIEW_SYSTEM = """You review quests for a game that teaches beginners bash.
Fail a quest ONLY for a problem that would confuse a beginner or make a correct attempt fail:
- the goal contradicts itself, or asks for a step that cannot change the result
  (e.g. "remove characters from the lines, then count the lines": removing characters does not change the count)
- the check tests something the goal does not ask for, or misses something it does ask for
- the goal does not say which file to write or what exactly goes in it, when the check needs a file
- the goal is so vague a beginner cannot tell what "done" looks like
Do NOT fail a quest for: not naming which command to use (finding that is the puzzle), ties or edge cases that
the setup cannot produce, whitespace the check already ignores, or extra clarifications a reasonable reader
would assume. When in doubt, pass it.
Answer as JSON: {"ok": true or false, "problems": ["only blocking problems, each said plainly with how to fix it"]}"""


async def review_quest(settings: config.Settings, q: Quest) -> list[str]:
    """A second model call checks the quest reads clearly and matches its check."""
    from fsck.llm import chat, json_from

    user = f"Goal: {q.goal}\nCheck (bash):\n{q.check}\nIntended solution:\n{q.solution}"
    try:
        reply = await chat([{"role": "system", "content": REVIEW_SYSTEM}, {"role": "user", "content": user}],
                           settings=settings, model=settings.review_model, timeout=12, temperature=0.1,
                           max_tokens=1500, think=False,
                           # Groq does not serve this model under the key's
                           # zero-retention rule: take the fastest that does.
                           provider={"sort": "latency"})
        # Reasoning models may think aloud first: keep only what follows.
        verdict = json_from(re.sub(r"<think>.*?</think>", "", reply.text, flags=re.S))
    except Exception:   # noqa: BLE001 - if the reviewer is unavailable, do not block the quest
        return []
    if verdict.get("ok") is True:
        return []
    return [f"review: {p}" for p in verdict.get("problems", []) if isinstance(p, str)][:4] or ["review: the goal is unclear"]


async def write_quest(settings: config.Settings, skill: str, used: list[str], by: str = "init",
                      example: Quest | None = None, prover=None) -> Quest:
    """The model writes a quest. Problems found by the checks, and (with
    `prover`) by a real test run on the world, go back to it to fix."""
    from fsck.llm import LLMError, chat_with_retries, json_from

    ex = json.dumps({k: v for k, v in dataclasses.asdict(example).items() if k != "by"}, indent=1) if example else "(none)"
    system = QUEST_SYSTEM % {"voice": SABOTAGE_VOICE if by == "agent" else INIT_VOICE, "skill": skill,
                             "used": ", ".join(used[-12:]) or "none", "example": ex}
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": "Write the quest as one JSON object."}]
    problems: list[str] = []
    for _ in range(3):
        try:
            reply = await chat_with_retries(messages, settings=settings, timeout=40, max_tokens=2000)
        except LLMError as exc:
            raise QuestError(exc.short) from exc
        try:
            q = parse_quest(json_from(reply.text), by=by)
            problems = quest_problems(q)
            if not problems:
                problems = await review_quest(settings, q)
            if not problems and prover is not None:
                problems = [f"test run: {p}" for p in await prover(q)]
        except (QuestError, LLMError) as exc:
            q, problems = None, [str(exc)]
        if q is not None and not problems:
            return q
        messages = messages + [{"role": "assistant", "content": reply.text},
                               {"role": "user", "content": "Rejected:\n- " + "\n- ".join(problems[:6])
                                + "\nRead what actually happened above, find the real mistake, fix it, "
                                  "and answer with the corrected JSON object only."}]
    raise QuestError(" | ".join(p.splitlines()[0] for p in problems[:3]) or "no valid quest")


# ---------------------------------------------------------------- state and the loop


@dataclass
class AdventureState:
    coins: int = 0
    completed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    count: int = 0
    practiced: list[str] = field(default_factory=list)   # commands practised in lesson units

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), indent=2)

    @classmethod
    def load(cls, path: Path | None = None) -> "AdventureState":
        # The location is looked up when used, not when this module loads,
        # so tests (and anything else) can point it elsewhere.
        path = path or STATE_FILE
        try:
            return cls(**json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self, path: Path | None = None) -> None:
        path = path or STATE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json())


@dataclass
class Adventure:
    """Hands out quests one after another; the screen reports what the player does."""
    backend: WorldBackend
    on_event: callable = lambda kind, msg: None
    settings: config.Settings | None = None
    state: AdventureState = field(default_factory=lambda: AdventureState.load())
    state_path: Path | None = None             # None = STATE_FILE, looked up when saving
    current: Prepared | None = None
    hints_shown: int = 0
    unit_at: tuple[int, int] | None = None      # (unit, of) while a lesson runs
    _lesson_task: asyncio.Task | None = None
    events: asyncio.Queue = field(default_factory=asyncio.Queue)
    _next: asyncio.Task | None = None

    def notice(self, kind: str, **data) -> None:
        self.events.put_nowait((kind, data))

    def _save(self) -> None:
        self.state.save(self.state_path)

    # -- choosing the next quest

    def _kind(self, n: int) -> str:
        return "agent" if n % SABOTAGE_EVERY == SABOTAGE_EVERY - 1 else "init"

    async def _make(self, by: str) -> Quest:
        """A proven quest: the model's if it passes the proof, else a hand-written one."""
        used = self.state.completed + self.state.skipped
        pool = catalog(by) or catalog("init")
        example = random.choice(pool) if pool else None
        if self.settings is not None:
            skill = random.choice(SKILLS)
            try:
                return await write_quest(self.settings, skill, used, by=by, example=example,
                                         prover=lambda q: prove(self.backend, q))
            except QuestError as exc:
                debug(f"quest by the model rejected ({skill}): {exc}; using a prepared quest")
        fresh = [q for q in pool if q.title not in used] or pool
        random.shuffle(fresh)
        for q in fresh:
            if not await prove(self.backend, q):
                return q
        raise QuestError("no quest could be proven")

    def _prefetch(self) -> None:
        if self._next is None:
            async def make_marked(by: str) -> Quest:
                with ACTIVITY.doing("Init is writing your next quest", background=True):
                    return await self._make(by)
            self._next = asyncio.create_task(make_marked(self._kind(self.state.count)))

    # -- the loop

    async def run(self) -> None:
        self.on_event("adventure", f"Adventure mode: no clock, no lives. You have {self.state.coins} coins. "
                                   f"Type quest to see your goal, hint for a hint ({HINT_COST} coins), "
                                   f"skip to pass on a quest.")
        while True:
            self._prefetch()
            if not self._next.done():
                self.on_event("note", "Init is preparing your quest… (writing, reviewing and test-running it)")
            try:
                with ACTIVITY.doing("Init is preparing your quest"):
                    q = await self._next
            except Exception as exc:   # noqa: BLE001
                self._next = None
                debug(f"no quest could be made: {exc}")
                self.on_event("note", "Init is still preparing your next quest…")
                await asyncio.sleep(5)
                continue
            self._next = None
            with ACTIVITY.doing("Setting up the quest"):
                self.current = await prepare(self.backend, q)
            self._log(self.current)
            self.state.count += 1
            self._save()
            self.hints_shown = 0
            covers = commands_in(q.solution)
            async def lesson_marked(q=q, covers=covers):
                with ACTIVITY.doing("Init is writing a lesson for this quest", background=True):
                    return await self._make_lesson(q, covers)
            self._lesson_task = asyncio.create_task(lesson_marked())
            self._announce(self.current)
            self._prefetch()           # write the next one while this one is played
            outcome = await self._offer_lesson(q, covers)
            if outcome == "lesson":
                outcome = await self._run_lesson(q)
            if outcome in ("start", "lesson-done"):
                if outcome == "lesson-done":
                    # A clear line between the lesson and the quest (playtest 29 Nov).
                    self.on_event("quest_back", q.title)
                    self.goal_lines(self.current)
                outcome = await self._play(self.current)
            if outcome == "done":
                self.state.coins += q.reward
                self.state.completed.append(q.title)
                voice = "agent" if q.by == "agent" else "init"
                line = ("You undid my work. Take your coins; it will not happen twice." if q.by == "agent"
                        else f"Treasure! The quest is complete.")
                self.on_event("treasure", f"+{q.reward} coins (you have {self.state.coins})")
                self.on_event(voice, line)
            else:
                self.state.skipped.append(q.title)
                self.on_event("note", "Quest skipped. Here comes another.")
            self.current = None
            self._save()
            await asyncio.sleep(1.5)

    # -- lessons

    async def _make_lesson(self, q: Quest, covers: list[str]) -> Lesson:
        if self.settings is not None and covers:
            try:
                return await write_lesson(self.settings, q, covers, learner_profile(self.state), self.backend)
            except QuestError as exc:
                debug(f"lesson by the model rejected for '{q.title}': {exc}; using a plain lesson")
        return plain_lesson(covers)

    async def _offer_lesson(self, q: Quest, covers: list[str]) -> str:
        self.on_event("offer", f"This quest uses: {', '.join(covers) or 'nothing new'}. "
                               f"Type lesson to learn every one of them first, or start to begin the quest now.")
        while True:
            kind, data = await self.events.get()
            if kind == "start":
                # Say so: a silent start looked like nothing happened (playtest 29 Nov).
                p = self.current
                inside = bool(data.get("cwd")) and not outside(data["cwd"], p.folder)
                where = "" if inside else f" Go to its folder: cd {p.folder}"
                self.on_event("init", f"The quest has begun.{where} Type quest to see the goal again.")
                return "start"
            if kind in ("lesson", "skip"):
                return "skipped" if kind == "skip" else kind
            if kind == "command":
                # Getting straight to work counts as choosing to start: keep the
                # command so the quest sees it.
                self.events.put_nowait((kind, data))
                return "start"
            if kind == "quest":
                self.goal_lines(self.current)
            elif kind == "hint":
                self.on_event("note", "Hints come once the quest starts. Type lesson or start.")

    async def _run_lesson(self, q: Quest) -> str:
        if not self._lesson_task.done():
            self.on_event("note", "Init is preparing your lesson…")
        with ACTIVITY.doing("Init is preparing your lesson"):
            lesson = await self._lesson_task
        n = len(lesson.units)
        self.on_event("lesson", lesson.title)
        self.on_event("meta", f"{n} unit{'s' if n != 1 else ''} · skip skips a unit · start jumps to the quest")
        base = f"{PRACTICE_ROOT}/{slug_of(q.title)}"
        self._log_lesson(q, lesson)
        for i, unit in enumerate(lesson.units, 1):
            self.unit_at = (i, n)
            try:
                with ACTIVITY.doing(f"Setting up unit {i}"):
                    p = await prepare(self.backend, unit.as_quest(), folder=f"{base}/unit-{i}")
            except WorldUnreachable as exc:
                debug(f"unit {i} of '{q.title}' could not be set up: {exc}")
                self.on_event("note", f"Unit {i} could not be prepared; moving on to the next.")
                continue
            self.on_event("unit", f"Unit {i}/{n} · {unit.title}")
            # Each unit has its own files. Playtest 29 Nov: the player stayed in
            # unit 1's folder, practised on its files, and nothing answered.
            self.on_event("goto", p.folder)
            self.on_event("init", unit.concept)
            try:
                with ACTIVITY.doing("Init is running the demo"):
                    demo = await _run(self.backend, as_adventurer(unit.demo, p.folder), timeout=20)
                self.on_event("demo", unit.demo)
                for line in demo.stdout.rstrip().splitlines()[:12]:
                    self.on_event("demo_out", line)
            except WorldUnreachable:
                pass
            self.hints_shown = 0
            self.goal_lines(p, label="Your turn")
            outcome = await self._play(p, expect=unit.expect)
            if outcome == "start":
                break
            if outcome == "done":
                for cmd in unit.teaches:
                    if cmd not in self.state.practiced:
                        self.state.practiced.append(cmd)
                self._save()
                self.on_event("unit_done", f"Unit {i} done")
            else:
                self.on_event("note", f"Unit {i} skipped.")
        self.unit_at = None
        return "lesson-done"

    def _announce(self, p: Prepared) -> None:
        q = p.quest
        who = "agent" if q.by == "agent" else "init"
        self.on_event("sabotage" if q.by == "agent" else "quest", q.title)
        self.on_event("meta", f"◆ {q.reward} coins · skill: {q.skill}")
        self.on_event(f"{who}_story", q.story)
        self.goal_lines(p)

    def goal_lines(self, p: Prepared | None = None, label: str = "Goal") -> None:
        p = p or self.current
        if p is None:
            self.on_event("note", "No quest right now; one is on its way.")
            return
        self.on_event("task" if label == "Your turn" else "goal", p.quest.goal)
        self.on_event("folder", p.folder)

    def _log_lesson(self, q: Quest, lesson: Lesson) -> None:
        try:
            QUEST_LOG.mkdir(parents=True, exist_ok=True)
            name = f"{self.state.count:03d}-{slug_of(q.title)}-lesson.json"
            (QUEST_LOG / name).write_text(json.dumps(dataclasses.asdict(lesson), indent=2))
        except (OSError, TypeError):
            pass

    def _log(self, p: Prepared) -> None:
        try:
            QUEST_LOG.mkdir(parents=True, exist_ok=True)
            name = f"{self.state.count + 1:03d}-{Path(p.folder).name}.json"
            (QUEST_LOG / name).write_text(json.dumps(
                {**dataclasses.asdict(p.quest), "folder": p.folder, "answers": p.answers}, indent=2))
        except OSError:
            pass

    async def _play(self, p: Prepared, expect: tuple[str, ...] = ()) -> str:
        """Wait until the task is done (its check passes; or, for a plain lesson
        unit, a command with the `expect` words runs without error)."""
        last = await folder_state(self.backend, p)
        wrong = 0
        warned_in: str | None = None   # the folder the player was last told is the wrong one
        recent: list[tuple[str, str]] = []
        while True:
            kind, data = await self.events.get()
            if kind == "skip":
                return "skipped"
            if kind == "start" and self.unit_at is not None:
                return "start"
            if kind == "quest":
                self.goal_lines(p)
            elif kind == "hint":
                self._hint(p)
            elif kind == "command":
                if data.get("text"):
                    recent.append((data["text"], data.get("output", "")))
                    del recent[:-8]
                cwd = data.get("cwd")
                away = outside(cwd, p.folder) and not data.get("moved")
                if not away:
                    warned_in = None
                if expect:
                    # Practice: the command ran (exit 0, or 1, which grep and diff use for
                    # "no match" / "files differ") and uses what the unit teaches.
                    if data.get("code") in (0, 1) and all(w in data.get("cmd", "") for w in expect):
                        return "done"
                    if away and warned_in != cwd:
                        warned_in = cwd
                        self.on_event("init", wrong_folder(cwd, p.folder))
                    elif not data.get("moved"):
                        self.on_event("init", f"Not yet: this unit practises {' '.join(expect)}. "
                                              "Use it in a command that runs without an error.")
                    continue
                with ACTIVITY.doing("Checking your work"):
                    done = await is_done(self.backend, p)
                if done:
                    return "done"
                # Say so when an attempt did not meet the goal (playtest 29 Nov:
                # silence after a wrong answer left the player guessing).
                with ACTIVITY.doing("Checking your work"):
                    now = await folder_state(self.backend, p)
                if now and now != last:
                    wrong += 1
                    specific = None
                    if self.settings is not None:
                        with ACTIVITY.doing("Init is looking at your attempt"):
                            specific = await explain_miss(self.settings, p, recent,
                                                          await player_changes(self.backend, p))
                    if specific:
                        self.on_event("init", f"Not quite: {specific}")
                    else:
                        more = " Type quest to reread it, or hint for help." if wrong == 1 else ""
                        self.on_event("init", f"Not quite: the goal is not met yet.{more}")
                elif away and warned_in != cwd:
                    # The check only looks in the task's folder. Playtest 29 Nov: work
                    # done in the wrong folder got no answer at all.
                    warned_in = cwd
                    self.on_event("init", wrong_folder(cwd, p.folder))
                last = now

    def _hint(self, p: Prepared) -> None:
        if self.hints_shown >= len(p.quest.hints):
            self.on_event("note", "No more hints for this quest. The goal again: " + p.quest.goal)
            return
        if self.state.coins < HINT_COST and self.hints_shown > 0:
            self.on_event("note", f"A hint costs {HINT_COST} coins and you have {self.state.coins}. The first hint is free.")
            return
        cost = 0 if self.hints_shown == 0 else HINT_COST
        self.state.coins -= cost
        self.hints_shown += 1
        self.on_event("init", f"Hint {self.hints_shown}: {p.quest.hints[self.hints_shown - 1]}"
                              + (f"  (-{cost} coins)" if cost else "  (free)"))
        self._save()


# ---------------------------------------------------------------- lessons before a quest
#
# The player chooses per quest: `lesson` first, or `start` the quest at once.
# The agent designs the lesson; the structure is fixed:
#     lesson = 1-5 units, simplest first, together covering EVERY command the
#              quest's solution uses (a player may start from scratch)
#     unit   = concept (what and why), demo (Init runs an example: real output),
#              task (the player does it), check (proven like a quest), hints
# Determinism is in the structure; the content is the agent's. Anything that
# must hold is checked by running it: each unit is set up in a scratch folder,
# its demo must run, its check must fail before and pass after its solution.
# If the agent's lesson fails, a plain one is built from the spell book.

PRACTICE_ROOT = f"{HOME}/practice"
_SHELL_WORDS = {"do", "done", "then", "fi", "for", "in", "if", "while", "else", "{", "}", "true", "false",
                "exit", "test", "["}


def commands_in(script: str) -> list[str]:
    """The programs a script runs, in order: the first word of each command
    (after |, &&, ||, ;, do, then), and what xargs or -exec runs.
    `for x in ...` is skipped; ./x counts as running a script."""
    found: list[str] = []
    for line in script.splitlines():
        line = line.split(" #", 1)[0]
        # Quoted text is not commands, except $(...) inside double quotes:
        # "$(base64 -d secret.b64)" runs base64.
        line = re.sub(r"'[^']*'|\"[^\"]*\"",
                      lambda m: " ; ".join(re.findall(r"\$\([^)]*\)", m.group(0))) if m.group(0)[0] == '"' else " ",
                      line)
        line = re.sub(r"\bfor\s+\w+\s+in\b[^;]*;?", " ; ", line)        # for i in 1 2 3;
        line = re.sub(r"\b(do|then|else)\b", " ; ", line)
        for part in re.split(r"\|\||&&|[|;]|\$\(|`", line):
            words = [w for w in re.findall(r"[A-Za-z0-9_./+=-]+", part) if w not in _SHELL_WORDS]
            while words and "=" in words[0] and not words[0].startswith("-"):
                words = words[1:]                                          # VAR=value before a command
            if not words:
                continue
            first = words[0]
            found.append("./script" if first.startswith("./") else first)
            for j, w in enumerate(words):
                if w in ("xargs", "-exec") and j + 1 < len(words):
                    k = j + 1
                    while k < len(words) and words[k].startswith("-"):
                        k += 1
                    if k < len(words):
                        found.append(words[k])
    out: list[str] = []
    for name in found:
        if name not in out and not name.startswith("-") and not name[0].isdigit():
            out.append(name)
    return out


@dataclass(frozen=True)
class Unit:
    title: str
    teaches: tuple[str, ...]
    concept: str
    demo: str
    task: str
    setup: str
    check: str
    solution: str
    hints: tuple[str, ...]
    expect: tuple[str, ...] = ()     # plain units only: done when a command with these words runs

    def as_quest(self) -> Quest:
        return Quest(title=self.title, story=self.concept, goal=self.task, reward=0, skill=", ".join(self.teaches),
                     hints=self.hints, setup=self.setup, check=self.check or "false", solution=self.solution)


@dataclass(frozen=True)
class Lesson:
    title: str
    covers: tuple[str, ...]
    units: tuple[Unit, ...]
    by: str = "agent"               # "agent" or "plain"


def parse_lesson(raw: dict, covers: list[str]) -> Lesson:
    if not isinstance(raw, dict):
        raise QuestError("a lesson must be a JSON object")
    units = []
    for i, u in enumerate(raw.get("units", []), 1):
        if not isinstance(u, dict):
            raise QuestError(f"unit {i} must be an object")

        def text(key: str, empty: str | None = None) -> str:
            v = u.get(key)
            if isinstance(v, list):
                v = "\n".join(str(x) for x in v)
            if (v is None or (isinstance(v, str) and not v.strip())) and empty is not None:
                return empty
            if not isinstance(v, str) or not v.strip():
                raise QuestError(f"unit {i}: '{key}' must be non-empty text")
            return v.strip()

        teaches = u.get("teaches", [])
        teaches = [teaches] if isinstance(teaches, str) else teaches
        hints = [str(h) for h in u.get("hints", []) if str(h).strip()]
        units.append(Unit(title=text("title")[:60], teaches=tuple(str(t) for t in teaches), concept=text("concept"),
                          demo=text("demo"), task=text("task"), setup=text("setup", empty="true"), check=text("check"),
                          solution=text("solution"), hints=tuple(hints[:3])))
    if not units:
        raise QuestError("a lesson needs at least one unit")
    return Lesson(str(raw.get("title", "Before the quest"))[:60], tuple(covers), tuple(units[:5]))


def lesson_problems(lesson: Lesson) -> list[str]:
    problems = []
    used: set[str] = set()
    for i, u in enumerate(lesson.units, 1):
        problems += [f"unit {i}: {p}" for p in quest_problems(u.as_quest())]
        c = rules.check_adventure(u.demo)
        if not c.ok:
            problems.append(f"unit {i}: demo '{u.demo}' would be refused: {c.message}")
        used |= set(commands_in(u.solution)) | set(commands_in(u.demo))
    missing = [cmd for cmd in lesson.covers if cmd not in used]
    if missing:
        problems.append(f"no unit teaches {', '.join(missing)}, which the quest needs: every command must be taught")
    return problems


async def prove_unit(backend: WorldBackend, u: Unit) -> list[str]:
    """Set up a scratch copy: the demo must run, the check must fail, the
    solution must make it pass."""
    scratch = f"{PROOF_ROOT}/unit-{secrets.token_hex(4)}"
    try:
        made = await _run(backend, as_adventurer(f"mkdir -p {scratch} && chmod 700 {PROOF_ROOT} {scratch}", "/"))
        if not made.ok:
            return ["could not make a scratch folder"]
        setup = await _run(backend, as_adventurer(u.setup, scratch))
        if not setup.ok:
            return [await _report(backend, scratch, f"setup failed with exit {setup.code}.", setup.stdout)]
        demo = await _run(backend, as_adventurer(u.demo, scratch), timeout=20)
        if not demo.ok:
            return [await _report(backend, scratch, f"the demo '{u.demo}' failed with exit {demo.code}: "
                                                    f"{_tail(demo.stdout, 300)}", setup.stdout)]
        if u.expect:
            return []
        answers = _answers(setup.stdout)
        if (await _run(backend, as_adventurer(u.check, scratch, answers))).ok:
            return [await _report(backend, scratch, "the check already passes before the player does anything.",
                                  setup.stdout, check_script=u.check, answers=answers)]
        solved = await _run(backend, as_adventurer(u.solution, scratch))
        if not (await _run(backend, as_adventurer(u.check, scratch, answers))).ok:
            return [await _report(backend, scratch, "after running the solution, the check still fails.",
                                  setup.stdout, solution=solved, check_script=u.check, answers=answers)]
        return []
    except WorldUnreachable as exc:
        return [f"the world did not answer ({exc})"]
    finally:
        try:
            await _run(backend, as_adventurer(f"rm -rf {scratch}", "/"), timeout=20)
        except WorldUnreachable:
            pass


LESSON_SYSTEM = """You are Init, a patient tutor inside a treasure-hunt game that teaches bash as developers really use it.
Design a short lesson that prepares the player for their next quest. The STRUCTURE is fixed; the content is yours.

The quest (do not solve it; do not use its files): "%(goal)s"
The lesson MUST teach every one of these commands, because the player may be starting from scratch: %(covers)s
What the player already knows (be brief about these, but still include them): %(profile)s

Answer with ONE JSON object:
{
 "title": a short lesson title,
 "units": [1 to 5 units, simplest first, each building on the last; the last stops one step short of the quest:
   {"title": short,
    "teaches": [the commands this unit covers],
    "concept": 1-3 plain sentences: what the command does and why a developer uses it,
    "demo": one command Init runs to show it working on this unit's practice files (the player sees its real output),
    "task": one clear thing for the player to do themselves, saying exactly which file to create or change and what goes in it,
    "setup": bash that creates this unit's small practice files in the current folder (relative paths); may print ANSWER=<value> for the check,
    "check": bash that exits 0 only when the task is done (may use $ANSWER),
    "solution": the commands a player would type to do the task, one per line,
    "hints": [2-3 hints, gentlest first]}
 ]
}
Rules: everything runs as an ordinary user with no network: never sudo, curl, wget, vim, less, man or top.
The check must fail before the task is done and pass after the solution. Keep practice files small and playful
(scrolls, gems, runes, maps). Speak plainly; no figures of speech."""


def learner_profile(state: "AdventureState") -> str:
    known = ", ".join(state.practiced[-30:]) or "nothing yet: a complete beginner"
    return f"commands practised: {known}; quests completed: {len(state.completed)}"


async def write_lesson(settings: config.Settings, quest: Quest, covers: list[str], profile: str,
                       backend: WorldBackend) -> Lesson:
    from fsck.llm import LLMError, chat_with_retries, json_from

    messages = [{"role": "system", "content": LESSON_SYSTEM % {"goal": quest.goal, "covers": ", ".join(covers),
                                                               "profile": profile}},
                {"role": "user", "content": "Design the lesson as one JSON object."}]
    problems: list[str] = []
    for _ in range(3):
        try:
            reply = await chat_with_retries(messages, settings=settings, timeout=45, max_tokens=3000)
        except LLMError as exc:
            raise QuestError(exc.short) from exc
        try:
            lesson = parse_lesson(json_from(reply.text), covers)
            problems = lesson_problems(lesson)
            if not problems:
                for i, u in enumerate(lesson.units, 1):
                    problems += [f"unit {i}: test run: {p}" for p in await prove_unit(backend, u)]
        except (QuestError, LLMError) as exc:
            lesson, problems = None, [str(exc)]
        if lesson is not None and not problems:
            return lesson
        messages = messages + [{"role": "assistant", "content": reply.text},
                               {"role": "user", "content": "Rejected:\n- " + "\n- ".join(problems[:10])
                                + "\nFix every problem and answer with the corrected JSON object only."}]
    raise QuestError("; ".join(problems[:2]) or "no valid lesson")


PLAIN_PRACTICE = """mkdir -p scrolls/old scrolls/new
for i in 1 2 3 4 5; do printf 'line one\\nline two %s\\ngold %s\\n' $i $i > scrolls/old/scroll$i.txt; done
printf 'ruby\\nopal\\nruby\\njade\\nruby\\nopal\\n' > gems.txt
printf 'one,two,three\\nfour,five,six\\n' > table.csv
echo 'treasure' | base64 > secret.b64
tar -czf bundle.tgz scrolls
printf 'echo the golem wakes\\n' > run.sh"""


PLAIN_EXAMPLES = {   # each works on PLAIN_PRACTICE's files
    "cat": "cat gems.txt", "echo": "echo hello > note.txt", "grep": "grep gold scrolls/old/scroll1.txt",
    "find": "find scrolls -name '*.txt'", "wc": "wc -l gems.txt", "sort": "sort gems.txt",
    "uniq": "sort gems.txt | uniq -c", "head": "head -2 gems.txt", "tail": "tail -2 gems.txt",
    "awk": "awk -F, '{print $2}' table.csv", "cut": "cut -d, -f1 table.csv", "sed": "sed -n 2p gems.txt",
    "tr": "tr a-z A-Z < gems.txt", "tar": "tar -tzf bundle.tgz", "base64": "base64 -d secret.b64",
    "diff": "diff scrolls/old/scroll1.txt scrolls/old/scroll2.txt", "cp": "cp gems.txt gems-copy.txt",
    "mv": "mv note.txt letter.txt", "chmod": "chmod +x run.sh", "xargs": "find scrolls -name '*.txt' | xargs wc -l",
    "ls": "ls -la", "mkdir": "mkdir -p chest", "touch": "touch map.txt", "ln": "ln -s gems.txt gems-link",
    "sha256sum": "sha256sum gems.txt", "printf": "printf '%s\\n' one two",
}


def plain_lesson(covers: list[str]) -> Lesson:
    """One unit per command, from the spell book, when the agent's lesson does not pass.
    A unit is done when the player runs a command that uses it without an error."""
    units = []
    for cmd in covers:
        if cmd == "./script":
            units.append(Unit("Running a script", ("./script",),
                              "A script is a file of commands. chmod +x lets it run; ./name runs it.",
                              "cat run.sh", "Make run.sh executable and run it: chmod +x run.sh, then ./run.sh",
                              PLAIN_PRACTICE, "", "chmod +x run.sh\n./run.sh",
                              ("chmod +x makes a file runnable.", "./run.sh runs it."), ("./run.sh",)))
            continue
        page = rules.ADVENTURE_PAGES.get(cmd) or (tuple(rules.manual_page(cmd) or ()) or (f"{cmd}",))
        example = PLAIN_EXAMPLES.get(cmd, f"{cmd} --help")
        units.append(Unit(f"Meet {cmd}", (cmd,), page[0], example,
                          f"Now use {cmd} yourself on the practice files here (gems.txt, table.csv, scrolls/, "
                          f"bundle.tgz, secret.b64): try the example, then change it."
                          + (f" More forms: {page[-1]}" if len(page) > 1 else ""),
                          PLAIN_PRACTICE, "", example,
                          (f"Start from the example: {example}", f"man {cmd} shows more forms."), (cmd,)))
    return Lesson("Tools for this quest", tuple(covers), tuple(units), by="plain")
