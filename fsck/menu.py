"""The start menu: choose the challenge (defend the machine) or adventure mode.

Shown when fsck-game starts without a mode option. Returns the choice:
    "challenge"   resume the run in progress, or start one
    "new"         start a new challenge run (only offered when one is in progress)
    "adventure"   untimed quests
    None          quit

Keys: ↑ ↓ (or w s, k j) move, Enter chooses, 1-4 choose directly, q quits.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Center, Middle
from textual.widgets import Static

LOGO = (
    "┏━╸┏━┓┏━╸╻┏ ",
    "┣╸ ┗━┓┃  ┣┻┓",
    "╹  ┗━┛┗━╸╹ ╹",
)
INIT = ("╭───╮", "│◉ ◉│", "│ ◡ │", "╰───╯")
AGENT = ("▛▀▀▀▜", "▌◣ ◢▐", "▌ ▄ ▐", "▙▄▄▄▟")
WIDTH = 64


@dataclass(frozen=True)
class Choice:
    key: str            # what the menu returns
    title: str
    about: str          # one line under the title
    style: str


def choices(run_round: int | None, coins: int | None, quests_done: int) -> list[Choice]:
    """The menu's options. A run in progress is resumed by the first one."""
    out = []
    if run_round:
        out.append(Choice("challenge", f"Challenge · resume round {run_round}",
                          "Defend the machine against the agent. 10 rounds, timed.", "bold red"))
        out.append(Choice("new", "Challenge · start a new run",
                          "Starts again at round 1. The run in progress is thrown away.", "red"))
    else:
        out.append(Choice("challenge", "Challenge",
                          "Defend the machine against the agent. 10 rounds, timed; lessons first.", "bold red"))
    progress = f"{coins} coins, {quests_done} quests done" if coins else "no clock, no lives"
    out.append(Choice("adventure", "Adventure",
                      f"Treasure quests that teach everyday bash. Earn coins ({progress}).", "bold gold1"))
    out.append(Choice("quit", "Quit", "Leave the game.", "grey62"))
    return out


class MenuApp(App[str | None]):
    TITLE = "fsck"
    CSS = """
    Screen { background: $surface; }
    #menu { width: auto; height: auto; }
    """
    BINDINGS = [("ctrl+q", "quit_menu", "Quit")]

    def __init__(self, options: list[Choice]) -> None:
        super().__init__()
        self.options = options
        self.at = 0

    def compose(self) -> ComposeResult:
        with Middle():
            with Center():
                yield Static(self._draw(), id="menu")

    def _draw(self) -> Text:
        t = Text(no_wrap=True)
        for left, logo, right in zip(INIT, ("",) + LOGO, AGENT):
            t.append(f"  {left}", style="bold gold1")
            t.append(f"{logo:^{WIDTH - 18}}", style="bold bright_cyan")
            t.append(f"{right}  \n", style="bold red")
        t.append(f"{'defend a real Linux machine · learn bash on the way':^{WIDTH}}\n\n", style="grey62")
        for i, c in enumerate(self.options):
            chosen = i == self.at
            t.append("  ▶ " if chosen else "    ", style="bold bright_cyan")
            t.append(f"{i + 1}  ", style="grey50")
            t.append(f"{c.title}\n", style=c.style + (" reverse" if chosen else ""))
            t.append(f"       {c.about}\n\n", style="grey70" if chosen else "grey42")
        t.append(f"{'↑ ↓ choose · Enter start · 1-' + str(len(self.options)) + ' · q quit':^{WIDTH}}", style="grey50")
        return t

    def on_key(self, event) -> None:
        key = event.key
        if key in ("up", "w", "k"):
            self.at = (self.at - 1) % len(self.options)
        elif key in ("down", "s", "j"):
            self.at = (self.at + 1) % len(self.options)
        elif key == "enter":
            self._choose(self.at)
            return
        elif key.isdigit() and 1 <= int(key) <= len(self.options):
            self._choose(int(key) - 1)
            return
        elif key in ("q", "escape"):
            self.exit(None)
            return
        else:
            return
        self.query_one("#menu", Static).update(self._draw())

    def action_quit_menu(self) -> None:
        self.exit(None)

    def _choose(self, i: int) -> None:
        key = self.options[i].key
        self.exit(None if key == "quit" else key)


def ask(run_round: int | None, coins: int | None, quests_done: int) -> str | None:
    return MenuApp(choices(run_round, coins, quests_done)).run()
