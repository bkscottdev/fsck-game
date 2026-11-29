"""Draw the game screen with sample adventure output, locally, to look at the
styling without a world:
    uv run --with cairosvg python -m scripts.preview_screen /tmp/fsck-preview.png [cols rows]
Uses the pretend world from the tests; nothing touches a Sprite."""

import asyncio
import sys

from fsck.controller import Controller
from fsck.protocol import ExecResult
from fsck.render import FsckApp
from fsck.shell import LogLine
from tests.fakes import FakeBackend, fixture

HOME = "/home/adventurer"
Q = f"{HOME}/quests/uncover-hidden-patterns"
P = f"{HOME}/practice/uncover-hidden-patterns/unit-2"

EVENTS = [
    ("adventure", "Adventure mode: no clock, no lives. You have 37 coins. Type quest to see your goal, "
                  "hint for a hint (2 coins), skip to pass on a quest."),
    ("quest", "Uncover Hidden Patterns"),
    ("meta", "◆ 25 coins · skill: find the most common item with sort | uniq -c | sort -n"),
    ("init_story", "The ancient runes hold secrets of the most common element, but they are scattered "
                   "across many scrolls. Find the most frequent symbol to unlock the treasure chest."),
    ("goal", "Find the most common word in all the files under the scrolls/ folder and write it into chest/combination."),
    ("folder", Q),
    ("offer", "This quest uses: grep, sort, uniq, tail, awk. Type lesson to learn every one of them first, "
              "or start to begin the quest now."),
    ("lesson", "Counting with sort and uniq"),
    ("meta", "3 units · skip skips a unit · start jumps to the quest"),
    ("unit", "Unit 2/3 · Remove repeats with uniq"),
    ("init", "uniq drops a line when it is the same as the line just before it, so sort first."),
    ("demo", "sort scrolls/list.txt | uniq"),
    ("demo_out", "gem"), ("demo_out", "rune"),
    ("task", "Save the sorted list of scrolls/list.txt without repeats to unique.txt."),
    ("folder", P),
]


async def main(out: str, cols: int, rows: int) -> None:
    backend = FakeBackend(report=fixture("report_root.json"))

    async def rebuild():
        pass

    app = FsckApp(lambda: (Controller(backend=backend, rebuild=rebuild), None))
    async with app.run_test(size=(cols, rows)) as pilot:
        for _ in range(50):
            if app.room is not None and app.blocking is None:
                break
            await pilot.pause(0.1)
        app._adventure_mode = True
        app.terminal.home = HOME
        app.terminal.lines.clear()
        for kind, msg in EVENTS:
            app._on_adventure_event(kind, msg)
        app.terminal.command(LogLine("you", P, "sort scrolls/list.txt", ExecResult(0, "gem\ngem\nrune\n", "")))
        app.terminal.command(LogLine("you", P, "sort scrolls/list.txt | uniq > unique.txt", ExecResult(0, "", "")))
        app._on_adventure_event("unit_done", "Unit 2 done")
        app._on_adventure_event("quest_back", "Uncover Hidden Patterns")
        app._on_adventure_event("goal", "Find the most common word in all the files under the scrolls/ folder "
                                        "and write it into chest/combination.")
        app._on_adventure_event("folder", Q)
        app.terminal.command(LogLine("you", Q, "ls -l scrolls | head -3", ExecResult(
            0, "total 40\n-rw-r--r-- 1 adventurer adventurer 31 Nov 29 19:03 scroll1.txt\n"
               "-rw-r--r-- 1 adventurer adventurer 28 Nov 29 19:03 scroll10.txt\n", "")))
        app._on_adventure_event("init", "Not quite: you counted every line, but the goal asks for the most common word.")
        app._on_adventure_event("treasure", "+25 coins (you have 62)")
        app._on_adventure_event("init", "Treasure! The quest is complete.")
        app._redraw()
        await pilot.pause(0.3)
        svg = app.export_screenshot()
    import re

    import cairosvg
    svg = re.sub(r'font-family:[^;"]*', "font-family: DejaVu Sans Mono", svg)   # a font with every symbol
    cairosvg.svg2png(bytestring=svg.encode(), write_to=out, output_width=cols * 11)


if __name__ == "__main__":
    args = sys.argv[1:]
    asyncio.run(main(args[0] if args else "/tmp/fsck-preview.png",
                     int(args[1]) if len(args) > 1 else 130, int(args[2]) if len(args) > 2 else 44))
