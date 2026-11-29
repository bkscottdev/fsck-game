"""Which commands may run on the world, for the player and for the antagonist.

This module is the single source for the allowed commands. The command bar's
refusals, the `help` list, the antagonist's prompt (Layer 8) and the challenge
validator (Layer 7) all read from it, so they cannot disagree.

A command is checked as words, not as text: it is split the way bash would
split it, each word is checked against the rule for that command, and the
command that finally runs is rebuilt from the checked words with quoting, so
nothing unchecked reaches bash. One pipe is allowed, and only into grep.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Callable

# ---------------------------------------------------------------- results


@dataclass(frozen=True)
class Check:
    ok: bool
    command: str = ""        # the exact bash to run (only when ok)
    message: str = ""        # why it was refused, and what to do instead
    name: str = ""           # the command word, e.g. "kill"
    local: bool = False      # handled by the game itself (cd, help), not run on the world


def refuse(message: str, name: str = "") -> Check:
    return Check(False, message=message, name=name)


class Refused(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------- word checks

PID_RE = re.compile(r"[1-9][0-9]*")
SIGNALS = ("TERM", "KILL", "INT", "HUP", "STOP", "CONT", "USR1", "USR2", "QUIT")
SIGNAL_NUMBERS = {"1": "HUP", "2": "INT", "3": "QUIT", "9": "KILL", "15": "TERM", "18": "CONT", "19": "STOP"}
OCTAL_MODE = re.compile(r"[0-7]{3,4}")
SYMBOLIC_MODE = re.compile(r"[ugoa]*[+\-=][rwxXst]*(,[ugoa]*[+\-=][rwxXst]*)*")
OWNER = re.compile(r"[a-z_][a-z0-9_-]*(:[a-z_][a-z0-9_-]*)?|:[a-z_][a-z0-9_-]*")
LOCAL_NAME = re.compile(r"[^/]+")            # a name in the current room, no path
GLOB = re.compile(r"[A-Za-z0-9._\-]*[*?][A-Za-z0-9._\-*?]*")
PS_FORMAT = re.compile(r"[a-z%,=:]+")


def need(cond: bool, message: str) -> None:
    if not cond:
        raise Refused(message)


def split_flags(words: list[str]) -> tuple[list[str], list[str]]:
    """Leading words starting with '-' (or '+') are flags; the rest are arguments."""
    flags = []
    i = 0
    while i < len(words) and words[i].startswith(("-", "+")) and words[i] not in ("-", "--"):
        flags.append(words[i])
        i += 1
    if i < len(words) and words[i] == "--":
        i += 1
    return flags, words[i:]


def short_flags(flags: list[str], allowed: str, cmd: str) -> None:
    for f in flags:
        need(f.startswith("-") and not f.startswith("--"), f"{cmd}: '{f}' is not a flag fsck allows here.")
        for ch in f[1:]:
            need(ch in allowed, f"{cmd}: -{ch} is not one of the allowed flags (-{' -'.join(allowed)}).")


def is_pid(pid: str) -> None:
    need(PID_RE.fullmatch(pid) is not None,
         f"'{pid}' is not a process ID. Process IDs are whole numbers; find them with ps.")


def not_self_pid(pid: str) -> None:
    is_pid(pid)
    need(pid != "1", "Process 1 is init, the root of every process on the machine. Killing it would bring the world down.")


# ---------------------------------------------------------------- rules


@dataclass(frozen=True)
class Rule:
    name: str
    summary: str                     # one line for `help`
    usage: tuple[str, ...]           # forms shown when a command is refused
    check: Callable[[list[str]], None] | None = None   # raises Refused; None = handled locally
    glob_args: bool = False          # may take an unquoted * / ? in the current room
    local: bool = False
    page: tuple[str, ...] = ()       # the spell book page: what it is for in this game.
                                     # A line starting "[spell] " shows only once that spell is learned.


def _ls(words):
    flags, args = split_flags(words)
    short_flags(flags, "alhA1dFiRt", "ls")


def _paths_only(cmd):
    def check(words):
        flags, args = split_flags(words)
        need(not flags, f"{cmd} takes no flags in fsck.")
        need(args, f"{cmd} needs a file name.")
    return check


def _head_tail(cmd):
    def check(words):
        files = []
        i = 0
        while i < len(words):
            w = words[i]
            if w == "-n":
                need(i + 1 < len(words) and words[i + 1].isdigit(), f"{cmd} -n needs a number of lines.")
                i += 2
                continue
            if w.startswith("-"):
                need(re.fullmatch(r"-n?[0-9]+", w) is not None, f"{cmd}: only -n <lines> is allowed.")
            else:
                files.append(w)
            i += 1
        need(files, f"{cmd} needs a file name.")
    return check


def _stat(words):
    flags, args = split_flags(words)
    for f in flags:
        need(f in ("-L",) or f.startswith("-c"), "stat: only -L and -c <format> are allowed.")
    need(args, "stat needs a file name.")


def _ps(words):
    if not words:
        return
    if words in (["aux"], ["-ef"], ["-e"], ["-A"]):
        return
    if words[0] in ("-eo", "-o") or (words[0] == "-e" and len(words) > 1 and words[1] == "-o"):
        fmt = words[-1]
        need(len(words) in (2, 3) and PS_FORMAT.fullmatch(fmt) is not None,
             "ps -eo needs a list of columns, for example: ps -eo pid,comm,args")
        return
    if words[0] == "-p":
        need(len(words) == 2, "ps -p takes one process ID.")
        is_pid(words[1])
        return
    raise Refused("ps: allowed forms are ps, ps aux, ps -ef, ps -eo pid,comm,args, ps -p <pid>.")


def _kill(words):
    need(words, "kill needs a process ID: kill <pid>. Find it with ps or in a clue file.")
    pids = words
    if words[0].startswith("-"):
        sig = words[0][1:]
        if sig == "s":
            need(len(words) >= 3, "kill -s needs a signal and a process ID: kill -s TERM <pid>.")
            sig, pids = words[1], words[2:]
        else:
            pids = words[1:]
        sig = SIGNAL_NUMBERS.get(sig, sig.upper().removeprefix("SIG"))
        need(sig in SIGNALS, f"kill: '{words[0]}' is not a signal fsck allows. Use one of: {', '.join(SIGNALS)}.")
    need(pids, "kill needs a process ID after the signal.")
    for pid in pids:
        need(not pid.startswith("-"),
             f"kill {pid} would signal a whole group of processes. Name one process ID at a time.")
        need(pid != "0", "kill 0 would signal every process in your own group. Name one process ID.")
        not_self_pid(pid)


def _lsof(words):
    if len(words) == 2 and words[0] == "+D":
        return
    if len(words) == 2 and words[0] == "-p":
        is_pid(words[1])
        return
    need(len(words) == 1 and not words[0].startswith(("-", "+")),
         "lsof: allowed forms are lsof +D <dir>, lsof -p <pid>, lsof <file>.")


def _fuser(words):
    flags, args = split_flags(words)
    short_flags(flags, "vm", "fuser")
    need(len(args) == 1, "fuser takes one file or directory: fuser -v .")


def _chmod(words):
    flags, args = split_flags(words)
    need(not flags,
         "chmod -R would change a whole tree at once. Stand in the room and name the files, or use * for all of them.")
    need(len(args) >= 2, "chmod needs a mode and at least one file: chmod 644 passwd")
    mode, files = args[0], args[1:]
    need(OCTAL_MODE.fullmatch(mode) is not None or SYMBOLIC_MODE.fullmatch(mode) is not None,
         f"'{mode}' is not a mode. Use numbers like 644, or letters like g-w.")
    _here_only("chmod", files)


def _chown(words):
    flags, args = split_flags(words)
    need(not flags,
         "chown -R would change a whole tree at once. Stand in the room and name the files, or use * for all of them.")
    need(len(args) >= 2, "chown needs an owner and at least one file: chown root:root passwd")
    need(OWNER.fullmatch(args[0]) is not None, f"'{args[0]}' is not an owner. Write it as user or user:group.")
    _here_only("chown", args[1:])


def _here_only(cmd, files):
    for f in files:
        need(LOCAL_NAME.fullmatch(f) is not None and f not in (".", ".."),
             f"{cmd} only works on files in the room you are standing in. "
             f"Walk there, then name the file without a path (or use * for every file).")


def _grep(words):
    flags, args = split_flags(words)
    short_flags(flags, "ivnwcl", "grep")
    need(args, "grep needs a pattern: grep sleep")


def _no_args(cmd):
    def check(words):
        need(not words, f"{cmd} takes no arguments.")
    return check


def _readlink(words):
    flags, args = split_flags(words)
    short_flags(flags, "f", "readlink")
    need(len(args) == 1, "readlink takes one path, for example: readlink /proc/<pid>/cwd")


PLAYER_RULES: dict[str, Rule] = {r.name: r for r in (
    Rule("ls", "list a room (fast travel to its doors)", ("ls", "ls -a", "ls -l", "ls -la /proc/<pid>/cwd"), _ls, glob_args=True, page=('Lists what is in a room (a directory).', '[ls -a] -a also shows hidden files: names starting with a dot. Clues hide that way.', "[ls -l] -l shows each file's owner and permissions (who may change it).", 'Plain ls in a room lets you walk to any of its doors by pressing a key.')),
    Rule("cd", "walk to a room by name, even one with no door drawn", ("cd <name>", "cd ..", "cd /etc"), local=True, page=('Walks to another room by name, even one with no door drawn.', 'cd .. goes up one room; cd /etc goes straight to the vault.', 'Threats can only be stopped from the room they stand in.')),
    Rule("cat", "show a file", ("cat <file>",), _paths_only("cat"), glob_args=True, page=('Shows what a file says. Use it on clue files: cat .corruptor',)),
    Rule("head", "show the start of a file", ("head <file>", "head -n 5 <file>"), _head_tail("head"), glob_args=True, page=('Shows the first lines of a file. -n 5 shows five.',)),
    Rule("tail", "show the end of a file", ("tail <file>", "tail -n 5 <file>"), _head_tail("tail"), glob_args=True, page=('Shows the last lines of a file. -n 5 shows five.',)),
    Rule("stat", "a file's permissions, owner and size", ("stat <file>",), _stat, glob_args=True, page=("Shows one file's permissions, owner, group and size.",)),
    Rule("readlink", "where a link points", ("readlink /proc/<pid>/cwd",), _readlink, page=('Shows where a link points.', 'readlink /proc/<pid>/cwd names the room a process stands in.')),
    Rule("ps", "list running processes", ("ps aux", "ps -ef", "ps -eo pid,comm,args", "ps -p <pid>"), _ps, page=('Lists running processes. Each has a process ID (PID).', 'ps aux: every process, with its command.', "[ps -ef] ps -ef: also shows PPID, the parent's ID: who started it.", '[| grep] ps aux | grep <name> keeps only lines that mention <name>.')),
    Rule("kill", "stop a process by its ID", ("kill <pid>", "kill -TERM <pid>", "kill -9 <pid>"), _kill, page=('Sends a signal to a process, by its PID. Plain kill asks it to stop (TERM).', 'You must stand in the same room as the process.', '[kill -SIGNAL] kill -<SIGNAL> <pid> sends another signal, e.g. kill -USR1 <pid>.', '[kill -SIGNAL] Some threats obey only one signal; a clue names it. Any other may set them off.')),
    Rule("lsof", "which processes have a file or directory open", ("lsof +D .", "lsof -p <pid>", "lsof <file>"), _lsof, page=('Lists processes that have files or rooms open.', 'lsof +D . : every process using this room.')),
    Rule("fuser", "which processes are using a file or directory", ("fuser -v .", "fuser <file>"), _fuser, page=('Names the processes using a file or room.', 'fuser -v . : who is in this room right now, with their PIDs.')),
    Rule("chmod", "change who may read or write files in this room", ("chmod 644 <file>", "chmod g-w <file>", "chmod 644 *"), _chmod, glob_args=True, page=('Changes who may read or write files in this room.', '644 = only the owner may write. Threats need write access to harm a file.', 'Works only on files in the room you stand in.')),
    Rule("chown", "change who owns files in this room", ("chown root:root <file>", "chown root:root *"), _chown, glob_args=True, page=('Changes who owns files in this room.', 'chown root:root <file> takes a file back from the agent.', '[chmod] Seal a file: chown root:root <file>, then chmod 644 <file>.')),
    Rule("grep", "keep only matching lines (after |)", ("ps aux | grep sleep", "grep root passwd"), _grep, glob_args=True, page=('Keeps only the lines that match. Use it after | : ps aux | grep keeper',)),
    Rule("pwd", "the room you are in", ("pwd",), _no_args("pwd"), page=('Prints the room you are in.',)),
    Rule("id", "which user commands run as", ("id",), _no_args("id"), page=('Shows which user your commands run as (root).',)),
    Rule("help", "this list", ("help", "help <command>"), local=True, page=('help lists every command. man <command> opens its page here.',)),
    Rule("menu", "back to the start menu (Ctrl+B does the same)", ("menu",), local=True,
         page=("Leaves for the start menu. A round in progress starts again when you resume.",)),
    Rule("skip", "skip the current lesson (you keep its spells)", ("skip",), local=True,
         page=("During a lesson, skip ends it at once. You still learn its spells.",)),
    Rule("man", "a command's page in your spell book", ("man <command>", "<command> --help"), local=True,
         page=("Opens a command's page in your spell book: what it is for here, and how to use it.",
               "Also: <command> --help, or help <command>.")),
)}

# Commands people reach for that fsck refuses, with what to do instead.
REFUSED_WITH_REASON: dict[str, str] = {
    "pkill": "pkill kills every process whose name matches, including ones you meant to keep. Find the one you want with ps, then kill <pid>.",
    "killall": "killall kills every process with that name. Find the one you want with ps, then kill <pid>.",
    "rm": "rm deletes files. fsck is about keeping files, so it is not available. To protect a file, use chown and chmod.",
    "chattr": "chattr cannot work on this machine: its container lacks the permission. Seal a file with chown root:root <file> and chmod 644 <file>.",
    "sudo": "Your commands already run as root.",
    "su": "Your commands already run as root.",
    "bash": "fsck runs one command at a time; opening another shell is not part of the game.",
    "sh": "fsck runs one command at a time; opening another shell is not part of the game.",
    "less": "less needs a live terminal. Output is already shown as a page: use the arrow keys to scroll.",
    "more": "Output is already shown as a page: use the arrow keys to scroll.",
    "vi": "There is no editor in fsck. Use cat to read a file.",
    "nano": "There is no editor in fsck. Use cat to read a file.",
}

UNSUPPORTED_OPERATORS = {
    ";": "Run one command at a time; ; is not used in fsck.",
    "&&": "Run one command at a time; && is not used in fsck.",
    "||": "Run one command at a time; || is not used in fsck.",
    "&": "Commands cannot be sent to the background in fsck.",
    ">": "Writing files with > is not part of the defence. Use chmod and chown.",
    ">>": "Writing files with >> is not part of the defence. Use chmod and chown.",
    "<": "Reading input with < is not used in fsck; name the file instead.",
    "(": "Subshells are not used in fsck.",
    ")": "Subshells are not used in fsck.",
}


# ---------------------------------------------------------------- checking


def _words(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _render(rule: Rule, words: list[str]) -> str:
    """Rebuild the command from checked words. Glob words stay unquoted so
    bash expands them in the room; everything else is quoted."""
    out = [rule.name]
    for w in words:
        out.append(w if rule.glob_args and GLOB.fullmatch(w) else shlex.quote(w))
    return " ".join(out)


def _check_one(words: list[str], rules: dict[str, Rule]) -> tuple[Rule, str]:
    name, args = words[0], words[1:]
    rule = rules.get(name)
    if rule is None:
        if name in REFUSED_WITH_REASON:
            raise Refused(REFUSED_WITH_REASON[name])
        raise Refused(f"'{name}' is not a command fsck knows. Type help to see the ones you can use.")
    for w in args:
        if "$" in w or "`" in w:
            raise Refused("Variables and $( ) are not used in fsck. Type the value itself, for example the process ID.")
    if rule.check is not None:
        try:
            rule.check(args)
        except Refused as exc:
            usage = "  Try: " + "   ".join(rule.usage)
            raise Refused(exc.message + usage) from None
    return rule, _render(rule, args)


MACHINERY = "/opt/fsck"
MACHINERY_REFUSAL = (f"{MACHINERY} is fsck's own machinery: it holds the attack's settings, so reading it "
                     "would show you the answer. Find threats the way a defender would: ps, ls -a, clue files.")


def _touches_machinery(words: list[str], cwd: str) -> bool:
    import posixpath
    for w in words:
        if w.startswith("-") or w.startswith("+"):
            continue
        path = posixpath.normpath(w if w.startswith("/") else posixpath.join(cwd, w))
        if path == MACHINERY or path.startswith(MACHINERY + "/"):
            return True
    return False


# ---------------------------------------------------------------- spells
#
# The player learns commands one lesson at a time (fsck.lessons). A "spell" is
# a command, or a form of one that a later lesson teaches. These are always
# known: moving, and asking for help.
ALWAYS_KNOWN = frozenset({"cd", "help", "skip", "menu"})


def spells_needed(words: list[str]) -> list[str]:
    """The spells one checked command uses, e.g. ['ps', 'ps -ef', '| grep']."""
    parts, current = [], []
    for w in words:
        if w == "|":
            parts.append(current)
            current = []
        else:
            current.append(w)
    parts.append(current)
    needed: list[str] = []
    for i, part in enumerate(parts):
        if not part:
            continue
        name, args = part[0], part[1:]
        needed.append("| grep" if i > 0 and name == "grep" else name)
        flags = "".join(a[1:] for a in args if a.startswith("-") and not a[1:].isdigit())
        if name == "ls":
            if "a" in flags or "A" in flags:
                needed.append("ls -a")
            if "l" in flags:
                needed.append("ls -l")
        elif name == "ps" and any(a in ("-ef", "-e", "-eo", "-o", "-p") for a in args):
            needed.append("ps -ef")
        elif name == "kill" and args and args[0].startswith("-"):
            needed.append("kill -SIGNAL")
    return needed


def spell_refusal(words: list[str], known: set[str], taught_in: dict[str, int],
                  lesson_round: int | None = None) -> str | None:
    """Why the player cannot cast this yet, or None if they know every spell in it.
    lesson_round: the lesson running now, if any."""
    for spell in spells_needed(words):
        if spell in ALWAYS_KNOWN or spell in known:
            continue
        when = taught_in.get(spell)
        if when is not None and when == lesson_round:
            later = "Init teaches it later in this lesson."
        elif when is not None:
            later = f"Init teaches it in the lesson before round {when}."
        else:
            later = "It is not part of this game."
        return f"You have not learned '{spell}' yet. {later} Type help to see the spells you know."
    return None


def check_player(text: str, cwd: str = "/", known: set[str] | None = None,
                 taught_in: dict[str, int] | None = None, lesson_round: int | None = None) -> Check:
    """Check one line typed in the command bar, typed while standing in `cwd`.
    known: the spells the player has learned (None = everything, e.g. --explore)."""
    text = text.strip()
    if not text:
        return refuse("Type a command, or press Esc to go back to moving.")
    if "$(" in text or "`" in text:
        return refuse("$( ) and backticks run a second command; fsck runs one at a time. Type the value itself.")
    try:
        words = _words(text)
    except ValueError:
        return refuse("A quote is not closed. Close it, or leave quotes out.")
    if not words:
        return refuse("Type a command, or press Esc to go back to moving.")

    # Split on the one pipe allowed.
    for w in words:
        if w in UNSUPPORTED_OPERATORS:
            return refuse(UNSUPPORTED_OPERATORS[w], words[0])
    if words.count("|") > 1:
        return refuse("Only one | is allowed, and only into grep: ps aux | grep sleep", words[0])
    parts = [words]
    if "|" in words:
        i = words.index("|")
        parts = [words[:i], words[i + 1:]]
        if not parts[0] or not parts[1]:
            return refuse("A | needs a command on both sides: ps aux | grep sleep", words[0])
        if parts[1][0] != "grep":
            return refuse("| is allowed only into grep: ps aux | grep sleep", words[0])

    if any(_touches_machinery(p[1:], cwd) for p in parts) or (cwd == MACHINERY or cwd.startswith(MACHINERY + "/")):
        return refuse(MACHINERY_REFUSAL, parts[0][0])

    if len(words) == 2 and words[1] == "--help" and words[0] in PLAYER_RULES:
        return Check(True, command=f"man {words[0]}", name="man", local=True)
    first = PLAYER_RULES.get(parts[0][0])
    if first is not None and first.local:
        if len(parts) > 1:
            return refuse(f"{first.name} cannot be piped.", first.name)
        return Check(True, command=text, name=first.name, local=True)
    try:
        rendered = [_check_one(p, PLAYER_RULES)[1] for p in parts]
    except Refused as exc:
        return refuse(exc.message, parts[0][0])
    if known is not None:
        reason = spell_refusal(words, known, taught_in or {}, lesson_round)
        if reason:
            return refuse(reason, parts[0][0])
    return Check(True, command=" | ".join(rendered), name=parts[0][0])


_PAGE_TAG = re.compile(r"^\[([^\]]+)\] ")


def _fill_form(form: str) -> str:
    return (form.replace("<pid>", "1234").replace("<file>", "passwd").replace("<name>", "etc")
            .replace("<command>", "ls").replace("<dir>", "."))


def known_forms(rule: Rule, known: set[str] | None) -> list[str]:
    """The rule's usage forms the player can cast now."""
    return [f for f in rule.usage
            if known is None or not spell_refusal(_words(_fill_form(f)), known, {})]


def manual_page(name: str, known: set[str] | None = None) -> list[str] | None:
    """A command's spell book page, or None if fsck has no such command.
    With `known`, only the parts the player has learned are shown: a lesson
    that teaches a new form of a command adds to its page."""
    rule = PLAYER_RULES.get(name)
    if rule is None:
        return None
    lines = [f"{rule.name} - {rule.summary}"]
    for line in rule.page:
        tag = _PAGE_TAG.match(line)
        if tag:
            if known is not None and tag.group(1) not in known:
                continue
            line = line[tag.end():]
        lines.append(line)
    forms = known_forms(rule, known)
    if forms:
        lines.append("Forms you can use:")
        lines += [f"  {form}" for form in forms]
    return lines


def help_lines(known: set[str] | None = None, still_to_learn: int = 0) -> list[str]:
    """The `help` page (your spell book's contents), written from the rules.
    known None lists everything."""
    width = max(len(n) for n in PLAYER_RULES)
    lines = ["Your spells: type them after /  (one at a time)", ""]
    for rule in PLAYER_RULES.values():
        if known is not None and rule.name not in known and rule.name not in ALWAYS_KNOWN | {"man"}:
            continue
        forms = known_forms(rule, known)
        lines.append(f"  {rule.name:<{width}}  {rule.summary}")
        if forms:
            lines.append(f"  {'':<{width}}  e.g. {'   '.join(forms)}")
    if still_to_learn:
        lines += ["", f"{still_to_learn} more spells to learn. Init teaches them before the rounds that need them."]
    lines += ["", "man <command> (or <command> --help) opens a command's page.",
              "Moving: walk into a door = cd, step on a file = preview, # = the chest."]
    return lines


# ---------------------------------------------------------------- antagonist

# What a challenge script may contain (Layer 7 validates whole challenges with
# these, and Layer 8 shows them to the antagonist). Every line is one simple
# command; the engine adds the waiting, the backgrounding and the resource cap.
AGENT_WRITABLE = ("/etc", "/var/tmp/fsck")        # where a payload may write
AGENT_FORBIDDEN = ("/opt/fsck", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys", "/dev", "/boot")


def _agent_path(path: str) -> None:
    need(path.startswith("/"), f"'{path}': challenge paths must be absolute.")
    need(".." not in path.split("/"), f"'{path}': .. is not allowed in challenge paths.")
    for bad in AGENT_FORBIDDEN:
        need(not (path == bad or path.startswith(bad + "/")), f"'{path}': {bad} is off limits to challenges.")
    need(any(path == ok or path.startswith(ok + "/") for ok in AGENT_WRITABLE),
         f"'{path}': challenges may only touch {' and '.join(AGENT_WRITABLE)}.")


def _agent_files(cmd, min_args=1):
    def check(words):
        flags, args = split_flags(words)
        need(len(args) >= min_args, f"{cmd} needs a file.")
        for a in args:
            _agent_path(a)
    return check


def _agent_mode(cmd, pattern, what):
    def check(words):
        flags, args = split_flags(words)
        need(not flags, f"{cmd}: no flags in challenges.")
        need(len(args) >= 2 and pattern.fullmatch(args[0]) is not None, f"{cmd} needs a {what} then files.")
        for a in args[1:]:
            _agent_path(a)
    return check


def _agent_sleep(words):
    need(len(words) == 1 and re.fullmatch(r"[0-9]{1,4}", words[0]) is not None, "sleep takes whole seconds.")


def _agent_shred(words):
    flags, args = split_flags(words)
    short_flags(flags, "uzn", "shred")
    need(args, "shred needs a file.")
    for a in args:
        _agent_path(a)


def _agent_truncate(words):
    need(len(words) >= 3 and words[0] == "-s" and re.fullmatch(r"[0-9]+", words[1]) is not None,
         "truncate -s <size> <file>")
    for a in words[2:]:
        _agent_path(a)


def _agent_echo(words):
    # echo text > file is expressed as words: echo <text...> ">" <file>
    need(len(words) >= 3 and words[-2] == ">", "echo is allowed only as: echo <text> > <file>")
    _agent_path(words[-1])


AGENT_RULES: dict[str, Rule] = {r.name: r for r in (
    Rule("sleep", "wait", ("sleep 999",), _agent_sleep),
    Rule("shred", "destroy a file's contents", ("shred -u /etc/<file>",), _agent_shred),
    Rule("truncate", "cut a file to a size", ("truncate -s 0 /etc/<file>",), _agent_truncate),
    Rule("chmod", "change permissions", ("chmod 664 /etc/<file>",), _agent_mode("chmod", re.compile(r"[0-7]{3,4}|[ugoa]*[+\-=][rwx]+"), "mode")),
    Rule("chown", "change owner", ("chown root:agent /etc/<file>",), _agent_mode("chown", OWNER, "owner")),
    Rule("cp", "copy", ("cp /etc/<file> /var/tmp/fsck/<copy>",), _agent_files("cp", 2)),
    Rule("mv", "move or rename", ("mv /etc/<file> /etc/.<file>",), _agent_files("mv", 2)),
    Rule("touch", "create an empty file", ("touch /etc/.corruptor",), _agent_files("touch")),
    Rule("mkdir", "create a directory", ("mkdir /var/tmp/fsck/lair",), _agent_files("mkdir")),
    Rule("echo", "write a line into a file", ("echo 1234 > /etc/.corruptor",), _agent_echo),
)}


def check_agent_line(line: str) -> Check:
    """Check one line of a challenge script. Only `echo text > file` may use >."""
    if "$(" in line or "`" in line:
        return refuse("command substitution is not allowed in challenge lines.")
    try:
        words = _words(line)
    except ValueError:
        return refuse("unclosed quote")
    if not words:
        return refuse("empty line")
    for w in words:
        if w in UNSUPPORTED_OPERATORS and not (w == ">" and words[0] == "echo"):
            return refuse(f"'{w}' is not allowed in challenge lines; one simple command per line.", words[0])
        if w == "|":
            return refuse("pipes are not allowed in challenge lines.", words[0])
        if "`" in w or "$(" in w:
            return refuse("command substitution is not allowed in challenge lines.", words[0])
        if "$" in w and not re.fullmatch(r"\$THREAT_[0-9]+", w):
            return refuse("the only variables allowed are $THREAT_1, $THREAT_2, ...", words[0])
    rule = AGENT_RULES.get(words[0])
    if rule is None:
        return refuse(f"'{words[0]}' is not an allowed challenge command ({', '.join(AGENT_RULES)}).", words[0])
    try:
        rule.check(words[1:])
    except Refused as exc:
        return refuse(exc.message, words[0])
    rendered = [rule.name] + [w if w == ">" or w.startswith("$THREAT_") else shlex.quote(w) for w in words[1:]]
    return Check(True, command=" ".join(rendered), name=rule.name)


# ---------------------------------------------------------------- what kill may hit

def kill_targets(command: str) -> list[int]:
    """Process IDs named by an already-checked kill command."""
    words = command.split()[1:]
    if words and words[0] == "-s":
        words = words[2:]
    elif words and words[0].startswith("-"):
        words = words[1:]
    return [int(w) for w in words if w.isdigit()]


def kill_refusal(pids: list[int], procs, room: str | None = None) -> str | None:
    """Why kill must not touch these processes, or None if it may.

    Only processes started against the player (threats, guards, decoys) may be
    killed, and only from the room they stand in (spec: a threat cannot be
    killed blind). The machine's own processes keep the world running:
    killing tini's child restarts the whole container and wipes every process,
    which would also be a free reset. fsck's own reading processes are its
    plumbing. procs is the reporter's process list, or None if unreadable.
    """
    from fsck.protocol import LAUNCHER_TREE, WORLD_TREE

    if procs is None:
        return "The process table cannot be read right now, so fsck cannot tell what that process is. Try again in a moment."
    by_pid = {p.pid: p for p in procs}
    for pid in pids:
        p = by_pid.get(pid)
        if p is None:
            continue   # unknown: let kill itself report "no such process"
        if p.is_attack:
            if room is not None and p.cwd is not None and p.cwd != room:
                return (f"Process {pid} is not in this room, so you cannot reach it from here. "
                        f"Find which room it is in (ls -l /proc/{pid}/cwd, or lsof -p {pid}) and walk there.")
            continue
        if p.tree == WORLD_TREE:
            return (f"Process {pid} ({p.comm}) keeps this machine running. Killing it restarts the whole "
                    f"world. Only processes started against you can be killed; find them with ps.")
        return (f"Process {pid} ({p.comm}) is fsck itself, reading the world. "
                f"Only processes started against you can be killed; find them with ps.")
    return None


# ---------------------------------------------------------------- adventure mode
#
# In adventure mode the player's commands run as the ordinary user
# "adventurer", so Unix permissions keep the machine safe: almost any bash is
# allowed. Refused: programs that need a full-screen terminal, becoming
# another user, fsck's machinery, and fork bombs.

ADVENTURE_LOCAL = {"cd", "help", "man", "skip", "quest", "hint", "coins", "lesson", "start", "menu"}
INTERACTIVE = {
    "vi": "There is no full-screen editor here. Write files with echo 'text' > file, or printf.",
    "vim": "There is no full-screen editor here. Write files with echo 'text' > file, or printf.",
    "nano": "There is no full-screen editor here. Write files with echo 'text' > file, or printf.",
    "less": "Output already scrolls in the terminal pane (arrow keys). Use cat, head or tail.",
    "more": "Output already scrolls in the terminal pane (arrow keys). Use cat, head or tail.",
    "top": "top needs a full screen. Use ps aux to list processes.",
    "htop": "htop needs a full screen. Use ps aux to list processes.",
    "watch": "watch needs a full screen. Run the command again instead.",
    "ssh": "There is no network in this world.",
    "sudo": "You play as the ordinary user adventurer; becoming root is not part of adventure mode.",
    "su": "You play as the ordinary user adventurer; becoming root is not part of adventure mode.",
    "bash": "Each command already runs in bash. To run a script file: bash myscript.sh works; an interactive bash does not.",
}


def check_adventure(text: str, cwd: str = "/") -> Check:
    """Check one line typed in adventure mode."""
    text = text.strip()
    if not text:
        return refuse("Type a command, or press Esc to go back to moving.")
    try:
        words = _words(text)
    except ValueError:
        return refuse("A quote is not closed. Close it, or leave quotes out.")
    if not words:
        return refuse("Type a command, or press Esc to go back to moving.")
    if len(words) == 2 and words[1] == "--help" and words[0] in PLAYER_RULES:
        return Check(True, command=f"man {words[0]}", name="man", local=True)
    name = words[0]
    if name in ADVENTURE_LOCAL and "|" not in words and "&&" not in words and ";" not in words:
        return Check(True, command=text, name=name, local=True)
    if MACHINERY in text:
        return refuse(MACHINERY_REFUSAL, name)
    if re.search(r":\(\)\s*\{", text):
        return refuse("That is a fork bomb: it would only slow the world down.", name)
    commands = [words[0]] + [words[i + 1] for i, w in enumerate(words[:-1]) if w in ("|", "&&", "||", ";")]
    for cmd in commands:
        if cmd in INTERACTIVE and not (cmd == "bash" and len(words) > 1 and words[1] not in ("-i", "-l")):
            return refuse(INTERACTIVE[cmd], cmd)
    return Check(True, command=text, name=name)


# Short pages for the commands adventure mode adds (man <command> shows them).
ADVENTURE_PAGES: dict[str, tuple[str, ...]] = {
    "find": ("find - look for files by name, type, size or age, in a folder and everything under it.",
             "find . -name '*.txt'    find . -type d    find . -size +1k    find . -newer notes.txt"),
    "grep": ("grep - show lines that contain a pattern.",
             "grep gold map.txt    grep -r CODE ruins    grep -n    -i (any case)    -c (count)    -v (lines without)"),
    "sort": ("sort - put lines in order.", "sort names.txt    sort -n (by number)    sort -r (reverse)    sort -u (unique)"),
    "uniq": ("uniq - squash repeated neighbouring lines; sort first.", "sort runes.txt | uniq -c   (count each)"),
    "wc": ("wc - count lines, words, characters.", "wc -l log.txt    grep ALERT log | wc -l"),
    "cut": ("cut - pick columns.", "cut -d: -f1 /etc/passwd   (first field, : between fields)    cut -c1-5"),
    "awk": ("awk - work with columns and simple programs.", "awk '{print $2}' file    awk -F: '{print $1}' /etc/passwd"),
    "sed": ("sed - edit text as it streams past.", "sed -n '5p' file (line 5)    sed 's/old/new/g' file"),
    "tr": ("tr - swap or delete characters.", "tr a-z A-Z < file    tr -d ' '"),
    "tar": ("tar - pack and unpack archives.", "tar -xzf hoard.tgz (unpack)    tar -tzf hoard.tgz (list)    tar -czf out.tgz folder"),
    "base64": ("base64 - encode or decode text as base64.", "base64 -d scroll.b64    echo hi | base64"),
    "diff": ("diff - show the lines that differ between two files.", "diff old.txt new.txt   (< from the first, > from the second)"),
    "echo": ("echo - print text; with > write it to a file, >> adds to the end.", "echo 42 > chest/key    echo more >> notes.txt"),
    "printf": ("printf - print formatted text.", "printf '%s\\n' one two > list.txt"),
    "mkdir": ("mkdir - make folders.", "mkdir wall    mkdir -p a/b/c (with parents)"),
    "touch": ("touch - make an empty file (or update its time).", "touch notes.txt"),
    "cp": ("cp - copy files.", "cp map.txt backup.txt    cp -r folder copy"),
    "mv": ("mv - move or rename.", "mv old.txt new.txt"),
    "rm": ("rm - delete files (there is no undo).", "rm scrap.txt    rm -r folder"),
    "ln": ("ln - make links. -s makes a shortcut pointing elsewhere.", "ln -s /etc/hosts hosts-link"),
    "xargs": ("xargs - turn lines of input into arguments for a command.", "find . -name '*.log' | xargs grep ERROR"),
    "sha256sum": ("sha256sum - a fingerprint of a file's contents.", "sha256sum gem.txt"),
    "bash": ("bash - run a script file.", "bash golem.sh    or, after chmod +x golem.sh:  ./golem.sh"),
    "for": ("for - repeat for each item (inside a script or one line).", "for i in 1 2 3; do touch stone$i; done"),
}


def adventure_help() -> list[str]:
    return ["Adventure mode: real bash, as the ordinary user adventurer. Pipes |, && and > all work.",
            "Game commands:  lesson (learn the quest's commands first)   start   quest (your goal)",
            "                hint (2 coins after the first)   skip   coins   man <command>   menu (Ctrl+B)",
            "Commands worth knowing: " + "  ".join(sorted(set(ADVENTURE_PAGES) | {"ls", "cat", "ps", "chmod"})),
            "Full-screen programs (vim, less, top) do not work here; output scrolls in this pane."]
