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
from textual.containers import Center, Horizontal, Middle
from textual.widget import Widget
from textual.widgets import Input, Static

from fsck import config, rules
from fsck.controller import Controller
from fsck.engine import Engine, MakeChallenge, RunState
from fsck.protocol import Entry, ExecResult, Report
from fsck.shell import LogLine, Shell
from fsck.world import (
    COLS, LAST_X, LAST_Y, ROWS, Atlas, Glyph, Monster, Pos, Room, Wall,
    child_path, monsters_in, sealed_reason,
)

WIDTH = config.TERMINAL_COLS
PANE_ROWS = config.TERMINAL_PANE_ROWS

# ---------------------------------------------------------------- keys

MOVES = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
QUIT_KEY = "ctrl+q"   # away from WASD, so it is never pressed by accident
SCROLL_LINE = {"up": -1, "k": -1, "down": 1, "j": 1}
SCROLL_PAGE = {"left": -1, "h": -1, "right": 1, "l": 1, "pageup": -1, "pagedown": 1}

# Keys that pick a room after ls. Lower-case letters are taken by moving and
# scrolling, so the list goes on with capitals (Shift + letter).
TRAVEL_KEYS = "1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# ---------------------------------------------------------------- drawing helpers

STYLE = {
    "wall": "grey37",
    "floor": "",
    "player": "bold cyan",
    "door": "bold yellow",
    "sealed": "dim yellow",
    "monster": "bold red",
    "vault": "bold black on gold1",
    "file": "white",
    "exec": "green",
    "config": "white",
    "log": "grey62",
    "chest": "bold magenta",
    "scorch": "dim red",
    "dark": "grey23",
}
GLYPH_STYLE = {Glyph.FILE: "file", Glyph.EXEC: "exec", Glyph.CONFIG: "config", Glyph.LOG: "log"}

PROMPT_STYLE = {"you": "bold green", "agent": "bold red", "engine": "bold grey62"}
PROMPT = {"you": "$", "agent": "agent$", "engine": "fsck$"}

PREVIEW_MAX_BYTES = 20_000

EVENT_STYLE = {
    "round": "bold cyan", "challenge": "bold red", "cleared": "green", "held": "bold green",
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


def grid_cells(room: Room, player: Pos, monsters: list[Monster]) -> list[list[tuple[str, str]]]:
    """Every cell of the room as (character, style key)."""
    cells = [[(" ", "floor") for _ in range(COLS)] for _ in range(ROWS)]
    wall = "dark" if room.dark else "wall"
    for x in range(COLS):
        cells[0][x] = ("─", wall)
        cells[LAST_Y][x] = ("─", wall)
    for y in range(ROWS):
        cells[y][0] = ("│", wall)
        cells[y][LAST_X] = ("│", wall)
    for (x, y), ch in (((0, 0), "┌"), ((LAST_X, 0), "┐"), ((0, LAST_Y), "└"), ((LAST_X, LAST_Y), "┘")):
        cells[y][x] = (ch, wall)
    for x, y in room.scorch:
        cells[y][x] = (Glyph.SCORCH, "scorch")
    for t in room.things:
        cells[t.pos[1]][t.pos[0]] = (t.glyph, "vault" if t.vault else GLYPH_STYLE.get(t.glyph, "file"))
    if room.chest:
        cells[room.chest[1]][room.chest[0]] = (Glyph.CHEST, "chest")
    for d in room.doors:
        cells[d.pos[1]][d.pos[0]] = (d.glyph, "sealed" if d.sealed else "door")
    for m in monsters:
        cells[m.pos[1]][m.pos[0]] = (m.glyph, "monster")
    cells[player[1]][player[0]] = (Glyph.PLAYER, "player")
    return cells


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


@dataclass
class Terminal:
    """Everything that ran on the world, with its output, newest last.

    Lines are stored already wrapped to the pane width, with a style each.
    `offset` counts lines scrolled up from the bottom; new output jumps back
    to the bottom so the latest command is always visible.
    """

    width: int = WIDTH
    rows: int = PANE_ROWS
    keep: int = 2000
    lines: list[tuple[str, str]] = field(default_factory=list)
    offset: int = 0

    def add(self, text: str, style: str = "") -> None:
        for raw in text.split("\n"):
            for piece in wrap(clean(raw), self.width):
                self.lines.append((piece, style))
        del self.lines[:-self.keep]
        self.offset = 0

    def command(self, line: LogLine) -> None:
        self.add(f"{PROMPT[line.who]} {line.command}", PROMPT_STYLE[line.who])
        result = line.result
        if result is None:
            self.add("(the world did not answer)", "red")
            return
        out = (result.stdout + result.stderr).rstrip("\n")
        if out:
            self.add(out)
        if result.code != 0:
            self.add(f"(exit status {result.code})", "dark_orange")

    def scroll(self, lines: int) -> None:
        """Positive scrolls down (toward newer), negative up (toward older)."""
        top = max(0, len(self.lines) - self.rows)
        self.offset = max(0, min(top, self.offset - lines))

    def visible(self) -> list[tuple[str, str]]:
        end = len(self.lines) - self.offset
        return self.lines[max(0, end - self.rows): end]


# ---------------------------------------------------------------- widgets


class RoomView(Widget):
    DEFAULT_CSS = f"RoomView {{ width: {COLS}; height: {ROWS}; }}"

    def render(self) -> Text:
        app: FsckApp = self.app  # type: ignore[assignment]
        text = Text(no_wrap=True, overflow="crop")
        if app.room is None:
            text.append("\n" * (ROWS // 2) + " " * 20 + "reading the world…", style="grey50")
            return text
        for y, row in enumerate(grid_cells(app.room, app.player, app.monsters)):
            for ch, key in row:
                text.append(ch, style=STYLE[key])
            if y < ROWS - 1:
                text.append("\n")
        return text


class TerminalView(Widget):
    DEFAULT_CSS = f"TerminalView {{ width: {WIDTH}; height: {PANE_ROWS}; }}"

    def render(self) -> Text:
        app: FsckApp = self.app  # type: ignore[assignment]
        term = app.terminal
        text = Text(no_wrap=True, overflow="crop")
        rows = term.visible()
        for i, (line, style) in enumerate(rows):
            text.append(line, style=style)
            if i < len(rows) - 1:
                text.append("\n")
        if term.offset:
            text.append(f"\n  ↑ {term.offset} newer lines below · ↓ or j to scroll down", style="reverse")
        return text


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
    #main {{ height: {ROWS}; }}
    #panel {{ width: {config.PANEL_COLS}; height: {ROWS}; padding: 0 1; }}
    #terminal {{ background: $surface; }}
    #mode {{ height: 1; width: 100%; background: $panel; }}
    #command {{ height: 1; border: none; padding: 0; display: none; }}
    #command:focus {{ border: none; }}
    """

    def __init__(self, connect: Callable[[], tuple[Controller, object]],
                 make_challenge: MakeChallenge | None = None, state: RunState | None = None):
        """connect() builds the controller and its API client. It is called on
        the app's own event loop, so the client lives and closes on it.
        make_challenge None = explore only, no rounds (used by screen tests)."""
        super().__init__()
        self._connect = connect
        self._make_challenge = make_challenge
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
        self.terminal = Terminal()
        self.travel: list[tuple[str, str]] = []     # active after ls, until the next action
        self.typed: list[str] = []                  # commands typed in the command bar
        self._recall = 0
        self.command_mode = False
        self._busy = False      # changing rooms: movement waits
        self._polling = False   # background re-read: movement does not wait

    # -- layout

    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with Horizontal(id="main"):
            yield RoomView(id="room")
            yield Static(id="panel")
        yield TerminalView(id="terminal")
        yield Static(id="mode")
        yield Input(id="command", placeholder="type a command, Enter to run, Esc to go back", disabled=True)

    async def on_mount(self) -> None:
        self.controller, self._client = self._connect()
        self.shell = Shell(self.controller.backend)
        self.shell.listeners.append(self._on_log)
        self.terminal.add("fsck: defend this machine. Type / then help for the commands you can use.", "grey62")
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
            if not await self.go("/", None):
                self.blocking.problem = "The first room could not be read. Trying again."
                await asyncio.sleep(config.WORLD_READ_S)
        self.controller.heartbeat.beat(self.controller.clock())   # waking misses do not count
        self.pop_screen()
        self.blocking = None
        self._redraw()
        self.set_interval(config.WORLD_READ_S, self._poll)
        self.set_interval(0.5, self._tick)
        if self._make_challenge is not None:
            self.engine = Engine(self.controller, self.shell, self._make_challenge,
                                 on_event=self._on_event, state=self._start_state or RunState(),
                                 progress_path=config.PROGRESS_FILE, after_crash=self._wait_for_continue)
            if self._start_state is not None:
                self.terminal.add(f"Resuming your run at round {self._start_state.round} "
                                  f"with {self._start_state.lives} lives.", "bold cyan")
            self.run_worker(self.engine.run(), exclusive=False, name="engine")

    async def _wait_for_continue(self) -> None:
        """The engine waits here after a crash until the player presses Enter."""
        if self.blocking is None:
            return
        self._continue.clear()
        await self._continue.wait()

    def _on_event(self, kind: str, message: str) -> None:
        self.terminal.add(message, EVENT_STYLE.get(kind, ""))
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
        """Keep the countdown on the status line moving between world reads."""
        if self.engine is not None and self.engine.deadline is not None:
            self.query_one("#status", Static).update(self._status())

    async def on_unmount(self) -> None:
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
            elif key == "enter" and self.blocking.ready:
                self.pop_screen()
                self.blocking = None
                self._continue.set()
                self._redraw()
            return
        if self.command_mode:
            if key == "escape":
                self._set_command_mode(False)
                event.stop()
            elif key in ("up", "down"):
                self._recall_command(-1 if key == "up" else 1)
                event.stop()
            elif key == QUIT_KEY:
                self.exit()
            return
        event.stop()
        if key == "slash":
            self._set_command_mode(True)
        elif key == QUIT_KEY:
            self.exit()
        elif key in MOVES:
            self.travel = []
            await self.move(*MOVES[key])
        elif key in SCROLL_LINE:
            self.terminal.scroll(SCROLL_LINE[key])
            self._redraw()
        elif key in SCROLL_PAGE:
            self.terminal.scroll(SCROLL_PAGE[key] * (PANE_ROWS - 1))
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
        """↑/↓ in the command bar walk back and forth through earlier commands."""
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
            self.terminal.add(f"$ {text}", PROMPT_STYLE["you"])
            self.terminal.add("The world has not loaded yet. Wait for the room to appear, then try again.", "dark_orange")
            self._redraw()
            return
        self.travel = []
        check = rules.check_player(text)
        if check.ok and check.name == "kill":
            reason = rules.kill_refusal(rules.kill_targets(check.command), self.report.procs if self.report else None)
            if reason:
                check = rules.refuse(reason, "kill")
        if not check.ok:
            self.terminal.add(f"$ {text}", PROMPT_STYLE["you"])
            reason, *tries = refusal_lines(check.message)
            self.terminal.add(f"refused: {reason}", "dark_orange")
            for line in tries:
                self.terminal.add(line, "dark_orange")
            self._redraw()
            return
        if check.local:
            words = text.split(maxsplit=1)
            if check.name == "cd":
                await self.cd(words[1].strip() if len(words) > 1 else "")
            else:
                self.terminal.add("$ help", PROMPT_STYLE["you"])
                for line in rules.help_lines():
                    self.terminal.add(line, "grey70")
                self._redraw()
            return
        line = await self.shell.run(check.command, cwd=self.room.path)
        if check.name == "ls" and line.ok and "|" not in check.command and self._lists_this_room(check.command):
            show_hidden = any(w.startswith("-") and ("a" in w or "A" in w) for w in check.command.split()[1:])
            self.travel = travel_list(self._room_dirs(show_hidden))
            for row in travel_lines(self.travel):
                self.terminal.add(row, "bold yellow")
        self._redraw()
        await self._poll()   # the command may have changed the room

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
            self.terminal.add(f"{monster.comm} (process {monster.pid}) blocks the way.", "red")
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
            self.terminal.add(f"$ cd {arg}", PROMPT_STYLE["you"])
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
        text.append(" wasd move  ↑↓jk ←→hl scroll  / command  ctrl+q quit", style="grey70")
        self.query_one("#mode", Static).update(text)

    def _redraw(self) -> None:
        if self.blocking is not None:
            return   # the game screen is not showing yet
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
        if self.engine is not None:
            st = self.engine.state
            t.append(f"   round {min(st.round, config.ROUNDS)}/{config.ROUNDS}  ", style="bold")
            t.append("♥" * st.lives + "♡" * (config.LIVES - st.lives), style="bold red")
            left = self.engine.seconds_left()
            if left is not None:
                t.append(f"  ⏱ {left:4.0f}s", style="bold dark_orange" if left < 10 else "bold")
            elif self.engine.phase in ("won", "over"):
                t.append("  RUN WON" if self.engine.phase == "won" else "  RUN OVER", style="bold")
        hb = self.controller.heartbeat if self.controller else None
        if hb and hb.down:
            t.append("   world: NOT ANSWERING", style="bold red")
        elif hb and hb.misses:
            t.append("   world: slow", style="dark_orange")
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
        t.append("VAULT /etc\n", style="gold1")
        if vault is None:
            t.append(" unreadable\n", style="red")
        else:
            for f in vault.files:
                t.append(f" {f.name:<8}")
                t.append(" ok\n" if f.exists else " GONE\n", style="green" if f.exists else "bold red")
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
        return t
