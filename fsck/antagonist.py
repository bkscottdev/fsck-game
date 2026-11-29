"""The antagonist: a language model that writes each round's challenge.

The model never judges or times anything. It only fills in a challenge in the
JSON format of fsck.challenge; the same validator as the hand-written ones
checks it, plus a check that the player can win it with the spells they have
learned by that round. A rejected challenge gets one retry with the reasons;
after that (or if the model is slow or down) the round uses a hand-written one.

The prompt is built from the game's own rules, so it cannot drift from them:
the antagonist's allowed commands (fsck.rules), the round's difficulty row and
techniques (fsck.config), the player's spells (fsck.lessons) and an example
challenge for the round (challenges/cache).

Try it on the game Sprite (the model gateway only answers there):
    uv run python -m fsck.antagonist --rounds 1-10 [--model <slug>]
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from fsck import config, rules
from fsck.challenge import (
    GENERATED_DIR, LAIR_ROOMS, LAIR_ROOT, RESERVED_NAMES, WARDEN_SIGNALS, ChallengeError, LaunchedChallenge,
    Spec, cached, parse_spec, retarget, validate,
)
from fsck.lessons import TAUGHT_IN
from fsck.llm import LLMError, chat, chat_with_retries, json_from


TECHNIQUE_TEXT = {
    "hidden_clue": "after_launch writes the threat's PID ($THREAT_n) into a hidden file (name starts with a dot).",
    "decoys": "harmless processes beside the threat, with other names.",
    "lair": f"the threat's room is not the vault: one of {', '.join(LAIR_ROOMS)} or a new room under {LAIR_ROOT}/.",
    "lookalike": "some decoys use exactly the threat's name; only their room tells them apart.",
    "respawn": "guard 'respawn': a guardian (guard_name, guard_room) restarts the threat; the player must kill the guardian first.",
    "false_clue": "one hidden file names a decoy's PID ($DECOY_n) to mislead; another tells the truth.",
    "warden": f"guard 'warden': only one signal ({'/'.join(WARDEN_SIGNALS)}) stops the threat cleanly; a clue must name it.",
}

RUBRIC = """What makes a challenge simple or difficult (match the round's difficulty):
- simple: one clue file in /etc that names the threat directly; the threat stands in /etc; few or no decoys.
- medium: the clue is indirect (a hint about where, not the PID), the threat stands in another room, decoys share rooms with it.
- difficult: lookalike names, a lying clue, a guardian or warden, threats spread across rooms; the player must check where each process stands before acting.
Every challenge must be fair: the clues together must be enough to find each threat, and the solution must work."""

HINT_LEVEL = {
    3: "Init's hint names the kind of trick and where to look.",
    2: "Init's hint names only where to look.",
    1: "Init's hint says only that something is wrong and how urgent it is.",
}


def tidy_title(title: str) -> str:
    """Titles are shown to the player: 'shadow_walker' becomes 'Shadow Walker'."""
    import re
    words = re.sub(r"[_\-]+", " ", title).split()
    text = " ".join(words)[:60]
    return text.title() if text == text.lower() else text


_ECHO = re.compile(r"^echo\s+(.*?)\s*>\s*(\S+)\s*$")
_PLACEHOLDER_ONLY = re.compile(r"^\$(THREAT|GUARD|DECOY)_\d+$")


def tidy_clue(line: str) -> str:
    """Quote a clue's text properly: the model writes things like
    echo The threat's lair is in /srv > /etc/.trail  (an unclosed quote).
    Lines that write a PID ($THREAT_1 etc.) are left alone."""
    m = _ECHO.match(line.strip())
    if not m:
        return line
    text, path = m.group(1).strip(), m.group(2)
    if "$" in text:
        return line
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return f"echo {shlex.quote(text)} > {path}"


def spells_by(round_number: int) -> set[str]:
    return {spell for spell, r in TAUGHT_IN.items() if r <= round_number}


def solution_problems(spec: Spec, round_number: int) -> list[str]:
    """Solution lines the player could not type with the spells they know by this round."""
    known = spells_by(round_number)
    problems = []
    for line in spec.solution:
        filled = line.replace("$THREAT_", "41").replace("$GUARD_", "42").replace("$DECOY_", "43")
        check = rules.check_player(filled, known=known, taught_in=TAUGHT_IN)
        if not check.ok and "not learned" in check.message:
            problems.append(f"solution: '{line}' uses a spell the player has not learned by round {round_number}")
    return problems


def full_problems(spec: Spec, diff: config.Difficulty, present: set[str]) -> list[str]:
    return validate(spec, diff, present) + solution_problems(spec, diff.round)


# ---------------------------------------------------------------- the prompt


def build_prompt(diff: config.Difficulty, present: set[str], used_titles: list[str],
                 example: Spec | None) -> list[dict]:
    spells = sorted(spells_by(diff.round))
    agent = "\n".join(f"  {r.name}: {r.summary}, e.g. {' | '.join(r.usage)}" for r in rules.AGENT_RULES.values())
    techniques = "\n".join(f"  - {t}: {TECHNIQUE_TEXT[t]}" for t in diff.techniques)
    example_json = json.dumps(dataclasses.asdict(example), indent=1) if example else "(none)"
    guard_rules = ""
    if "respawn" in diff.techniques:
        guard_rules += " With respawn: kill $GUARD_n (in its room) before $THREAT_n."
    if "warden" in diff.techniques:
        guard_rules += " With warden: kill -<SIGNAL> $THREAT_n, never kill the warden."
    system = f"""You are the antagonist in fsck, a game where a player defends a real Linux machine by typing bash commands.
Each round you design one challenge: processes that will damage the player's vault files (/etc) unless the player finds and stops them in time, using clues you leave.
You answer with one JSON object and nothing else.

THE JSON FORMAT (all keys required):
{{
 "title": the round's name: 2 to 5 plain words in Title Case, e.g. "The Quiet Shredder" (no underscores or dashes),
 "taunt": one short, menacing sentence to the player (no PIDs, no answers),
 "hint": one sentence from Init, the machine's guardian spirit. {HINT_LEVEL[diff.hint_level]} Never a PID, a full command, or a hidden file's exact name,
 "launch_after_s": 2 to 5,
 "setup": [],
 "threats": [{{"name": ..., "target": ..., "room": ..., "payload": ..., "guard": "none"|"respawn"|"warden", "guard_name": ..., "guard_room": ..., "signal": ...}}],
 "decoys": [{{"name": ..., "room": ...}}],
 "after_launch": [clue lines],
 "solution": [the commands the player types to win, in order]
}}

RULES (a challenge that breaks any is rejected):
- Exactly {diff.threats} threat(s); at most {diff.decoys} decoys.
- Techniques allowed this round, and only these:
{techniques}
- names: 2-15 characters, lowercase letters, digits or '-', invent creature-like names; never real commands ({', '.join(sorted(RESERVED_NAMES))}).
- target: a vault file still present: {', '.join(sorted(present))}. Each threat a different file when possible.
- room: /etc{', or ' + ', '.join(LAIR_ROOMS) + ' or a new room ' + LAIR_ROOT + '/<word>. Decoys and guards may also stand in those rooms' if 'lair' in diff.techniques else ' only: threats, decoys, guards AND clue files all stay in /etc this round (the player has not learned other rooms yet)'}.
- payload: exactly one of: "shred -u /etc/<target>", "truncate -s 0 /etc/<target>", "echo <word> > /etc/<target>".
- guard: "none" unless a guard technique is allowed. respawn/warden need guard_name and guard_room; warden also needs signal, one of {', '.join(WARDEN_SIGNALS)}, and a clue that names that signal.
- Clues must be enough to win, starting from /etc: for every threat, either a clue IN /etc contains its PID ($THREAT_n){" (or, this round, the exact path of its room)" if 'lookalike' in diff.techniques else ""}, or a clue in /etc gives the EXACT folder of another clue that does (e.g. "a note waits in /var/tmp/fsck"). Vague clues like "look" or "look in tmp" are rejected.
- after_launch: clue lines of the form  echo <text or $THREAT_n or $GUARD_n{' or $DECOY_n' if 'false_clue' in diff.techniques else ''}> > <file>  where <file> is /etc/.<word>{' or ' + LAIR_ROOT + '/.<word>' if 'lair' in diff.techniques else ''} (hidden). At least one clue. Never write to a vault file. The commands you may use in setup/after_launch:
{agent}
- solution: what the player types, one command per line, using $THREAT_n / $GUARD_n for PIDs. The player knows only these spells: {', '.join(spells)} (plus cd and help). kill works only when the player first cd's into the process's room.{guard_rules}
- Make it new: do not reuse these titles: {', '.join(used_titles) or 'none yet'}.

{RUBRIC}

This is round {diff.round} of {config.ROUNDS}; the player has {diff.time_limit_s} seconds.
An example of a valid challenge for this round (write a NEW one: different names, rooms, clues and title):
{example_json}"""
    return [{"role": "system", "content": system},
            {"role": "user", "content": f"Write round {diff.round}'s challenge as one JSON object."}]


# ---------------------------------------------------------------- writing one


@dataclass
class Attempt:
    round: int
    ok: bool
    seconds: float
    problems: list[str] = field(default_factory=list)
    spec: Spec | None = None
    model: str = ""


async def write_challenge(diff: config.Difficulty, present: set[str], used_titles: list[str],
                          settings: config.Settings, model: str | None = None,
                          timeout: float = 30.0, retries: int = 2) -> Attempt:
    """Ask the model for a challenge and check it. Retries with the reasons
    (cheap, and it runs in the background minutes before the round)."""
    example = next(iter(cached(diff.round)), None)
    messages = build_prompt(diff, present, used_titles, example)
    start = time.monotonic()
    problems: list[str] = []
    used_model = ""
    for _ in range(retries + 1):
        try:
            reply = await chat_with_retries(messages, settings=settings, model=model, timeout=timeout)
            used_model = reply.model
            spec = retarget(parse_spec(json_from(reply.text)), present)
            spec = dataclasses.replace(spec, title=tidy_title(spec.title),
                                       after_launch=tuple(tidy_clue(l) for l in spec.after_launch))
            problems = full_problems(spec, diff, present)
        except LLMError as exc:
            problems = [exc.short]
            spec = None
            reply = None
        except ChallengeError as exc:
            problems = [f"its challenge was unreadable ({exc})"]
            spec = None
            reply = None
        if not problems and spec is not None:
            return Attempt(diff.round, True, time.monotonic() - start, [], spec, used_model)
        if reply is None:
            break
        messages = messages + [
            {"role": "assistant", "content": reply.text},
            {"role": "user", "content": "That challenge was rejected:\n- " + "\n- ".join(problems[:12])
                                        + "\nFix every problem and answer with the corrected JSON object only."},
        ]
    return Attempt(diff.round, False, time.monotonic() - start, problems, None, used_model)


def remember(spec: Spec, round_number: int) -> None:
    """Keep a challenge that passed, so later runs can use it as a fallback."""
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    slug = "".join(c if c.isalnum() else "-" for c in spec.title.lower())[:40]
    path = GENERATED_DIR / f"round{round_number:02d}-{slug}-{random.getrandbits(24):06x}.json"
    path.write_text(json.dumps(dataclasses.asdict(spec), indent=2))


# ---------------------------------------------------------------- the engine's factory


def make_antagonist(backend_of, settings: config.Settings, on_note=lambda text: None):
    """Engine challenge factory. Writes round n+1's challenge in the background
    while round n is played; falls back to a hand-written challenge."""
    pending: dict[int, asyncio.Task] = {}
    used_titles: list[str] = []

    def start(n: int, present: set[str]) -> None:
        if 1 <= n <= config.ROUNDS and n not in pending:
            pending[n] = asyncio.create_task(
                write_challenge(config.difficulty(n), present, list(used_titles), settings))

    async def make(n: int, diff: config.Difficulty, state, report):
        present = {f.name for f in report.vault.files if f.exists} if report.vault else set(config.VAULT_FILES)
        start(n, present)
        spec = None
        try:
            attempt = await asyncio.wait_for(asyncio.shield(pending.pop(n)), timeout=90)
            if attempt.ok:
                spec = retarget(attempt.spec, present)   # files may have gone since it was written
                if full_problems(spec, diff, present):
                    spec = None
                else:
                    remember(spec, n)
            if spec is None:
                first = attempt.problems[0] if attempt.problems else ""
                on_note(first if first.startswith("the antagonist") else "the antagonist's challenge did not pass the checks")
        except asyncio.TimeoutError:
            on_note("the antagonist's model was too slow")
        except Exception as exc:  # noqa: BLE001 - never let the model stop a round
            on_note(f"the antagonist failed ({type(exc).__name__})")
        if spec is None:
            options = [r for r in (retarget(s, present) for s in cached(n, generated=True))
                       if not full_problems(r, diff, present)]
            if not options:
                raise ChallengeError(f"no valid challenge for round {n}")
            spec = random.choice(options)
        used_titles.append(spec.title)
        start(n + 1, present)   # write the next one while this round is played
        return LaunchedChallenge(spec, backend_of(), float(diff.time_limit_s))

    def prefetch(n: int) -> None:
        start(n, set(config.VAULT_FILES))

    make.prefetch = prefetch
    return make


# ---------------------------------------------------------------- try it


async def _trial(rounds: list[int], model: str | None, repeat: int) -> None:
    settings = config.load_settings()
    used: list[str] = []
    attempts = []
    for n in rounds:
        for _ in range(repeat):
            a = await write_challenge(config.difficulty(n), set(config.VAULT_FILES), used, settings, model=model)
            attempts.append(a)
            if a.ok:
                used.append(a.spec.title)
            status = f"OK   '{a.spec.title}'" if a.ok else "FAIL " + " | ".join(a.problems[:3])[:200]
            print(f"round {n:2d}  {a.seconds:5.1f}s  {status}", flush=True)
    ok = sum(a.ok for a in attempts)
    times = sorted(a.seconds for a in attempts)
    print(f"\n{model or settings.model}: {ok}/{len(attempts)} valid; median {times[len(times)//2]:.1f}s, max {times[-1]:.1f}s")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Generate challenges and report how many pass the checks.")
    parser.add_argument("--rounds", default="1-10")
    parser.add_argument("--model", default=None)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    a, _, b = args.rounds.partition("-")
    rounds = list(range(int(a), int(b or a) + 1))
    asyncio.run(_trial(rounds, args.model, args.repeat))


if __name__ == "__main__":
    main()



# ---------------------------------------------------------------- last words after a round

PARTING_FALLBACK = {
    True: "Enjoy it. The next one will not be so kind.",
    False: "{files} is mine now. More will follow.",
}


async def parting_words(settings: config.Settings | None, *, held: bool, files: str = "", title: str = "") -> str:
    """The agent's last line after a round, in character. Filtered like Init's."""
    from fsck.narrator import hint_leak

    fallback = PARTING_FALLBACK[held].format(files=files or "That file")
    if settings is None:
        return fallback
    if held:
        outcome = ("You LOST this round: the player stopped you and every vault file survived. "
                   "Speak as a bitter loser who promises worse next time. "
                   "Example: You were lucky this time. I will not make it so easy again.")
    else:
        outcome = (f"You WON this round: you destroyed {files}; the player failed to stop you. "
                   f"Gloat about destroying {files}. "
                   f"Example: {files.split(',')[0].strip()} is gone, and you were too slow to save it.")
    messages = [
        {"role": "system", "content": (
            "You are the antagonist in fsck: an AI agent attacking a Linux machine that the player defends. "
            "You are cold, clever and a little theatrical. A round has just ended. Write ONE sentence of 6 to 16 "
            "words reacting to how it ended, speaking to the player. Never write a number, a command, a signal "
            "or a file name other than the vault files named. No figures of speech that need decoding. "
            'Answer as JSON: {"line": "..."}')},
        {"role": "user", "content": f"Your challenge was called '{title}'. {outcome} Write your own line."},
    ]
    try:
        reply = await chat(messages, settings=settings, timeout=8.0, temperature=0.9, max_tokens=80)
        line = " ".join(str(json_from(reply.text).get("line", "")).split())
    except Exception:   # noqa: BLE001 - last words must never stop the game
        return fallback
    if not line or len(line) > 160 or hint_leak(line, None, set(), set()):
        return fallback
    return line
