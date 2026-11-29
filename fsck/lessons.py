"""Untimed lessons: before round 1, and before each round that brings a new
mechanic, Init teaches one idea step by step. No clock runs.

Each step says one thing and waits for the player to do it:
    Expect.command   the player ran a command (name, optional text it must contain, optional room)
    Expect.room      the player stands in a room
    Expect.cleared   the lesson's practice threats are all stopped, the right way
    Expect.sealed    a vault file is owned by root:root with mode 644

Practice threats are real processes started by the same machinery as a round
(fsck.challenge), with a harmless payload: if one goes off (a wrong signal),
it only leaves a marker file, and Init explains and starts it again.
"""

from __future__ import annotations

from dataclasses import dataclass

from fsck.challenge import Decoy, Spec, Threat

PRACTICE_ROOM = "/var/tmp/fsck/practice"
FIRED_MARKER = f"{PRACTICE_ROOM}/fired"
HARMLESS = f"echo fired > {FIRED_MARKER}"
PRACTICE_SETUP = (f"mkdir -p {PRACTICE_ROOM}", f"chmod 777 {PRACTICE_ROOM}", f"rm -f {FIRED_MARKER}")
PRACTICE_TIME_S = 3600.0


@dataclass(frozen=True)
class Expect:
    kind: str                       # command | room | cleared | sealed
    name: str = ""                  # command name, or vault file for sealed
    contains: str = ""              # text the typed command must contain
    room: str = ""                  # room the player must be in


@dataclass(frozen=True)
class Step:
    say: str                        # what Init says (one instruction)
    expect: Expect
    done: str = ""                  # what Init says when it is done
    practice: Spec | None = None    # start these practice threats when the step begins
    teaches: tuple[str, ...] = ()   # spells the player learns as this step begins
    retry: str = "It went off: that was not the way to stop it. Here is a fresh one; try again."


@dataclass(frozen=True)
class Lesson:
    before_round: int
    title: str
    steps: tuple[Step, ...]


def practice(*threats: Threat, decoys: tuple[Decoy, ...] = (), clues: tuple[str, ...] = ()) -> Spec:
    return Spec(title="practice", taunt="", hint="", launch_after_s=0, setup=PRACTICE_SETUP,
                threats=threats, decoys=decoys, after_launch=clues, solution=())


def dummy(name: str, room: str, **guard) -> Threat:
    return Threat(name=name, target="fstab", room=room, payload=HARMLESS, **guard)


LESSONS: tuple[Lesson, ...] = (
    Lesson(1, "Finding your way", steps=(
        Step("You are the ☻. Walk with W A S D. Doors are the yellow ▓ blocks in the walls. Walk through the door to etc: that room is /etc, the vault.",
             Expect("room", room="/etc"), "This is the vault. The gold files are what the agent wants to destroy."),
        Step("Every room is a directory. Press / to type a command, then type: ls",
             Expect("command", "ls", room="/etc"), "ls lists the room. Press Esc to stop typing; / types again.",
             teaches=("ls", "pwd")),
        Step("Your spell book explains every command, short and to the point. Type: man ls",
             Expect("command", "man", contains="ls"), "man works for every command. So does <command> --help.",
             teaches=("man",)),
        Step("Something has moved into the vault. Some files hide: their names start with a dot. Type: ls -a",
             Expect("command", "ls", contains="-a", room="/etc"),
             "See .practice-note? Hidden files are where clues live.", teaches=("ls -a",),
             practice=practice(dummy("dummy", "/etc"), clues=("echo $THREAT_1 > /etc/.practice-note",))),
        Step("Read the note with cat. Type: cat .practice-note",
             Expect("command", "cat", contains=".practice-note"), "That number is a process ID, a PID.",
             teaches=("cat",)),
        Step("Every running program is a process. List them: ps aux   (look for 'dummy' and its PID)",
             Expect("command", "ps"), "The PID column matches the note.", teaches=("ps",)),
        Step("Stop it: kill <PID>. You must stand in the same room as the process; it is here in /etc.",
             Expect("cleared"), "Stopped. That is how a round is won.", teaches=("kill",)),
        Step("A second defence: seal a file so the agent cannot write it. Type: chown root:root fstab",
             Expect("command", "chown", contains="fstab", room="/etc"), "Now only root owns it.",
             teaches=("chown", "ls -l")),
        Step("Then take away everyone else's write permission: chmod 644 fstab",
             Expect("sealed", "fstab"), "Sealed. A threat aimed at fstab can no longer touch it.",
             teaches=("chmod",)),
    )),
    Lesson(2, "Decoys", steps=(
        Step("Three processes have arrived; only one is dangerous. List them, keeping only lines with 'gnat': ps aux | grep gnat",
             Expect("command", "ps", contains="grep"), "Decoys look busy but do nothing. A clue tells them apart.",
             teaches=("grep", "| grep"),
             practice=practice(dummy("gnat", "/etc"), decoys=(Decoy("midge", "/etc"), Decoy("gnat-2", "/etc")),
                               clues=("echo $THREAT_1 > /etc/.gnat",))),
        Step("Find the clue in /etc (ls -a, then cat it) and kill the PID it names.",
             Expect("cleared"), "Right one. Killing a decoy costs nothing but time."),
    )),
    Lesson(3, "Threats in other rooms", steps=(
        Step("Until now everything stayed in /etc. From now on, threats can stand in other rooms. First: links. "
             "Some names point to another place. Type: ls -l /   and find bin. It shows bin -> usr/bin.",
             Expect("command", "ls", contains="-l"),
             "The arrow -> shows where a link points. readlink prints only that place.",
             teaches=("readlink", "stat")),
        Step("Every process has a link called cwd that points to the room it stands in. This one hides outside "
             "the vault. Read /etc/.lurker for its PID, then: ls -l /proc/<PID>/cwd",
             Expect("command", "", contains="/cwd"), "cwd -> shows the room. That is where you must go.",
             practice=practice(dummy("lurker", PRACTICE_ROOM), clues=("echo $THREAT_1 > /etc/.lurker",))),
        Step(f"Go there: cd {PRACTICE_ROOM}   (kill only works from the same room)",
             Expect("room", room=PRACTICE_ROOM)),
        Step("Now kill it. Forgot its PID? Walk into its red letter (a process) to see its name, then: ps aux | grep <name>",
             Expect("cleared"), "Done. Read the clue, find the room, walk there, act."),
    )),
    Lesson(4, "Lookalikes", steps=(
        Step("Two processes share one name; only the one in /srv is real. Go to /srv: cd /srv",
             Expect("room", room="/srv"),
             practice=practice(dummy("twin", "/srv"), decoys=(Decoy("twin", "/etc"),))),
        Step("Ask who is in this room: fuser -v .   (lsof +D . works too)",
             Expect("command", "fuser"), "Only processes standing here are listed, with their PIDs.",
             teaches=("fuser", "lsof")),
        Step("Kill the one fuser showed.", Expect("cleared"), "Good. Names lie; rooms do not."),
    )),
    Lesson(5, "Guardians", steps=(
        Step("This threat has a guardian that restarts it. Show parents: ps -ef   (PPID is the parent's PID)",
             Expect("command", "ps", contains="-ef"), "Find 'pup', then the process whose PID is pup's PPID: that is 'nanny'.",
             teaches=("ps -ef",),
             practice=practice(dummy("pup", "/etc", guard="respawn", guard_name="nanny", guard_room=PRACTICE_ROOM))),
        Step(f"Kill the guardian first. It stands in {PRACTICE_ROOM}.", Expect("command", "kill", room=PRACTICE_ROOM)),
        Step("Now go back to /etc and kill pup.", Expect("cleared"),
             "Kill the child first and the guardian just makes another."),
    )),
    Lesson(6, "Lying notes", steps=(
        Step("Two notes, one lie. cat /etc/.liar-a and /etc/.liar-b, then check each PID with ls -l /proc/<PID>/cwd. The real one stands in /etc.",
             Expect("cleared"), "Always check before you act.", teaches=("head", "tail", "id"),
             practice=practice(dummy("liar", "/etc"), decoys=(Decoy("liar", "/tmp"),),
                               clues=("echo $DECOY_1 > /etc/.liar-a", "echo $THREAT_1 > /etc/.liar-b"))),
    )),
    Lesson(7, "Signals", steps=(
        Step("This threat has a warden. It stops only on the signal its note names. Read /etc/.ward, then: man kill",
             Expect("command", "man", contains="kill"),
             practice=practice(dummy("ember", "/etc", guard="warden", guard_name="ward", guard_room="/etc", signal="USR1"),
                               clues=("echo 'ember stands down on USR1' > /etc/.ward",))),
        Step("Send that signal to ember: kill -USR1 <PID>. Any other signal, or touching the warden, sets it off.",
             Expect("cleared"), "Signals are messages; the right one asks politely.", teaches=("kill -SIGNAL",)),
    )),
)


def lesson_for(round_number: int) -> Lesson | None:
    return next((l for l in LESSONS if l.before_round == round_number), None)


def command_matches(expect: Expect, name: str, text: str, room: str) -> bool:
    if expect.kind != "command":
        return False
    if expect.name and name != expect.name:
        return False
    if expect.contains and expect.contains not in text:
        return False
    return not expect.room or room == expect.room


def _taught_in() -> dict[str, int]:
    out: dict[str, int] = {}
    for lesson in LESSONS:
        for step in lesson.steps:
            for spell in step.teaches:
                out.setdefault(spell, lesson.before_round)
    return out


TAUGHT_IN: dict[str, int] = _taught_in()   # spell -> the round whose lesson teaches it
ALL_SPELLS: frozenset[str] = frozenset(TAUGHT_IN)
