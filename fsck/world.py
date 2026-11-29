"""Turn the reporter's view of a directory into a room. Pure logic, no I/O.

Mapping (spec, "World model"):
    directory       -> room, one on screen at a time
    subdirectory    -> door; walking through it is `cd`
    file            -> object on the floor, glyph by type
    root process    -> monster (placement here; movement is the engine's)
    /etc            -> the vault; its protected files are drawn inverted

Placement is deterministic, so a room looks the same on every visit:
    - doors: the way to the vault first, then enterable rooms by name,
      then sealed ones; dealt round-robin to the walls (north, east,
      south, west, minus the wall the parent door is on), spaced evenly
      along each wall; at most DOOR_CAP drawn, the rest reachable with ls
    - parent door: centred on the wall the player came in through
    - files: sorted, vault files first, on a fixed grid; at most FILE_CAP
      drawn, the rest go in the chest (opening it = ls | less)
    - hidden entries (names starting with ".") are never drawn: finding
      them with ls -a is part of the game

The layout of a room is fixed the first time it is seen (Atlas caches it by
path). Later visits refresh its contents: a file that has vanished leaves a
scorch mark where it stood, new files take free spots.
"""

from __future__ import annotations

import enum
import posixpath
from dataclasses import dataclass, field

from fsck import config
from fsck.protocol import Entry, Proc, Report

Pos = tuple[int, int]  # (x, y), 0-based, inside the GRID_COLS x GRID_ROWS room


class Wall(enum.Enum):
    N = "north"
    E = "east"
    S = "south"
    W = "west"

    @property
    def opposite(self) -> "Wall":
        return {Wall.N: Wall.S, Wall.S: Wall.N, Wall.E: Wall.W, Wall.W: Wall.E}[self]

    @property
    def inward(self) -> Pos:
        """One step from this wall into the room."""
        return {Wall.N: (0, 1), Wall.S: (0, -1), Wall.E: (-1, 0), Wall.W: (1, 0)}[self]


WALL_ORDER = (Wall.N, Wall.E, Wall.S, Wall.W)

COLS, ROWS = config.GRID_COLS, config.GRID_ROWS
LAST_X, LAST_Y = COLS - 1, ROWS - 1
CORNER_MARGIN = 3  # doors stay this many cells away from a corner

# Fixed interior grid for files: 4 columns x 3 rows = FILE_CAP spots.
FILE_COLUMNS = (12, 24, 36, 48)
FILE_ROWS = (3, 6, 9)
FILE_SLOTS: tuple[Pos, ...] = tuple((x, y) for y in FILE_ROWS for x in FILE_COLUMNS)
assert len(FILE_SLOTS) == config.FILE_CAP
CHEST_POS: Pos = (54, 10)

CONFIG_SUFFIXES = (".conf", ".cfg", ".ini", ".yaml", ".yml", ".json", ".toml", ".rules", ".list")
LOG_SUFFIXES = (".log", ".journal")


class Glyph:
    # One cell each, from the symbols every common terminal font draws one
    # cell wide (no emoji: those are two cells in some terminals).
    PLAYER = "☻"
    DOOR = "▓"
    SEALED = "▒"
    FILE = "▪"
    EXEC = "♦"
    CONFIG = "≡"
    LOG = "≈"
    CHEST = "■"
    SCORCH = "░"


# ---------------------------------------------------------------- paths


def depth(path: str) -> int:
    path = posixpath.normpath(path)
    return 0 if path == "/" else path.count("/")


def child_path(room: str, name: str) -> str:
    return posixpath.normpath(posixpath.join(room, name))


def parent_path(room: str) -> str | None:
    room = posixpath.normpath(room)
    return None if room == "/" else posixpath.dirname(room)


def sealed_reason(path: str) -> str | None:
    """Why a directory cannot be entered as a room, or None if it can."""
    path = posixpath.normpath(path)
    if path == "/opt/fsck" or path.startswith("/opt/fsck/"):
        return "fsck's own machinery; it holds the attack's settings"
    for root in config.UNRENDERED_ROOTS:
        if path == root or path.startswith(root + "/"):
            return f"{root} is the kernel's view of the machine, not a place"
    if depth(path) > config.MAX_DEPTH:
        return f"deeper than {config.MAX_DEPTH} levels; reach it with cd"
    return None


# ---------------------------------------------------------------- objects


@dataclass(frozen=True)
class Door:
    name: str          # entry name; ".." for the parent door
    target: str        # absolute path it leads to
    pos: Pos
    wall: Wall
    sealed: str | None = None  # reason it cannot be walked through

    @property
    def glyph(self) -> str:
        return Glyph.SEALED if self.sealed else Glyph.DOOR


@dataclass(frozen=True)
class Thing:
    name: str
    pos: Pos
    glyph: str
    vault: bool = False   # a protected vault file: drawn inverted


@dataclass(frozen=True)
class Monster:
    pid: int
    comm: str
    pos: Pos

    @property
    def glyph(self) -> str:
        return (self.comm[:1] or "?").upper()


@dataclass
class Room:
    path: str
    dark: bool                     # the listing could not be read
    doors: list[Door]
    things: list[Thing]
    scorch: list[Pos]              # where files stood that are now gone
    chest: Pos | None              # present when files overflowed FILE_CAP
    chest_items: list[str]
    unshown_doors: list[str]       # subdirectories past DOOR_CAP (reach with ls / cd)
    hidden: list[str]              # dot-entries, revealed only by ls -a
    entry_wall: Wall | None        # wall the parent door is on (None at /)

    @property
    def is_vault(self) -> bool:
        return posixpath.normpath(self.path) == config.VAULT_DIR

    def door_at(self, pos: Pos) -> Door | None:
        return next((d for d in self.doors if d.pos == pos), None)

    def thing_at(self, pos: Pos) -> Thing | None:
        return next((t for t in self.things if t.pos == pos), None)

    def door_to(self, target: str) -> Door | None:
        target = posixpath.normpath(target)
        return next((d for d in self.doors if d.target == target), None)

    def spawn(self, through: Door | None) -> Pos:
        """Where the player stands on arrival: just inside the door used."""
        if through is None:
            return (COLS // 2, ROWS // 2)
        dx, dy = through.wall.inward
        return (through.pos[0] + dx, through.pos[1] + dy)

    def blocked(self, pos: Pos) -> bool:
        """Walls block movement except where there is a door."""
        x, y = pos
        on_wall = x in (0, LAST_X) or y in (0, LAST_Y)
        outside = not (0 <= x <= LAST_X and 0 <= y <= LAST_Y)
        return outside or (on_wall and self.door_at(pos) is None)


# ---------------------------------------------------------------- placement


def wall_cells(wall: Wall, count: int) -> list[Pos]:
    """`count` positions spaced evenly along a wall, away from the corners."""
    if count <= 0:
        return []
    horizontal = wall in (Wall.N, Wall.S)
    length = (COLS if horizontal else ROWS) - 2 * CORNER_MARGIN
    offsets = [CORNER_MARGIN + round((i + 1) * length / (count + 1)) for i in range(count)]
    if horizontal:
        y = 0 if wall is Wall.N else LAST_Y
        return [(o, y) for o in offsets]
    x = LAST_X if wall is Wall.E else 0
    return [(x, o) for o in offsets]


def wall_centre(wall: Wall) -> Pos:
    return {Wall.N: (COLS // 2, 0), Wall.S: (COLS // 2, LAST_Y),
            Wall.W: (0, ROWS // 2), Wall.E: (LAST_X, ROWS // 2)}[wall]


def place_doors(room: str, names: list[str], parent_wall: Wall | None) -> list[Door]:
    """Deal sorted door names round-robin to the free walls, spaced evenly."""
    walls = [w for w in WALL_ORDER if w is not parent_wall]
    per_wall: dict[Wall, list[str]] = {w: [] for w in walls}
    for i, name in enumerate(names):
        per_wall[walls[i % len(walls)]].append(name)

    doors = []
    for wall in walls:
        cells = wall_cells(wall, len(per_wall[wall]))
        for name, pos in zip(per_wall[wall], cells):
            target = child_path(room, name)
            doors.append(Door(name, target, pos, wall, sealed_reason(target)))
    return doors


def glyph_for(room: str, entry: Entry) -> str:
    name = entry.name.lower()
    if entry.exec:
        return Glyph.EXEC
    if name.endswith(LOG_SUFFIXES) or room.startswith("/var/log"):
        return Glyph.LOG
    if name.endswith(CONFIG_SUFFIXES) or room == "/etc" or room.startswith("/etc/"):
        return Glyph.CONFIG
    return Glyph.FILE


def door_order(room: str, names: list[str]) -> list[str]:
    """Which doors get the DOOR_CAP drawn spots: the way to the vault first,
    then rooms you can enter, by name, then sealed ones."""
    vault = config.VAULT_DIR.rstrip("/") + "/"

    def key(name: str):
        target = child_path(room, name)
        toward_vault = not (vault.startswith(target.rstrip("/") + "/"))
        return (toward_vault, sealed_reason(target) is not None, name)

    return sorted(names, key=key)


def file_order(room: str, entries: list[Entry]) -> list[Entry]:
    """Vault files first (so they are never in the chest), then by name."""
    vault = set(config.VAULT_FILES) if posixpath.normpath(room) == config.VAULT_DIR else set()
    return sorted(entries, key=lambda e: (e.name not in vault, e.name))


# ---------------------------------------------------------------- layout cache


@dataclass
class _Layout:
    """What is fixed about a room after its first visit."""
    parent_wall: Wall | None
    door_pos: dict[str, tuple[Pos, Wall]]   # name -> position, for drawn doors
    file_slot: dict[str, Pos]               # name -> slot, for drawn files
    scorch: dict[Pos, str] = field(default_factory=dict)   # slot -> name of the file that vanished


@dataclass
class Atlas:
    """Every room seen so far, by path. Makes return trips look the same."""

    layouts: dict[str, _Layout] = field(default_factory=dict)

    def enter(self, report: Report, came_through: Wall | None = None) -> Room:
        """Build the room from a fresh report.

        came_through: the wall of the door the player used in the previous
        room, when they walked down into a child. The parent door is then
        placed on the opposite wall, where they come in. Ignored on later
        visits: the room keeps its first layout.
        """
        path = posixpath.normpath(report.cwd)
        layout = self.layouts.get(path)
        if layout is None:
            parent_wall = None if path == "/" else (came_through.opposite if came_through else Wall.S)
            layout = _Layout(parent_wall=parent_wall, door_pos={}, file_slot={})
            self.layouts[path] = layout
            first_visit = True
        else:
            first_visit = False

        doors: list[Door] = []
        parent = parent_path(path)
        if parent is not None:
            doors.append(Door("..", parent, wall_centre(layout.parent_wall), layout.parent_wall))

        if report.entries is None:
            # A dark room: the listing could not be read. Only the way back is known.
            return Room(path, True, doors, [], sorted(layout.scorch), None, [], [], [], layout.parent_wall)

        visible = [e for e in report.entries if not e.hidden]
        hidden = sorted(e.name for e in report.entries if e.hidden)
        dirs = door_order(path, [e.name for e in visible if e.type == "dir"])
        files = file_order(path, [e for e in visible if e.type != "dir"])

        # Doors: placed once; later visits keep them, and drop vanished ones.
        if first_visit:
            for d in place_doors(path, dirs[: config.DOOR_CAP], layout.parent_wall):
                layout.door_pos[d.name] = (d.pos, d.wall)
        for name in dirs:
            if name in layout.door_pos:
                pos, wall = layout.door_pos[name]
                target = child_path(path, name)
                doors.append(Door(name, target, pos, wall, sealed_reason(target)))
        unshown = [n for n in dirs if n not in layout.door_pos]

        # Files: keep known slots, scorch vanished ones, new files take free slots.
        present = {e.name for e in files}
        for name, slot in list(layout.file_slot.items()):
            if name not in present:
                layout.scorch[slot] = name
                del layout.file_slot[name]
        # A file that comes back (a restore, a repair) reclaims its old slot.
        for slot, name in list(layout.scorch.items()):
            if name in present:
                layout.file_slot[name] = slot
                del layout.scorch[slot]
        taken = set(layout.file_slot.values()) | set(layout.scorch)
        free = [s for s in FILE_SLOTS if s not in taken]
        for e in files:
            if e.name not in layout.file_slot and free:
                layout.file_slot[e.name] = free.pop(0)

        vault_names = set(config.VAULT_FILES) if path == config.VAULT_DIR else set()
        things = [
            Thing(e.name, layout.file_slot[e.name], glyph_for(path, e), e.name in vault_names)
            for e in files if e.name in layout.file_slot
        ]
        chest_items = [e.name for e in files if e.name not in layout.file_slot]

        return Room(
            path=path,
            dark=False,
            doors=doors,
            things=things,
            scorch=sorted(layout.scorch),
            chest=CHEST_POS if chest_items else None,
            chest_items=chest_items,
            unshown_doors=unshown,
            hidden=hidden,
            entry_wall=layout.parent_wall,
        )


# ---------------------------------------------------------------- monsters

# Interior cells reserved for monsters, away from file slots and walls.
MONSTER_SLOTS: tuple[Pos, ...] = tuple(
    (x, y) for y in (2, 5, 8) for x in (6, 18, 30, 42, 54)
)


def monsters_in(room: Room, procs: tuple[Proc, ...] | None, agent_pids: set[int] | None = None) -> list[Monster]:
    """Processes standing in this room: working directory == room path.

    procs None (process table unreadable) -> no monsters drawn ("invisible").
    agent_pids, when given, limits the result to processes the engine started,
    so the world's own processes are never drawn as enemies.
    """
    if procs is None:
        return []
    inside = [
        p for p in procs
        if not p.is_plumbing and p.cwd is not None
        and posixpath.normpath(p.cwd) == room.path
        and (agent_pids is None or p.pid in agent_pids)
    ]
    inside.sort(key=lambda p: p.pid)
    return [Monster(p.pid, p.comm, MONSTER_SLOTS[i % len(MONSTER_SLOTS)]) for i, p in enumerate(inside)]


# ---------------------------------------------------------------- threats on the move


def doors_toward(room: Room, rooms: set[str]) -> set[str]:
    """Names of this room's doors that lead toward any of `rooms`
    (door alerts: the player can see which way danger lies)."""
    out = set()
    here = room.path
    for d in room.doors:
        for r in rooms:
            if d.name == "..":
                inside_here = r == here or here == "/" or r.startswith(here + "/")
                if not inside_here:
                    out.add(d.name)
            elif r == d.target or r.startswith(d.target + "/"):
                out.add(d.name)
    return out


def threat_goal(room: Room, target_file: str | None) -> Pos | None:
    """Where a threat in this room is heading: beside its target file when it
    stands in the vault, otherwise just inside the door that leads to the vault."""
    if room.is_vault and target_file:
        thing = next((t for t in room.things if t.name == target_file), None)
        if thing is not None:
            return (thing.pos[0] - 1, thing.pos[1])
    toward = doors_toward(room, {config.VAULT_DIR})
    door = next((d for d in room.doors if d.name in toward), None)
    if door is None:
        return None
    dx, dy = door.wall.inward
    return (door.pos[0] + dx, door.pos[1] + dy)


def telegraph(start: Pos, goal: Pos | None, progress: float) -> Pos:
    """A threat's position `progress` (0..1) of the way from start to goal."""
    if goal is None:
        return start
    p = max(0.0, min(1.0, progress))
    x = round(start[0] + (goal[0] - start[0]) * p)
    y = round(start[1] + (goal[1] - start[1]) * p)
    return (min(max(x, 1), LAST_X - 1), min(max(y, 1), LAST_Y - 1))
