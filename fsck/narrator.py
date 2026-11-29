"""Init, the spirit of PID 1: the voice that helps the player.

Init knows only what a watching machine could see, never the antagonist's
plan. Its knowledge (Observations) comes from comparing the reporter's view
before and after a round's attack starts: new processes and the rooms they
stand in, vault files opened to another user, hidden files that appeared,
processes watching over other processes.

Every hint, including the antagonist's opening one, goes through hint_leak():
a hint naming a process ID, a hidden file's exact name or a warden's signal
gives the answer away and is replaced by a plain hint written from the
observations at the round's hint level:
    3  names the kind of trick and where to look
    2  names only where to look
    1  says only that something is wrong and how urgent it is
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from fsck import config
from fsck.protocol import Report


@dataclass(frozen=True)
class Observations:
    new_procs: int = 0
    rooms: tuple[str, ...] = ()               # rooms the new processes stand in, most crowded first
    opened_files: tuple[str, ...] = ()        # vault files now writable by someone other than root
    hidden_new: int = 0                       # hidden files that appeared in the vault
    watched: int = 0                          # new processes whose parent is also new (guards)

    def facts(self) -> list[str]:
        """Plain sentences for the model; nothing here gives the answer away."""
        # Where the threats stand is NOT told to Init: saying it gave the
        # answer away (playtest 28 Nov). Init points at where to start.
        out = []
        if self.new_procs:
            out.append(f"{self.new_procs} new process(es) started somewhere in the machine.")
        # opened_files is kept for the record but not told to Init: it is
        # always true of a threat's target, and the model turned it into
        # "a changed file" (playtest, 28 Nov).
        if self.hidden_new:
            out.append(f"{self.hidden_new} hidden note(s) appeared in the vault, {config.VAULT_DIR}; "
                       f"hidden files show with ls -a.")
        if self.watched:
            out.append(f"{self.watched} of the new processes are being watched over by another new process.")
        return out


def observe(before: Report, after: Report) -> Observations:
    """What changed between the round's start and just after the attack began."""
    old_pids = {p.pid for p in before.procs or ()}
    new = [p for p in after.procs or () if p.is_attack and p.pid not in old_pids and p.cwd]
    new_pids = {p.pid for p in new}
    counts: dict[str, int] = {}
    for p in new:
        counts[p.cwd] = counts.get(p.cwd, 0) + 1
    rooms = tuple(sorted(counts, key=lambda r: (-counts[r], r)))

    opened = []
    if after.vault is not None:
        for f in after.vault.files:
            if f.exists and f.perms and (f.perms[4] == "w" and f.group != "root" or f.perms[7] == "w"):
                opened.append(f.name)

    hidden_before = {e.name for e in before.entries or () if e.hidden}
    hidden_after = {e.name for e in after.entries or () if e.hidden}
    watched = sum(1 for p in new if p.ppid in new_pids)
    return Observations(len(new), rooms, tuple(opened), len(hidden_after - hidden_before), watched)


def template_hint(obs: Observations, level: int, seconds_left: float | None = None) -> str:
    """A plain hint from the observations alone, used whenever a written one fails.
    Never says where a threat stands: it points at where to start and the trick."""
    if level >= 3:
        parts = ["Something new is running."]
        if obs.hidden_new:
            parts.append("A hidden note appeared in the vault; ls -a in /etc shows hidden files.")
        else:
            parts.append("Start in the vault, /etc.")
        if obs.watched:
            parts.append("One of them is being watched over; ps -ef shows who started whom.")
        return " ".join(parts)
    if level == 2:
        if obs.watched:
            return "One of them has a protector. Not everything should be stopped first."
        if obs.hidden_new:
            return "Someone left a note in the vault."
        return "Not everything that runs is what it seems."
    urgency = f" {seconds_left:.0f} seconds left." if seconds_left is not None else ""
    return f"Something is wrong in the machine.{urgency}"


_NUMBER = re.compile(r"\b\d{2,}\b")
_SIGNALS = ("USR1", "USR2", "HUP", "INT", "QUIT", "TERM", "KILL")


def hint_leak(text: str, report: Report | None, hidden_names: set[str], signals: set[str]) -> str | None:
    """Why a hint gives the answer away, or None if it is fair to show."""
    pids = {str(p.pid) for p in (report.procs or ())} if report else set()
    for number in _NUMBER.findall(text):
        if number in pids:
            return f"names process {number}"
    for name in hidden_names:
        if name and name in text:
            return f"names the hidden file {name}"
    for sig in signals:
        if re.search(rf"\b(SIG)?{re.escape(sig)}\b", text):
            return f"names the signal {sig}"
    if re.search(r"\bkill\s+-?\w*\s*\d+", text):
        return "gives a kill command"
    return None


def fair_hint(text: str, report: Report | None, hidden_names: set[str], signals: set[str],
              obs: Observations, level: int, seconds_left: float | None = None) -> str:
    """The hint if it is fair, otherwise a plain one from the observations."""
    text = " ".join((text or "").split())
    if not text or hint_leak(text, report, hidden_names, signals):
        return template_hint(obs, level, seconds_left)
    return text


# ---------------------------------------------------------------- Init speaks

# What prompts Init to speak during a round, what it should say, and what it
# says if the model cannot be used. {placeholders} come from the event's context.
EVENTS: dict[str, tuple[str, str]] = {
    "opening": ("The attack has just begun. Give the player a first hint.", ""),
    "midway": ("Half the time is gone and the player has not stopped any threat yet. Give a hint.", ""),
    "decoy": ("The player just stopped a process that was harmless, a decoy. React briefly; no hint.",
              "That one was harmless. The real threat is still out there."),
    "stopped": ("The player just stopped a real threat; {remaining_text}",
                "One threat is gone. {remaining_text}"),
    "struck": ("A threat just reached its target, {file}, and damaged it. React briefly.",
               "{file} has been damaged."),
    "held": ("The round ended and the vault held. React briefly, warmly.", "The vault held. Well done."),
    "lost": ("The round ended and these vault files were lost: {files}. React briefly; no blame.",
             "We lost {files}. The machine is weaker now."),
    "fell": ("Too many vault files were lost; the machine is crashing and you, Init, are dying with it. "
             "One short sentence.", "I am failing. Everything I start falls apart."),
    "back": ("The machine was restored from a checkpoint and you are alive again. The player has {lives} "
             "lives left. One short sentence.", "I'm back. The vault is whole again."),
}

HINT_RULE = {
    3: "Say where the player should START looking (the vault, /etc, or a note) and the kind of trick you can see. "
       "Never say where a process stands.",
    2: "Name only the kind of trick you can see. Never name a room or where a process stands.",
    1: "Do not name any room, file or trick: say only that something is wrong and that time is short.",
}

PERSONA = ("You are Init, the spirit of PID 1, the first process of a Linux machine that an AI agent is attacking. "
           "You are on the player's side and speak to them directly: calm, brief, a little weary. ")
NEVER = ("Never write a process ID or any number of two or more digits, a hidden file's name, a signal name or a "
         "full command. Speak plainly, no figures of speech. ")


# One example line per event: the model writes its own line with the same meaning.
EXAMPLES = {
    "opening": {3: "Something new is running, and it left a hidden note in the vault; ls -a in /etc will show it.",
                2: "One of them has a protector watching over it.",
                1: "Something has started moving inside me, and it will not wait long."},
    "midway": {3: "Half the time is gone; read the note in the vault again and follow it exactly.",
               2: "Half the time is gone. Remember: not everything that runs is what it seems.",
               1: "Half the time is gone, and it is still out there."},
    "decoy": "That one was only a decoy; the real threat is still running somewhere.",
    "stopped": "Good, that threat is gone, but another one is still out there.",
    "struck": "It reached group and tore it apart; I felt that one.",
    "held": "The vault held this time; I can breathe again.",
    "lost": "We lost group; I am a little weaker now.",
    "fell": "Too much is gone... I cannot hold the machine together any longer.",
    "back": "I am awake again, and the vault is whole; two lives left.",
}


def _example(event: str, level: int) -> str:
    ex = EXAMPLES[event]
    return ex[max(1, min(3, level))] if isinstance(ex, dict) else ex


def event_prompt(event: str, ctx: dict, obs: Observations, level: int, memory: list[str]) -> list[dict]:
    """Hints (opening, midway) are written from what the machine can see.
    Reactions are written from the event alone, so the model reacts to it
    instead of repeating what it sees."""
    task, _ = EVENTS[event]
    task = task.format(**ctx)
    said = "\n".join(f"- {m}" for m in memory[-4:]) or "- nothing yet"
    if event in ("opening", "midway"):
        facts = "\n".join(f"- {f}" for f in obs.facts()) or "- nothing clear yet"
        system = (PERSONA + "You only know what the machine can see, listed by the user; never invent anything "
                  "beyond it (no tricks, files or rooms that are not listed). "
                  f"Write ONE sentence of 10 to 22 words that gives a hint. {HINT_RULE[max(1, min(3, level))]} "
                  + NEVER + 'Answer as JSON: {"line": "..."}')
        user = (f"{task}\nWhat the machine can see:\n{facts}\nWhat you said earlier (do not repeat it):\n{said}\n"
                f"An example of the kind of line wanted (write your own, using only the facts above): {_example(event, level)}")
    else:
        system = (PERSONA + "Something just happened. React to THAT event only, in ONE complete sentence of 8 "
                  "to 16 words, in your own voice. Give no hint and describe nothing else. " + NEVER
                  + 'Answer as JSON: {"line": "..."}')
        user = (f"What just happened: {task}\nWhat you said earlier (do not repeat it):\n{said}\n"
                f"An example with the same meaning (write your own words): {_example(event, level)}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def names_a_threat_room(text: str, obs: Observations) -> bool:
    """A hint may not say where a threat stands (the vault, /etc, is fine: it is where the player starts)."""
    lowered = text.lower()
    for room in obs.rooms:
        if room == config.VAULT_DIR:
            continue
        last = room.rstrip("/").rsplit("/", 1)[-1].lower()
        if room.lower() in lowered or re.search(rf"(?<![\w/]){re.escape(last)}(?![\w])", lowered):
            return True
    return False


def names_a_place(text: str, obs: Observations) -> bool:
    """A level 1 hint may not say where: no room the threats stand in, no vault file."""
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9_.-]+", lowered))
    for room in obs.rooms:
        if room.lower() in lowered or room.rsplit("/", 1)[-1].lower() in words:
            return True
    return any(f in words for f in config.VAULT_FILES)


def fallback_line(event: str, ctx: dict, obs: Observations, level: int, seconds_left: float | None) -> str:
    if event in ("opening", "midway"):
        return template_hint(obs, level, seconds_left)
    return EVENTS[event][1].format(**ctx)


@dataclass
class Narrator:
    """Init's voice. The model writes each line from what the machine can see;
    every line is filtered, and a ready-made sentence replaces any failure."""
    settings: config.Settings | None = None
    timeout_s: float = 8.0
    memory: list[str] = field(default_factory=list)

    async def say(self, event: str, *, obs: Observations | None = None, level: int = 3,
                  seconds_left: float | None = None, report: Report | None = None,
                  hidden_names: set[str] = frozenset(), signals: set[str] = frozenset(), **ctx) -> str:
        obs = obs or Observations()
        ctx = dict(ctx)
        if "remaining" in ctx:
            ctx["remaining_text"] = (f"{ctx['remaining']} still to stop." if ctx["remaining"] else "That was the last.")
        text = ""
        if self.settings is not None:
            try:
                from fsck.llm import chat, json_from
                reply = await chat(event_prompt(event, ctx, obs, level, self.memory), settings=self.settings,
                                   timeout=self.timeout_s, temperature=0.7, max_tokens=120)
                text = " ".join(str(json_from(reply.text).get("line", "")).split())
            except Exception:   # noqa: BLE001 - Init must never stop a round
                text = ""
        hinting = event in ("opening", "midway")
        too_much = hinting and (names_a_threat_room(text, obs) or (level <= 1 and names_a_place(text, obs)))
        if not text or len(text) > 220 or too_much or hint_leak(text, report, set(hidden_names), set(signals)):
            text = fallback_line(event, ctx, obs, level, seconds_left)
        self.memory.append(text)
        del self.memory[:-8]
        return text
