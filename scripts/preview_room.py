"""Print one room of the real world as plain text. Run on the game Sprite:

    uv run python scripts/preview_room.py /etc

A quick look at the room layout before the real screen exists (Layer 4).
"""

import asyncio
import sys

from fsck import controller as ctl
from fsck.world import COLS, ROWS, Atlas, Glyph, LAST_X, LAST_Y, monsters_in


def draw(room, monsters) -> str:
    grid = [[" "] * COLS for _ in range(ROWS)]
    for y in range(ROWS):
        for x in range(COLS):
            if y in (0, LAST_Y):
                grid[y][x] = "-"
            elif x in (0, LAST_X):
                grid[y][x] = "|"
    for x, y in room.scorch:
        grid[y][x] = Glyph.SCORCH
    for t in room.things:
        grid[t.pos[1]][t.pos[0]] = "V" if t.vault else t.glyph
    if room.chest:
        grid[room.chest[1]][room.chest[0]] = Glyph.CHEST
    for d in room.doors:
        grid[d.pos[1]][d.pos[0]] = d.glyph
    for m in monsters:
        grid[m.pos[1]][m.pos[0]] = m.glyph
    return "\n".join("".join(row) for row in grid)


async def main(path: str) -> None:
    controller, client = ctl.connect()
    try:
        report = await controller.read(path)
        if report is None:
            raise SystemExit(f"could not read {path}: {controller.heartbeat.last_error}")
        room = Atlas().enter(report)
        print(f"{room.path}{'  (dark)' if room.dark else ''}{'  (vault)' if room.is_vault else ''}")
        print(draw(room, monsters_in(room, report.procs)))
        print("doors:  " + ", ".join(f"{d.name}{' (sealed)' if d.sealed else ''} [{d.wall.value}]" for d in room.doors))
        if room.unshown_doors:
            print(f"not drawn (reach with ls or cd): {', '.join(room.unshown_doors)}")
        print("files:  " + ", ".join(f"{t.name}{' (VAULT)' if t.vault else ''}" for t in room.things))
        if room.chest_items:
            print(f"in the chest: {len(room.chest_items)} more files")
        if room.hidden:
            print(f"hidden (ls -a): {', '.join(room.hidden)}")
        print("vault files are drawn as V here; the real screen draws them inverted in gold")
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/"))
