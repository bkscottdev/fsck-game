"""The game screen (Textual). Draws only from the reporter's JSON.

    row 0       status: where you are, and whether the world is answering
    rows 1-13   the room (60 wide)          | side panel (20 wide): meters, vault, here
    rows 14-22  terminal: every command that ran, and its output, with history
    row 23      mode bar, or the command bar while typing

Keys while moving:
    WASD          move. Walking into a door runs cd; stepping on a file runs cat.
    ↑↓ / k j      scroll the terminal one line
    ←→ / h l      scroll the terminal one page
    /             open the command bar (↑↓ there recall earlier commands)
    1-9 0 A-Z     after ls: walk to that room
    Ctrl+Q        quit (works in every mode)
"""

from __future__ import annotations

import asyncio
import posixpath
import re
import shlex
import textwrap
from dataclasses import dataclass, field
from typing import Callable

from rich.text import Text
from textual.app import App, ComposeResult
from textual.screen import Screen
from textual.containers import Center, Container, Middle
from textual.widget import Widget
from textual.widgets import Input, Static

from fsck import config, rules
from fsck.activity import ACTIVITY
from fsck.adventure import ADVENTURER, HOME as ADVENTURE_HOME, Adventure
from fsck.challenge import LaunchedChallenge
from fsck.controller import Controller
from fsck.lessons import ALL_SPELLS, PRACTICE_TIME_S, TAUGHT_IN
from fsck.engine import Engine, MakeChallenge, RunState
from fsck.protocol import Entry, ExecResult, Report
from fsck.shell import LogLine, Shell
from fsck.world import (
    COLS, LAST_X, LAST_Y, ROWS, Atlas, Glyph, Monster, Pos, Room, Wall,
    child_path, doors_toward, monsters_in, sealed_reason, telegraph, threat_goal,
)

WIDTH = config.TERMINAL_COLS
PANE_ROWS = config.TERMINAL_PANE_ROWS
WIDE_COLS = 100   # at this width or more, the output pane moves to the right, full height

# ---------------------------------------------------------------- keys

MOVES = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
QUIT_KEY = "ctrl+q"   # away from WASD, so it is never pressed by accident
MENU_KEY = "ctrl+b"   # back to the start menu (not Esc: Esc closes the command bar)
BACK_TO_MENU = "menu"  # what the app returns when the player asks for the menu
SCROLL_LINE = {"up": -1, "k": -1, "down": 1, "j": 1}
SCROLL_PAGE = {"left": -1, "h": -1, "right": 1, "l": 1, "pageup": -1, "pagedown": 1}

# Keys that pick a room after ls. Lower-case letters are taken by moving and
# scrolling, so the list goes on with capitals (Shift + letter).
TRAVEL_KEYS = "1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# ---------------------------------------------------------------- drawing helpers

STYLE = {
    "wall": "grey37",
    "floor": "",
    "player": "bold bright_cyan",
    "door": "bold yellow",
    "sealed": "dim yellow",
    "monster": "bold white on red3",   # a process: its first letter on red
    "vault": "bold black on gold1",
    "file": "white",
    "exec": "green",
    "config": "white",
    "log": "grey62",
    "chest": "bold magenta",
    "scorch": "dim red",
    "dark": "grey23",
    "alert": "bold white on red",
    "label": "yellow dim",
    "label_sealed": "grey35",
}
# The key under the side panel: what each map symbol is (two per row).
LEGEND = (   # short words on the left, so each row fits the panel
    ((Glyph.PLAYER, "player", "you"), (Glyph.DOOR, "door", "door")),
    ((Glyph.FILE, "file", "file"), ("p", "monster", "process")),
    ((Glyph.LOG, "log", "log"), (Glyph.EXEC, "exec", "program")),
    ((Glyph.CHEST, "chest", "more"), (Glyph.CONFIG, "config", "config")),
)
GLYPH_STYLE = {Glyph.FILE: "file", Glyph.EXEC: "exec", Glyph.CONFIG: "config", Glyph.LOG: "log"}

PROMPT_STYLE = {"you": "bold green", "agent": "bold red", "engine": "bold grey62"}
PROMPT = {"you": "$", "agent": "agent$", "engine": "fsck$"}

PREVIEW_MAX_BYTES = 20_000

ADVENTURE_STYLE = {   # events without a shape of their own below
    "note": "grey58", "demo_out": "grey70",
}

EVENT_STYLE = {
    "lesson": "bold cyan", "teach": "bold gold1", "spell": "bold magenta",
    "round": "bold cyan", "challenge": "bold red", "taunt": "red", "hint": "bold gold1", "init": "bold gold1", "relaunch": "dark_orange", "cleared": "green", "held": "bold green",
    "lost": "bold red", "brick": "bold red", "crash": "bold red", "restored": "green",
    "won": "bold green", "over": "bold red",
}


def meter_style(pct: float | None) -> str:
    """Spec: green, amber above 70 %, red above 90 %."""
    if pct is None:
        return "grey37"
    if pct > 90:
        return "bold red"
    if pct > 70:
        return "dark_orange"
    return "green"


def meter_bar(pct: float | None, width: int = 6) -> str:
    if pct is None:
        return "?" * width
    filled = max(0, min(width, round(pct / 100 * width)))
    return "█" * filled + "░" * (width - filled)


LABEL_MAX = 9   # door names are cut to this many characters


def door_labels(room: Room) -> list[tuple[int, int, str, str]]:
    """Each door's name, written just inside the wall beside it: under a door on
    the top wall, above one on the bottom wall, beside one on a side wall.
    Returns (x, y, character, style key) cells."""
    cells = []
    for d in room.doors:
        name = d.name if len(d.name) <= LABEL_MAX else d.name[: LABEL_MAX - 1] + "…"
        style = "label_sealed" if d.sealed else "label"
        x, y = d.pos
        if d.wall in (Wall.N, Wall.S):
            row = 1 if d.wall is Wall.N else LAST_Y - 1
            start = min(max(1, x - len(name) // 2), LAST_X - len(name))
            cells += [(start + i, row, ch, style) for i, ch in enumerate(name)]
        elif d.wall is Wall.W:
            cells += [(1 + i, y, ch, style) for i, ch in enumerate(name)]
        else:
            cells += [(LAST_X - len(name) + i, y, ch, style) for i, ch in enumerate(name)]
    return cells


def grid_cells(room: Room, player: Pos, monsters: list[Monster],
               alerts: set[str] = frozenset()) -> list[list[tuple[str, str]]]:
    """Every cell of the room as (character, style key)."""
    cells = [[(" ", "floor") for _ in range(COLS)] for _ in range(ROWS)]
    wall = "dark" if room.dark else "wall"
    for x in range(COLS):
        cells[0][x] = ("─", wall)
        cells[LAST_Y][x] = ("─", wall)
    for y in range(ROWS):
        cells[y][0] = ("│", wall)
        cells[y][LAST_X] = ("│", wall)
    for (x, y), ch in (((0, 0), "╭"), ((LAST_X, 0), "╮"), ((0, LAST_Y), "╰"), ((LAST_X, LAST_Y), "╯")):
        cells[y][x] = (ch, wall)
    if not room.dark:
        for x, y, ch, style in door_labels(room):
            cells[y][x] = (ch, style)
    for x, y in room.scorch:
        cells[y][x] = (Glyph.SCORCH, "scorch")
    for t in room.things:
        cells[t.pos[1]][t.pos[0]] = (t.glyph, "vault" if t.vault else GLYPH_STYLE.get(t.glyph, "file"))
    if room.chest:
        cells[room.chest[1]][room.chest[0]] = (Glyph.CHEST, "chest")
    for d in room.doors:
        style = "alert" if d.name in alerts else ("sealed" if d.sealed else "door")
        cells[d.pos[1]][d.pos[0]] = (d.glyph, style)
    for m in monsters:
        cells[m.pos[1]][m.pos[0]] = (m.glyph, "monster")
    cells[player[1]][player[0]] = (Glyph.PLAYER, "player")
    return cells


def vault_status(f, start_sha: str | None, lost: bool) -> tuple[str, str]:
    """One vault file's word in the side panel, and its colour.
        LOST   judged lost this run
        GONE   deleted
        HIT    its contents differ from the start of this round
        open   another user can write it: a threat could reach it (seal it)
        ok     untouched and sealed"""
    if lost:
        return "LOST", "bold red"
    if not f.exists:
        return "GONE", "bold red"
    if start_sha and f.sha256 and f.sha256 != start_sha:
        return "HIT", "bold red"
    perms = f.perms or ""
    if len(perms) >= 8 and (perms[4] == "w" and f.group != "root" or perms[7] == "w"):
        return "open", "dark_orange"
    return "ok", "green"


def breadcrumb(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    return "/ " + " › ".join(parts) if parts else "/"


def preview_command(entry: Entry) -> str:
    """What stepping on a file runs: cat, as the player would type it.
    Programs get stat (their contents are not text); big files get head."""
    q = shlex.quote(entry.name)
    if entry.exec:
        return f"stat {q}"
    if entry.size is not None and entry.size > PREVIEW_MAX_BYTES:
        return f"head -n 40 {q}"
    return f"cat {q}"


def resolve(room: str, arg: str) -> str:
    """Where `cd arg` from `room` leads. Plain `cd` goes to /."""
    if not arg:
        return "/"
    return posixpath.normpath(arg if arg.startswith("/") else posixpath.join(room, arg))


_UNPRINTABLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(line: str) -> str:
    """Make command output safe to draw: tabs expanded, control bytes shown as ?."""
    return _UNPRINTABLE.sub("?", line.expandtabs(8))


def wrap(line: str, width: int = WIDTH) -> list[str]:
    return textwrap.wrap(line, width, replace_whitespace=False, drop_whitespace=False,
                         break_on_hyphens=False) or [""]


# Lines that are fsck's own way of running a command (sudo -n bash -c "cd -- <room> && ..."),
# not processes of the world. Hidden from ps output: they are noise to the player.
_PLUMBING = re.compile(r"sudo -n bash -c cd -- |bash -c cd -- |/opt/fsck/fsck-launcher|bash /opt/fsck/run/|/opt/fsck/reporter\.sh")


def without_plumbing(text: str) -> str:
    return "\n".join(l for l in text.split("\n") if not _PLUMBING.search(l))


def refusal_lines(message: str) -> list[str]:
    """A refusal: the reason, then each suggested form on its own line."""
    reason, _, tries = message.partition("  Try: ")
    lines = [reason]
    if tries:
        lines.append("Try:  " + "   ".join(form for form in tries.split("   ") if form))
    return lines


def travel_list(names: list[str]) -> list[tuple[str, str]]:
    return list(zip(TRAVEL_KEYS, names))


def travel_lines(travel: list[tuple[str, str]], width: int = WIDTH) -> list[str]:
    """`Go there:  1 opt  2 root  3 run …`, wrapped."""
    items = "   ".join(f"{key} {name}" for key, name in travel)
    return textwrap.wrap("Go there (press the key):   " + items, width)


# ---------------------------------------------------------------- terminal history

# Who speaks, drawn at the left of their lines. Badges are the same width so
# speech lines up; portraits open a story (a quest, a round's taunt).
SPEAKERS = {
    "Init": {"badge": "◉ Init  ▏", "badge_style": "bold gold1", "style": "light_goldenrod2",
             "portrait": ("╭───╮ ", "│◉ ◉│ ", "│ ◡ │ ", "╰───╯ ", " Init ")},
    "agent": {"badge": "▼ agent ▏", "badge_style": "bold red", "style": "indian_red1",
              "portrait": ("▛▀▀▀▜ ", "▌◣ ◢▐ ", "▌ ▄ ▐ ", "▙▄▄▄▟ ", "agent ")},
}


@dataclass(frozen=True)
class Line:
    """One logical line of the terminal pane. Drawn as one or more rows:

        text          wrapped to the pane, in `style`
        label         a left column, one entry per row (a badge, or a portrait);
                      wrapped rows after it are indented under it
        rule          drawn as a full-width banner of this character, with
                      `text` on the left and `right` on the right
        plain         how tests and searches see it (default: the text)
    """

    text: str
    style: str = ""
    label: tuple[str, ...] = ()
    label_style: str = ""
    rule: str = ""
    right: str = ""
    plain: str = ""
    hang: bool = True     # False: wrapped rows start at the left edge (a prompt)

    def __post_init__(self) -> None:
        if not self.plain:
            object.__setattr__(self, "plain", self.text)

    def rows(self, width: int) -> list["Row"]:
        if self.rule:
            left = f"{self.rule * 2} {self.text} "
            right = f" {self.right} {self.rule * 2}" if self.right else ""
            if len(left) + len(right) + 2 > width:
                left = left[: max(4, width - len(right) - 3)] + "… "
            fill = self.rule * max(0, width - len(left) - len(right))
            return [Row(left + fill + right, ((left + fill + right, self.style),))]
        if self.label and not self.hang:
            lab = self.label[0]
            out = []
            for i, piece in enumerate(wrap(lab + self.text, width)):
                if i == 0:
                    out.append(Row(piece, ((piece[:len(lab)], self.label_style), (piece[len(lab):], self.style))))
                else:
                    out.append(Row(piece, ((piece, self.style),)))
            return out
        lw = max((len(l) for l in self.label), default=0)
        pieces = wrap(self.text, max(10, width - lw))
        pieces += [""] * (len(self.label) - len(pieces))          # a portrait is drawn whole
        out = []
        if lw:   # a wrapped speech row starts under the text, not one space in
            pieces = [p if i == 0 else p.lstrip(" ") for i, p in enumerate(pieces)]
        for i, piece in enumerate(pieces):
            lab = self.label[i] if i < len(self.label) else " " * lw
            segs = ((lab, self.label_style), (piece, self.style)) if lw else ((piece, self.style),)
            out.append(Row(lab + piece, segs))
        return out


class Row(tuple):
    """A drawn row: (text, segments). Unpacks as (text, segments)."""

    def __new__(cls, text: str, segments: tuple[tuple[str, str], ...]):
        return super().__new__(cls, (text, segments))

    @property
    def text(self) -> str:
        return self[0]


def speech(who: str, text: str, portrait: bool = False) -> Line:
    """A line spoken by Init or the agent, with their badge (or portrait)."""
    sp = SPEAKERS[who]
    label = sp["portrait"] if portrait else (sp["badge"],)
    return Line(text, sp["style"], label, sp["badge_style"], plain=f"{who}: {text}")


def banner(text: str, style: str, right: str = "", rule: str = "═") -> Line:
    return Line(text, f"bold {style}" if "bold" not in style else style, rule=rule, right=right)


def short_cwd(path: str, home: str = "") -> str:
    """The prompt's folder: ~ for the home folder, and only the last two
    folders of a long path."""
    if home and (path == home or path.startswith(home + "/")):
        path = "~" + path[len(home):]
    parts = path.split("/")
    if len(path) > 28 and len(parts) > 3:
        path = "…/" + "/".join(parts[-2:])
    return path


def adventure_lines(kind: str, message: str) -> list["Line | None"]:
    """How one adventure event is drawn. None is an empty row (kept single).

    Quests, sabotage and lessons open with a full-width banner, so it is
    clear where one ends and the next begins; Init and the agent speak
    beside their badge, and tell a quest's story beside their portrait."""
    if kind == "adventure":
        return [banner("ADVENTURE", "cyan"), speech("Init", message)]
    if kind == "quest":
        return [None, banner(f"✦ QUEST · {message}", "magenta")]
    if kind == "sabotage":
        return [None, banner(f"▼ SABOTAGE · {message}", "red")]
    if kind == "quest_back":
        return [None, banner(f"✦ QUEST · {message}", "magenta", right="the lesson is over")]
    if kind == "lesson":
        return [None, banner(f"✎ LESSON · {message}", "cyan", rule="─")]
    if kind == "unit":
        return [None, Line(f"┄┄ {message} ┄┄", "bold cyan")]
    if kind == "meta":
        return [Line(message, "grey62")]
    if kind in ("init_story", "agent_story"):
        return [speech("Init" if kind == "init_story" else "agent", message, portrait=True)]
    if kind in ("init", "agent"):
        return [speech("Init" if kind == "init" else "agent", message)]
    if kind in ("goal", "task"):
        label = "GOAL      ▸ " if kind == "goal" else "YOUR TURN ▸ "
        return [Line(message, "bold white", (label,), "bold magenta" if kind == "goal" else "bold cyan",
                     plain=f"{'Goal' if kind == 'goal' else 'Your turn'}: {message}")]
    if kind == "folder":
        short = "~" + message[len(ADVENTURE_HOME):] if message.startswith(ADVENTURE_HOME + "/") else message
        return [Line(f"cd {short}", "grey70", ("FOLDER    ▸ ",), "grey50", plain=f"Folder: {message}")]
    if kind == "offer":
        return [Line(message, "bold cyan", ("? ",), "bold cyan")]
    if kind == "demo":
        return [Line(message, "bold gold1", ("Init shows you: $ ",), "gold3", plain=f"Init shows you: $ {message}")]
    if kind == "unit_done":
        return [Line(f"✔ {message}", "bold green", plain=message)]
    if kind == "treasure":
        return [Line(f"✦ {message} ✦", "bold black on gold1", plain=message)]
    if kind == "note":
        return [Line(f"· {message}", "grey58", plain=message)]
    return [Line(message, ADVENTURE_STYLE.get(kind, ""))]


def round_lines(kind: str, message: str, opens_round: bool = False) -> list["Line | None"]:
    """How one event of the defence game is drawn (see adventure_lines)."""
    for who in ("Init", "agent"):
        if message.startswith(f"{who}: "):
            # The agent's taunt right under a round's banner gets its portrait.
            return [speech(who, message[len(who) + 2:], portrait=opens_round and who == "agent")]
    if kind == "challenge":
        return [None, banner(f"▼ {message}", "red")]
    if kind == "lesson":
        return [None, banner(f"✎ {message}", "cyan", rule="─")]
    if kind in ("held", "won"):
        return [Line(f"✔ {message}", "bold green", plain=message)]
    if kind in ("lost", "over", "brick"):
        return [Line(f"✖ {message}", "bold red", plain=message)]
    if kind == "spell":
        return [Line(f"✧ {message}", "bold magenta", plain=message)]
    return [Line(message, EVENT_STYLE.get(kind, ""))]


@dataclass
class Terminal:
    """Everything that ran on the world, with its output, newest last.

    `lines` holds logical lines (Line); they are wrapped to the pane's width
    only when drawn, so the pane can change size. `offset` counts drawn rows
    scrolled up from the bottom. While scrolled up, new output does not move
    the view: it is counted in `unseen` and announced at the bottom.
    Command output is shown exactly as the command printed it.
    """

    width: int = WIDTH
    rows: int = PANE_ROWS
    keep: int = 2000
    lines: list[Line] = field(default_factory=list)
    offset: int = 0
    unseen: int = 0
    home: str = ""          # shown as ~ in the prompt

    def add(self, text: str, style: str = "") -> None:
        self.put(*(Line(clean(raw), style) for raw in text.split("\n")))

    def put(self, *new: Line) -> None:
        self.lines.extend(new)
        del self.lines[:-self.keep]
        if self.offset:
            # Keep the reader's place: push the view up by what was added.
            self.offset += sum(len(l.rows(self.width)) for l in new)
            self.unseen += len(new)

    def gap(self) -> None:
        """One empty row, unless the last one already is."""
        if self.lines and self.lines[-1].text:
            self.put(Line(""))

    def echo(self, command: str, cwd: str = "") -> None:
        """The player's command, after a prompt that shows the folder it ran in."""
        prompt = f"{short_cwd(cwd, self.home)} $ " if cwd else "$ "
        self.put(Line(command, PROMPT_STYLE["you"], (prompt,), "green", plain=f"$ {command}", hang=False))

    def command(self, line: LogLine) -> None:
        if line.who == "you":
            self.echo(line.command, line.cwd)
        else:
            self.add(f"{PROMPT[line.who]} {line.command}", PROMPT_STYLE[line.who])
        result = line.result
        if result is None:
            self.add("(the world did not answer)", "red")
            return
        out = without_plumbing((result.stdout + result.stderr).rstrip("\n"))
        if out:
            self.add(out)
        if result.code != 0:
            self.add(f"(exit status {result.code})", "dark_orange")

    def wrapped(self) -> list[Row]:
        return [row for line in self.lines for row in line.rows(self.width)]

    def scroll(self, lines: int) -> None:
        """Positive scrolls down (toward newer), negative up (toward older)."""
        # While scrolled up the bottom row is the notice bar, so rows - 1 show text.
        top = max(0, len(self.wrapped()) - (self.rows - 1))
        self.offset = max(0, min(top, self.offset - lines))
        if self.offset == 0:
            self.unseen = 0

    def to_bottom(self) -> None:
        self.offset = 0
        self.unseen = 0

    def visible(self) -> list[Row]:
        """The rows to draw. While scrolled up, the last row is the notice bar."""
        all_rows = self.wrapped()
        rows = self.rows - 1 if self.offset else self.rows
        end = len(all_rows) - self.offset
        return all_rows[max(0, end - rows): end]

    def notice(self) -> str:
        if not self.offset:
            return ""
        if self.unseen:
            return f" ▼ {self.unseen} new line{'s' if self.unseen != 1 else ''} below · End jumps to the newest"
        return " ▼ more below · ↓ j scroll · End jumps to the newest"


# ---------------------------------------------------------------- widgets


class RoomView(Widget):
    DEFAULT_CSS = f"RoomView {{ width: {COLS}; height: {ROWS}; }}"

    def render(self) -> Text:
        app: FsckApp = self.app  # type: ignore[assignment]
        text = Text(no_wrap=True, overflow="crop")
        if app.room is None:
            text.append("\n" * (ROWS // 2) + " " * 20 + "reading the world…", style="grey50")
            return text
        for y, row in enumerate(grid_cells(app.room, app.player, app.moving_monsters(), app.alert_doors())):
            for ch, key in row:
                text.append(ch, style=STYLE[key])
            if y < ROWS - 1:
                text.append("\n")
        return text


class TerminalView(Widget):
    """The terminal pane. Its size comes from the layout (bottom or right)."""

    def render(self) -> Text:
        app: FsckApp = self.app  # type: ignore[assignment]
        term = app.terminal
        term.width = max(20, self.size.width)
        term.rows = max(3, self.size.height)
        text = Text(no_wrap=True, overflow="crop")
        rows = term.visible()
        for i, (_, segments) in enumerate(rows):
            for piece, style in segments:
                text.append(piece, style=style)
            if i < len(rows) - 1:
                text.append("\n")
        notice = term.notice()
        if notice:
            text.append("\n" * (term.rows - len(rows)))
            text.append(notice.ljust(term.width)[: term.width], style="bold black on dark_orange")
        return text

    def on_mouse_scroll_up(self, event) -> None:
        self.app.terminal.scroll(-3)
        self.refresh()

    def on_mouse_scroll_down(self, event) -> None:
        self.app.terminal.scroll(3)
        self.refresh()


class WaitScreen(Screen):
    """A full screen shown while the world cannot be played: waking at start,
    or crashed and being restored. Nothing else runs while it is up: no keys
    reach the game (Ctrl+Q still quits), no room reads."""

    DEFAULT_CSS = """
    WaitScreen { align: center middle; }
    #wait { width: 64; height: auto; border: round $primary; padding: 1 2; }
    """

    def __init__(self, heading: str, explain: str, note: str, heading_style: str = "bold") -> None:
        super().__init__()
        self.heading = heading
        self.heading_style = heading_style
        self.explain = explain
        self.note = note
        self.problem = ""
        self.started = 0.0
        self.waited = 0.0
        self.ready = False          # True: the wait is over, Enter continues

    def compose(self) -> ComposeResult:
        with Middle():
            with Center():
                yield Static(id="wait")

    def on_mount(self) -> None:
        self.started = asyncio.get_running_loop().time()
        self.set_interval(0.5, self.refresh_text)
        self.refresh_text()

    def refresh_text(self) -> None:
        if not self.ready:
            self.waited = asyncio.get_running_loop().time() - self.started
        t = Text()
        t.append("fsck\n\n", style="bold cyan")
        t.append(self.heading, style=self.heading_style)
        t.append(("\n\n" if self.ready else "." * (1 + int(self.waited * 2) % 3) + "\n\n"))
        t.append(f"{self.explain}\n\n", style="grey70")
        t.append(f"{self.note}\n", style="bold" if self.ready else "grey70")
        t.append(f"{'Took' if self.ready else 'Waiting'} {self.waited:.0f}s\n", style="grey50")
        if self.problem:
            t.append(f"\n{self.problem}\n", style="dark_orange")
        if self.ready:
            t.append("\nPress Enter to continue.", style="bold cyan")
            t.append("   Ctrl+Q quits.", style="grey50")
        else:
            t.append("\nCtrl+Q quits.", style="grey50")
        self.query_one("#wait", Static).update(t)


def loading_screen() -> WaitScreen:
    return WaitScreen("Waking the world",
                      "Sprites sleep when nobody uses them; the first command wakes\n"
                      "the machine. This usually takes a few seconds.",
                      "Contacting the world Sprite…")


def crash_screen(cause: str) -> WaitScreen:
    return WaitScreen("The world crashed",
                      f"Cause: {cause}\n\nThe game Sprite is putting it back from the checkpoint taken\n"
                      "at the start of this round. You lose one life.",
                      "Restoring the world…", heading_style="bold red")


class FsckApp(App):
    TITLE = "fsck"
    AUTO_FOCUS = None   # nothing takes the keyboard until / opens the command bar
    CSS = f"""
    Screen {{ layout: vertical; }}
    #status {{ height: 1; width: 100%; background: $panel; }}
    #body {{ layout: grid; grid-size: 2 2; height: 1fr;
             grid-columns: {COLS} {config.PANEL_COLS}; grid-rows: {ROWS} {PANE_ROWS}; }}
    #room {{ width: {COLS}; height: {ROWS}; }}
    #panel {{ padding: 0 1; height: 100%; }}
    #terminal {{ column-span: 2; background: $surface; height: 100%; }}
    #body.wide {{ grid-columns: {COLS} 1fr; grid-rows: {ROWS} 1fr; }}
    #body.wide #terminal {{ column-span: 1; row-span: 2; border-left: tall $panel; }}
    #mode {{ height: 1; width: 100%; background: $panel; }}
    #command {{ height: 1; border: none; padding: 0; display: none; }}
    #command:focus {{ border: none; }}
    """

    def __init__(self, connect: Callable[[], tuple[Controller, object]],
                 make_challenge: MakeChallenge | Callable[[Controller], MakeChallenge] | None = None,
                 state: RunState | None = None, challenges_need_controller: bool = False,
                 lessons: bool = True, narrator=None, agent_voice=None,
                 adventure: bool = False, adventure_settings=None):
        """connect() builds the controller and its API client. It is called on
        the app's own event loop, so the client lives and closes on it.
        make_challenge None = explore only, no rounds (used by screen tests)."""
        super().__init__()
        self._connect = connect
        self._make_challenge = make_challenge
        self._challenges_need_controller = challenges_need_controller
        self._lessons = lessons
        self._adventure_mode = adventure
        self._adventure_settings = adventure_settings
        self.adventure = None
        self._narrator = narrator
        self._agent_voice = agent_voice
        self._start_state = state
        self.engine: Engine | None = None
        self.blocking: WaitScreen | None = None
        self._continue = asyncio.Event()
        self._client = None
        self.controller: Controller | None = None
        self.shell: Shell | None = None
        self.atlas = Atlas()
        self.room: Room | None = None
        self.report: Report | None = None
        self.monsters: list[Monster] = []
        self.player: Pos = (COLS // 2, ROWS // 2)
        self.terminal = Terminal(home=ADVENTURE_HOME if adventure else "")
        self._last_event = ""
        self.travel: list[tuple[str, str]] = []     # active after ls, until the next action
        self.typed: list[str] = []                  # commands typed in the command bar
        self._recall = 0
        self.command_mode = False
        self._busy = False      # changing rooms: movement waits
        self._polling = False   # background re-read: movement does not wait

    # -- layout

    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with Container(id="body"):
            yield RoomView(id="room")
            yield Static(id="panel")
            yield TerminalView(id="terminal")
        yield Static(id="mode")
        yield Input(id="command", placeholder="type a command, Enter to run, Esc to go back", disabled=True)

    async def on_mount(self) -> None:
        # A stop or hang-up quits normally, so the round's threats are cleared.
        import signal
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            try:
                loop.add_signal_handler(sig, self.exit)
            except (NotImplementedError, RuntimeError):
                pass
        self.controller, self._client = self._connect()
        self.shell = Shell(self.controller.backend)
        self.shell.listeners.append(self._on_log)
        self.terminal.add("fsck: defend this machine. Type / then help for the commands you can use."
                          if not self._adventure_mode else
                          "fsck adventure: press / to type a command; help lists the game's own commands.", "grey62")
        self._show_mode()
        self.blocking = loading_screen()
        await self.push_screen(self.blocking)
        self.run_worker(self._start(), exclusive=False, name="start")

    async def _start(self) -> None:
        """Wake the world behind the loading screen; only once it answers and
        the first room is read does the game screen, input, reading and the
        rounds start."""
        while self.room is None:
            report = await self.controller.wake()
            if report is None:
                self.blocking.problem = (f"The world has not answered in {config.WAKE_LIMIT_S:.0f}s "
                                        f"({self.controller.heartbeat.last_error[:60]}). Still trying.")
                continue
            self.blocking.note = "The world answered. Reading the first room…"
            start_room = ADVENTURE_HOME if self._adventure_mode else "/"
            if not await self.go(start_room, None):
                self.blocking.problem = "The first room could not be read. Trying again."
                await asyncio.sleep(config.WORLD_READ_S)
        self.controller.heartbeat.beat(self.controller.clock())   # waking misses do not count
        self.pop_screen()
        self.blocking = None
        self._redraw()
        self.set_interval(config.WORLD_READ_S, self._poll)
        self.set_interval(0.2, self._tick)
        if self._adventure_mode:
            self.shell.user = ADVENTURER   # every command runs as the ordinary user
            self.adventure = Adventure(self.controller.backend, on_event=self._on_adventure_event,
                                       settings=self._adventure_settings)
            self.run_worker(self._run_adventure(), exclusive=False, name="adventure")
            return
        if self._make_challenge is not None:
            make = self._make_challenge(self.controller) if self._challenges_need_controller else self._make_challenge
            async def start_practice(spec):
                practice = LaunchedChallenge(spec, self.controller.backend, PRACTICE_TIME_S)
                await practice.launch(self.shell)
                return practice

            self.engine = Engine(self.controller, self.shell, make, start_practice=start_practice,
                                 on_event=self._on_event, state=self._start_state or RunState(),
                                 progress_path=config.PROGRESS_FILE, after_crash=self._wait_for_continue,
                                 lessons_on=self._lessons, narrator=self._narrator,
                                 agent_voice=self._agent_voice)
            if not self._lessons:
                self.engine.learn(sorted(ALL_SPELLS - set(self.engine.state.spells)))
            if hasattr(make, "prefetch"):
                make.prefetch(self.engine.state.round)   # write round 1 while the lesson runs
            if self._start_state is not None:
                self.terminal.add(f"Resuming your run at round {self._start_state.round} "
                                  f"with {self._start_state.lives} lives.", "bold cyan")
            self.run_worker(self._run_engine(), exclusive=False, name="engine")

    async def _run_engine(self) -> None:
        """Run the rounds; an unexpected failure is reported, not a crash of the screen."""
        try:
            await self.engine.run()
        except Exception as exc:   # noqa: BLE001 - shown to the player, then the run stops
            self.terminal.add(f"The game engine stopped: {type(exc).__name__}: {exc}. "
                              f"Your progress is saved; restart fsck-game to continue.", "bold red")
            self._redraw()

    # -- threats on screen

    def _threat_rooms(self) -> set[str]:
        ch = self.engine.challenge if self.engine else None
        if ch is None or self.report is None or not hasattr(ch, "threat_rooms"):
            return set()
        return ch.threat_rooms(self.report)

    def alert_doors(self) -> set[str]:
        """No door points the way to a threat: finding it is the player's job
        (playtest 28 Nov: red doors plus the room on the status line meant the
        clues were never needed)."""
        return set()

    def _threats_running(self) -> int:
        ch = self.engine.challenge if self.engine else None
        if ch is None or self.report is None or self.report.procs is None or not hasattr(ch, "token_of"):
            return 0
        return sum(1 for p in self.report.procs
                   if (tok := ch.token_of(p)) and ch.kind_of(tok) == "threat")

    def moving_monsters(self) -> list[Monster]:
        """Threats walk toward their target over the countdown (the telegraph)."""
        ch = self.engine.challenge if self.engine else None
        left = self.engine.seconds_left() if self.engine else None
        if ch is None or left is None or self.report is None or self.report.procs is None \
                or not hasattr(ch, "target_of") or self.room is None:
            return self.monsters
        progress = 1 - left / max(1.0, ch.time_limit_s + config.ROUND_GRACE_S)
        by_pid = {p.pid: p for p in self.report.procs}
        moved = []
        for m in self.monsters:
            proc = by_pid.get(m.pid)
            target = ch.target_of(proc) if proc else None
            if target is None:
                moved.append(m)
                continue
            pos = telegraph(m.pos, threat_goal(self.room, target), progress)
            if pos == self.player or self.room.door_at(pos):
                pos = m.pos
            moved.append(Monster(m.pid, m.comm, pos))
        return moved

    def note(self, text: str) -> None:
        self.terminal.add(text, "grey50")
        self._redraw()

    async def _recheck_room(self) -> None:
        """After a restore the world is as it was at the round's start: the room
        the player stood in may not exist any more. Move them to / if so."""
        if self.room is None:
            return
        report = await self.controller.read(self.room.path)
        if report is None or not report.cwd_exists:
            self.terminal.add(f"{self.room.path} no longer exists after the restore; you are back at /.", "grey62")
            await self.go("/", None)

    async def _wait_for_continue(self) -> None:
        """The engine waits here after a crash until the player presses Enter."""
        if self.blocking is None:
            return
        self._continue.clear()
        await self._continue.wait()

    def _on_event(self, kind: str, message: str) -> None:
        for line in round_lines(kind, message, opens_round=self._last_event == "challenge"):
            if line is None:
                self.terminal.gap()
            else:
                self.terminal.put(line)
        self._last_event = kind
        if kind == "crash":
            if self.blocking is None:
                self._set_command_mode(False)
                self.blocking = crash_screen(message.removeprefix("The world crashed: ").removesuffix(". Restoring it…"))
                self.push_screen(self.blocking)
            else:
                self.blocking.note = message
        elif kind == "restored" and self.blocking is not None:
            # Keep the screen up so the player can read it; Enter continues.
            self.blocking.ready = True
            self.blocking.note = message
            self.blocking.refresh_text()
        self._redraw()

    def _tick(self) -> None:
        """Keep the countdown and the busy spinner on the status line moving."""
        if self.blocking is not None or self.room is None or len(self.screen_stack) > 1:
            return   # another screen (a wait screen, the spell book) is on top
        if self.engine is not None and self.engine.deadline is not None:
            self.query_one("#room", RoomView).refresh()
        self.query_one("#status", Static).update(self._status())

    def on_resize(self, event) -> None:
        self._arrange(event.size.width)

    def _arrange(self, width: int) -> None:
        """Wide terminal: output pane on the right, full height; the panel goes
        under the room. Narrow: output pane under the room (80x24 fits)."""
        if self.blocking is not None:
            return
        body = self.query_one("#body")
        wide = width >= WIDE_COLS
        if wide == body.has_class("wide"):
            return
        terminal, panel = self.query_one("#terminal"), self.query_one("#panel")
        if wide:
            body.add_class("wide")
            body.move_child(terminal, before=panel)
        else:
            body.remove_class("wide")
            body.move_child(panel, before=terminal)
        self._redraw()

    async def on_unmount(self) -> None:
        # Quitting mid-round: stop the round's attack processes on the world.
        ch = self.engine.challenge if self.engine else None
        if ch is not None and self.shell is not None:
            try:
                await asyncio.wait_for(ch.cleanup(self.shell), 10)
            except Exception:
                pass
        if self._client is not None:
            await self._client.aclose()

    # -- world

    async def go(self, path: str, came_through: Wall | None, came_from: str | None = None) -> bool:
        """Read `path` from the world and make it the current room."""
        self._busy = True
        try:
            report = await self.controller.read(path)
        finally:
            self._busy = False
        if report is None:
            self.terminal.add(f"The world did not answer ({self.controller.heartbeat.last_error[:60]}).", "red")
            self._redraw()
            return False
        room = self.atlas.enter(report, came_through)
        door = room.door_to(came_from) if came_from else None
        if door is None and room.entry_wall is not None and came_from is None:
            door = room.door_to(posixpath.dirname(room.path) or "/")
        self.room, self.report = room, report
        self.player = room.spawn(door)
        self.monsters = monsters_in(room, report.procs)
        self.travel = []
        if self.engine is not None:
            self.engine.notice("room", path=room.path)
            visible = [m for m in self.monsters]
            if visible:
                letters = ", ".join(sorted({m.glyph for m in visible}))
                self.terminal.add(f"There {'is a process' if len(visible) == 1 else f'are {len(visible)} processes'} "
                                  f"in this room ({letters}). It may be a decoy: the clues tell you which "
                                  f"process is real.", "grey62")
        if room.dark:
            self.terminal.add("This room is dark: its listing cannot be read. Press / and type cd <name> to move on.", "grey62")
        self._redraw()
        return True

    async def _poll(self) -> None:
        """Re-read the current room every second; this is also the heartbeat."""
        if self._polling or self._busy or self.room is None or self.blocking is not None:
            return
        self._polling = True
        try:
            report = await self.controller.read(self.room.path)
        finally:
            self._polling = False
        # Ignore a read that finished after the player changed rooms.
        if report is not None and self.room is not None and not self._busy and report.cwd == self.room.path:
            self.room = self.atlas.enter(report)
            self.report = report
            self.monsters = monsters_in(self.room, report.procs)
        self._redraw()

    # -- input

    async def on_key(self, event) -> None:
        key = event.key
        if self.blocking is not None:
            event.stop()
            if key == QUIT_KEY:
                self.exit()
            elif key == MENU_KEY:
                self.exit(BACK_TO_MENU)
            elif key == "enter" and self.blocking.ready:
                self.pop_screen()
                self.blocking = None
                self._continue.set()
                self._redraw()
                self.run_worker(self._recheck_room(), exclusive=False)
            return
        if self.command_mode:
            if key == "escape":
                self._set_command_mode(False)
                event.stop()
            elif key in ("up", "down"):
                self._recall_command(1 if key == "up" else -1)   # up = older, as in bash
                event.stop()
            elif key == QUIT_KEY:
                self.exit()
            elif key == MENU_KEY:
                self.exit(BACK_TO_MENU)
            return
        event.stop()
        if key == "slash":
            self._set_command_mode(True)
        elif key == QUIT_KEY:
            self.exit()
        elif key == MENU_KEY:
            self.exit(BACK_TO_MENU)
        elif key in MOVES:
            self.travel = []
            await self.move(*MOVES[key])
        elif key in SCROLL_LINE:
            self.terminal.scroll(SCROLL_LINE[key])
            self._redraw()
        elif key in SCROLL_PAGE:
            self.terminal.scroll(SCROLL_PAGE[key] * max(1, self.terminal.rows - 2))
            self._redraw()
        elif key == "end":
            self.terminal.to_bottom()
            self._redraw()
        elif event.character and any(k == event.character for k, _ in self.travel):
            target = next(name for k, name in self.travel if k == event.character)
            self.travel = []
            await self.cd(target)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if text:
            self.typed.append(text)
            await self.run_command(text)

    def _recall_command(self, step: int) -> None:
        """↑/↓ in the command bar walk back and forth through earlier commands,
        as in bash: ↑ goes to older ones, ↓ back toward an empty line."""
        if not self.typed:
            return
        self._recall = max(0, min(len(self.typed), self._recall + step))
        box = self.query_one("#command", Input)
        box.value = self.typed[-self._recall] if self._recall else ""
        box.cursor_position = len(box.value)

    async def run_command(self, text: str) -> None:
        """Check a typed command against the rules, then run it in this room."""
        self._set_command_mode(False)
        if self.room is None:
            self.terminal.echo(text, self.room.path if self.room else "")
            self.terminal.add("The world has not loaded yet. Wait for the room to appear, then try again.", "dark_orange")
            self._redraw()
            return
        if self.adventure is not None:
            await self._adventure_command(text)
            return
        self.travel = []
        known = set(self.engine.state.spells) if self.engine else None
        lesson = self.engine.lesson if self.engine else None
        check = rules.check_player(text, cwd=self.room.path, known=known, taught_in=TAUGHT_IN,
                                   lesson_round=lesson.before_round if lesson else None)
        if check.ok and check.name == "kill":
            reason = rules.kill_refusal(rules.kill_targets(check.command),
                                        self.report.procs if self.report else None, room=self.room.path)
            if reason:
                check = rules.refuse(reason, "kill")
        if not check.ok:
            self.terminal.echo(text, self.room.path if self.room else "")
            reason, *tries = refusal_lines(check.message)
            self.terminal.add(f"refused: {reason}", "dark_orange")
            for line in tries:
                self.terminal.add(line, "dark_orange")
            self._redraw()
            return
        if check.local:
            await self._local_command(text, check, known)
            self._notice_command(check.name, text)
            return
        line = await self.shell.run(check.command, cwd=self.room.path)
        self._notice_command(check.name, check.command)
        if check.name == "ls" and line.ok and "|" not in check.command and self._lists_this_room(check.command):
            show_hidden = any(w.startswith("-") and ("a" in w or "A" in w) for w in check.command.split()[1:])
            self.travel = travel_list(self._room_dirs(show_hidden))
            for row in travel_lines(self.travel):
                self.terminal.add(row, "bold yellow")
        self._redraw()
        await self._poll()   # the command may have changed the room

    # -- adventure mode

    async def _run_adventure(self) -> None:
        try:
            await self.adventure.run()
        except Exception as exc:   # noqa: BLE001 - shown to the player
            self.terminal.add(f"Adventure stopped: {type(exc).__name__}: {exc}. Restart with scripts/play.sh --adventure.",
                              "bold red")
            self._redraw()

    def _on_adventure_event(self, kind: str, message: str) -> None:
        if kind == "goto":   # Init moves the player (into a lesson unit's folder)
            self.run_worker(self.cd(message), group="adventure-goto")
            return
        for line in adventure_lines(kind, message):
            if line is None:
                self.terminal.gap()
            else:
                self.terminal.put(line)
        self._redraw()

    async def _adventure_command(self, text: str) -> None:
        here = self.room.path
        self.travel = []
        check = rules.check_adventure(text, cwd=here)
        if not check.ok:
            self.terminal.echo(text, self.room.path if self.room else "")
            self.terminal.add(f"refused: {check.message}", "dark_orange")
            self._redraw()
            return
        if check.local:
            words = check.command.split()
            name = check.name
            if name == "menu":
                self.exit(BACK_TO_MENU)
                return
            if name == "cd":
                arg = text.split(maxsplit=1)[1].strip() if len(text.split()) > 1 else "~"
                if arg == "~" or arg.startswith("~/"):   # ~ is the adventurer's home, as in bash
                    arg = ADVENTURE_HOME + arg[1:]
                await self.cd(arg)
                self.adventure.notice("command", text=text, output="", cmd=text, ok=True, code=0,
                                      cwd=self.room.path, moved=True)
                return
            self.terminal.echo(text, self.room.path if self.room else "")
            if name in ("skip", "quest", "hint", "lesson", "start"):
                self.adventure.notice(name, cwd=self.room.path)
            elif name == "coins":
                self.terminal.add(f"You have {self.adventure.state.coins} coins "
                                  f"({len(self.adventure.state.completed)} quests done).", "bold green")
            elif name in ("man", "help") and len(words) > 1:
                page = rules.ADVENTURE_PAGES.get(words[1]) or (tuple(rules.manual_page(words[1]) or ()))
                if not page:
                    self.terminal.add(f"No page for '{words[1]}'. Try: {words[1]} --help  (real help text), or help.",
                                      "dark_orange")
                for i, line in enumerate(page):
                    self.terminal.add(line, "bold magenta" if i == 0 else "grey85")
            else:
                for line in rules.adventure_help():
                    self.terminal.add(line, "grey70")
            self._redraw()
            return
        line = await self.shell.run(check.command, cwd=here, timeout=30)
        if check.command.strip() in ("ls", "ls -a", "ls -la", "ls -al") and line.ok:
            self.travel = travel_list(self._room_dirs("a" in check.command))
            for row in travel_lines(self.travel):
                self.terminal.add(row, "bold yellow")
        output = (line.result.stdout + line.result.stderr) if line.result else "(the world did not answer)"
        self.adventure.notice("command", text=f"(in {here}) {check.command}", output=output,
                              cmd=check.command, ok=line.ok, code=line.result.code if line.result else None,
                              cwd=here)
        self._redraw()
        await self._poll()

    async def _local_command(self, text: str, check, known: set[str] | None) -> None:
        """cd, help, man and skip: handled by the game itself."""
        words = check.command.split()
        if check.name == "cd":
            await self.cd(text.split(maxsplit=1)[1].strip() if len(text.split()) > 1 else "")
            return
        if check.name == "menu":
            self.exit(BACK_TO_MENU)
            return
        self.terminal.echo(text, self.room.path if self.room else "")
        if check.name == "skip":
            if self.engine is None or self.engine.lesson is None:
                self.terminal.add("There is no lesson to skip right now.", "grey70")
            else:
                self.engine.notice("skip")
        elif check.name in ("man", "help") and len(words) > 1:
            name = words[1]
            page = rules.manual_page(name, known)
            if page is None:
                self.terminal.add(f"No page for '{name}': it is not a command in this game. Type help.", "dark_orange")
            elif known is not None and name not in known and name not in rules.ALWAYS_KNOWN | {"man"}:
                when = TAUGHT_IN.get(name)
                self.terminal.add(f"You have not learned {name} yet."
                                  + (f" Init teaches it before round {when}." if when else ""), "dark_orange")
            else:
                self.terminal.add(page[0], "bold magenta")
                for line in page[1:]:
                    self.terminal.add(line, "grey85")
        else:
            left = len(ALL_SPELLS - known) if known is not None else 0
            for line in rules.help_lines(known, left):
                self.terminal.add(line, "grey70")
        self._redraw()

    def _notice_command(self, name: str, text: str) -> None:
        if self.engine is not None and self.room is not None:
            self.engine.notice("command", name=name, text=text, room=self.room.path)

    def _lists_this_room(self, command: str) -> bool:
        args = [w for w in command.split()[1:] if not w.startswith("-")]
        return not args or args == ["."]

    def _room_dirs(self, hidden: bool) -> list[str]:
        if self.report is None or self.report.entries is None:
            return []
        names = [e.name for e in self.report.entries if e.type == "dir" and (hidden or not e.hidden)]
        return [n for n in sorted(names) if sealed_reason(child_path(self.room.path, n)) is None]

    async def move(self, dx: int, dy: int) -> None:
        if self.room is None or self._busy:
            return
        target = (self.player[0] + dx, self.player[1] + dy)
        door = self.room.door_at(target)
        if door is not None:
            if door.sealed:
                self.terminal.add(f"{door.name} is sealed: {door.sealed}", "dim yellow")
                self._redraw()
            elif door.name == "..":
                await self.cd("..")
            else:
                await self.cd(door.name, through=door.wall)
            return
        monster = next((m for m in self.monsters if m.pos == target), None)
        if monster:
            self.terminal.add(f"A process called {monster.comm} blocks the way. "
                              f"Is it the real threat? Check the clues.", "red")
            self._redraw()
            return
        if self.room.blocked(target):
            return
        self.player = target
        thing = self.room.thing_at(target)
        if thing is not None:
            await self.preview(thing.name)
        elif self.room.chest == target:
            await self.open_chest()
        self._redraw()

    async def cd(self, arg: str, through: Wall | None = None) -> None:
        if self.room is None:
            return
        here = self.room.path
        target = resolve(here, arg)
        reason = sealed_reason(target)
        if reason:
            self.terminal.echo(f"cd {arg}", self.room.path if self.room else "")
            self.terminal.add(f"refused: {arg} is sealed. {reason}", "dark_orange")
            self._redraw()
            return
        line = await self.shell.run(f"cd {shlex.quote(arg)}" if arg else "cd /", cwd=here)
        if not line.ok:
            self._redraw()
            return
        going_up = target == posixpath.dirname(here) and here != "/"
        await self.go(target, None if going_up else through, came_from=here if going_up else None)

    async def preview(self, name: str) -> None:
        if self.room is None:
            return
        entry = next((e for e in (self.report.entries or ()) if e.name == name), None) if self.report else None
        command = preview_command(entry) if entry else f"cat {shlex.quote(name)}"
        await self.shell.run(command, cwd=self.room.path)

    async def open_chest(self) -> None:
        """The chest holds the files past the cap. Opening it = ls."""
        if self.room is None:
            return
        self.terminal.add(f"(the chest: {len(self.room.chest_items)} files not drawn in this room)", "grey62")
        await self.shell.run("ls -p", cwd=self.room.path)

    # -- drawing

    def _on_log(self, line: LogLine) -> None:
        self.terminal.command(line)
        if self.blocking is None:
            self.query_one("#terminal", TerminalView).refresh()

    def _set_command_mode(self, on: bool) -> None:
        self.command_mode = on
        self._recall = 0
        box = self.query_one("#command", Input)
        box.display = on
        box.disabled = not on    # a hidden, enabled Input would swallow movement keys
        self.query_one("#mode", Static).display = not on
        if on:
            box.focus()
        else:
            box.value = ""
            self.set_focus(None)
        self._show_mode()

    def _show_mode(self) -> None:
        text = Text(no_wrap=True)
        text.append(" MOVE ", style="bold black on cyan")
        text.append(" wasd move  ↑↓jk ←→hl scroll  / command  ctrl+b menu  ctrl+q quit", style="grey70")
        self.query_one("#mode", Static).update(text)

    def _redraw(self) -> None:
        if self.blocking is not None:
            return   # the game screen is not showing yet
        self._arrange(self.size.width)
        self.query_one("#room", RoomView).refresh()
        self.query_one("#terminal", TerminalView).refresh()
        self.query_one("#status", Static).update(self._status())
        self.query_one("#panel", Static).update(self._panel())

    def _status(self) -> Text:
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(" fsck ", style="bold black on cyan")
        t.append("  " + breadcrumb(self.room.path if self.room else "/"), style="bold")
        if self.room is not None and self.room.is_vault:
            t.append("   THE VAULT", style="bold gold1")
        if self.adventure is not None:
            st = self.adventure.state
            t.append(f"   ADVENTURE  ◆ {st.coins} coins", style="bold gold1")
            if self.adventure.unit_at is not None:
                i, n = self.adventure.unit_at
                t.append(f"   LESSON unit {i}/{n}", style="bold cyan")
            elif self.adventure.current is not None:
                t.append(f"   {self.adventure.current.quest.title}", style="bold magenta")
        elif self.engine is not None and self.engine.lesson is not None:
            lesson = self.engine.lesson
            t.append(f"   LESSON {lesson.before_round}: {lesson.title}  "
                     f"step {self.engine.lesson_step + 1}/{len(lesson.steps)}  (no clock)", style="bold gold1")
        elif self.engine is not None:
            st = self.engine.state
            t.append(f"   round {min(st.round, config.ROUNDS)}/{config.ROUNDS}  ", style="bold")
            t.append("♥" * st.lives + "♡" * (config.LIVES - st.lives), style="bold red")
            running = self._threats_running()
            if running:
                t.append(f"  ⚠ {running} threat{'s' if running != 1 else ''}", style="bold red")
            left = self.engine.seconds_left()
            if left is not None:
                t.append(f"  ⏱ {left:4.0f}s", style="bold dark_orange" if left < 10 else "bold")
            elif self.engine.phase in ("won", "over"):
                t.append("  RUN WON" if self.engine.phase == "won" else "  RUN OVER", style="bold")
        busy = ACTIVITY.current()
        if busy is not None:
            label, seconds, background = busy
            t.append(f"   {ACTIVITY.frame()} {label}… {seconds:.0f}s",
                     style="grey50" if background else "bold cyan")
        hb = self.controller.heartbeat if self.controller else None
        if hb and hb.down:
            t.append("   world: NOT ANSWERING", style="bold red")
        elif hb and hb.unreachable:
            t.append("   connection trouble", style="dark_orange")
        elif hb and hb.misses:
            t.append("   world: failing", style="bold red")
        return t

    def _panel(self) -> Text:
        w = config.PANEL_COLS - 2
        t = Text(no_wrap=True, overflow="crop")
        meters = self.report.meters if self.report else None
        for label, pct in (("DISK", meters.disk_pct if meters else None), ("MEM ", meters.mem_pct if meters else None)):
            t.append(f"{label} ")
            t.append(meter_bar(pct), style=meter_style(pct))
            t.append(f" {pct if pct is not None else '?'}%\n")
        load = meters.load1 if meters else None
        t.append(f"LOAD {load if load is not None else '?'}\n")
        t.append("─" * w + "\n", style="grey37")
        vault = self.report.vault if self.report else None
        if not self._adventure_mode:   # adventure mode has no vault to defend
            t.append("VAULT /etc\n", style="gold1")
            if vault is None:
                t.append(" unreadable\n", style="red")
            else:
                lost = set(self.engine.state.lost_since_crash) if self.engine else set()
                baseline = self.engine.baseline if self.engine else {}
                for f in vault.files:
                    word, style = vault_status(f, baseline.get(f.name), f.name in lost)
                    t.append(f" {f.name:<8}")
                    t.append(f" {word}\n", style=style)
            t.append("─" * w + "\n", style="grey37")
        room = self.room
        if room is not None:
            here = room.thing_at(self.player)
            entry = next((e for e in (self.report.entries or ()) if here and e.name == here.name), None) if self.report else None
            if entry is not None:
                t.append(f"{entry.name[:w]}\n", style="bold")
                t.append(f"{entry.perms or '?'} {entry.owner or '?'}\n"[: w + 1])
            else:
                t.append(f"{len([d for d in room.doors if d.name != '..'])} doors  {len(room.things)} files\n")
                hidden = f"+{len(room.unshown_doors)} rooms (ls)" if room.unshown_doors else ""
                t.append(hidden + "\n")
        try:
            room_rows = self.query_one("#panel").size.height
        except Exception:   # noqa: BLE001 - not mounted yet
            room_rows = 0
        if room_rows - t.plain.count("\n") < len(LEGEND) + 1:
            return t   # the key is drawn only where it fits (not beside the room at 80x24)
        t.append("─" * w + "\n", style="grey37")
        for row in LEGEND:
            for i, (glyph, key, word) in enumerate(row):
                t.append(glyph, style=STYLE[key])
                t.append(f" {word:<5} " if i == 0 else f" {word}", style="grey50")
            t.append("\n")
        return t
