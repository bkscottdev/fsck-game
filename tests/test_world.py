"""World model tests, using real reporter output saved from the world Sprite."""

import dataclasses

import pytest

from fsck import config
from fsck.protocol import Entry, Proc, parse_report
from fsck.world import (
    CHEST_POS, COLS, FILE_SLOTS, LAST_X, LAST_Y, ROWS, Atlas, Glyph, Wall,
    depth, monsters_in, parent_path, sealed_reason,
)
from tests.fakes import fixture


def report(name):
    return parse_report(fixture(f"report_{name}.json"))


def entry(name, type="file", hidden=None, exec=False):
    return Entry(name=name, type=type, link=False, exec=exec,
                 hidden=name.startswith(".") if hidden is None else hidden,
                 perms="rw-r--r--", owner="root", group="root", uid=0, gid=0, size=1)


def synthetic(cwd, entries):
    return dataclasses.replace(report("etc"), cwd=cwd, entries=tuple(entries))


# ---------------------------------------------------------------- paths

@pytest.mark.parametrize("path, d", [("/", 0), ("/etc", 1), ("/usr/lib/x86_64-linux-gnu", 3), ("/etc/", 1)])
def test_depth(path, d):
    assert depth(path) == d


def test_parent_of_root_is_none():
    assert parent_path("/") is None and parent_path("/etc/ssh") == "/etc"


@pytest.mark.parametrize("path, sealed", [
    ("/proc", True), ("/proc/1", True), ("/sys", True), ("/dev", True),
    ("/devices", False), ("/etc", False), ("/a/b/c/d", False), ("/a/b/c/d/e", True),
])
def test_sealed(path, sealed):
    assert (sealed_reason(path) is not None) == sealed


# ---------------------------------------------------------------- the real root

def test_root_room_from_real_world():
    room = Atlas().enter(report("root"))
    assert room.path == "/" and not room.dark and room.entry_wall is None
    assert all(d.name != ".." for d in room.doors)              # no parent at /
    assert len(room.doors) == config.DOOR_CAP                   # 18 dirs, capped
    assert len(room.doors) + len(room.unshown_doors) == sum(
        1 for e in report("root").entries if e.type == "dir" and not e.hidden)
    drawn = {d.name for d in room.doors}
    assert "etc" in drawn                                        # the way to the vault always drawn
    assert not drawn & {"dev", "proc", "sys"}                    # sealed doors lose their spot first
    assert room.unshown_doors[-3:] == ["dev", "proc", "sys"]
    assert {d.wall for d in room.doors} == set(Wall)            # all four walls used at /


def test_kernel_directories_are_sealed_doors():
    rep = synthetic("/", [entry("dev", "dir"), entry("etc", "dir"), entry("proc", "dir"), entry("sys", "dir")])
    doors = {d.name: d for d in Atlas().enter(rep).doors}
    assert doors["proc"].sealed and doors["proc"].glyph == Glyph.SEALED
    assert doors["dev"].sealed and doors["sys"].sealed
    assert doors["etc"].sealed is None and doors["etc"].glyph == Glyph.DOOR


def test_doors_sit_on_walls_away_from_corners_and_never_overlap():
    room = Atlas().enter(report("root"))
    positions = [d.pos for d in room.doors]
    assert len(set(positions)) == len(positions)
    for x, y in positions:
        assert x in (0, LAST_X) or y in (0, LAST_Y)
        assert 3 <= x <= LAST_X - 3 or 3 <= y <= LAST_Y - 3


# ---------------------------------------------------------------- the vault

def test_vault_room_from_real_world():
    room = Atlas().enter(report("etc"), came_through=Wall.E)
    assert room.is_vault
    vault = [t for t in room.things if t.vault]
    assert sorted(t.name for t in vault) == sorted(config.VAULT_FILES)
    assert vault == room.things[: len(vault)]                    # vault files take the first slots
    assert len(room.things) == config.FILE_CAP
    assert room.chest == CHEST_POS and room.chest_items          # /etc has far more than 12 files
    assert all(t.glyph in (Glyph.CONFIG, Glyph.EXEC) for t in room.things)
    assert all(not name.startswith(".") or name in room.hidden for name in room.hidden)
    assert ".pwd.lock" in room.hidden
    assert all(t.name != ".pwd.lock" for t in room.things)


def test_parent_door_is_on_the_wall_the_player_came_in_through():
    # Walked east through a door on the east wall -> arrive through the west wall.
    room = Atlas().enter(report("etc"), came_through=Wall.E)
    parent = room.door_to("/")
    assert parent.name == ".." and parent.wall is Wall.W and parent.pos == (0, ROWS // 2)
    assert all(d.wall is not Wall.W for d in room.doors if d.name != "..")
    assert room.spawn(parent) == (1, ROWS // 2)


def test_layout_is_stable_on_return_even_from_another_direction():
    atlas = Atlas()
    first = atlas.enter(report("etc"), came_through=Wall.E)
    again = atlas.enter(report("etc"), came_through=Wall.N)
    assert [(d.name, d.pos) for d in first.doors] == [(d.name, d.pos) for d in again.doors]
    assert [(t.name, t.pos) for t in first.things] == [(t.name, t.pos) for t in again.things]


# ---------------------------------------------------------------- damage

def test_vanished_file_leaves_a_scorch_mark_and_new_file_takes_a_free_slot():
    atlas = Atlas()
    files = [entry("a.txt"), entry("b.txt"), entry("c.txt")]
    before = atlas.enter(synthetic("/srv", files))
    b_pos = before.thing_at(FILE_SLOTS[1]).name == "b.txt" and FILE_SLOTS[1]

    after = atlas.enter(synthetic("/srv", [files[0], files[2], entry("d.txt")]))
    assert after.scorch == [b_pos]
    assert {t.name: t.pos for t in after.things} == {
        "a.txt": FILE_SLOTS[0], "c.txt": FILE_SLOTS[2], "d.txt": FILE_SLOTS[3]}


def test_file_restored_to_its_old_slot_clears_the_scorch():
    atlas = Atlas()
    atlas.enter(synthetic("/srv", [entry("a.txt"), entry("b.txt")]))
    atlas.enter(synthetic("/srv", [entry("a.txt")]))
    back = atlas.enter(synthetic("/srv", [entry("a.txt"), entry("b.txt")]))
    assert back.scorch == []
    assert back.thing_at(FILE_SLOTS[1]).name == "b.txt"


def test_new_file_does_not_take_a_scorched_slot():
    atlas = Atlas()
    atlas.enter(synthetic("/srv", [entry("a.txt"), entry("b.txt")]))
    after = atlas.enter(synthetic("/srv", [entry("a.txt"), entry("z.txt")]))
    assert after.scorch == [FILE_SLOTS[1]]
    assert after.thing_at(FILE_SLOTS[2]).name == "z.txt"


def test_unreadable_listing_is_a_dark_room_with_only_the_way_back():
    rep = dataclasses.replace(report("etc"), entries=None)
    room = Atlas().enter(rep, came_through=Wall.N)
    assert room.dark and room.things == [] and [d.name for d in room.doors] == [".."]


def test_truncated_huge_directory_still_respects_caps():
    room = Atlas().enter(report("usr_bin"))
    assert len(room.things) == config.FILE_CAP and len(room.chest_items) > 400
    assert all(t.glyph == Glyph.EXEC for t in room.things if t.name in ("bash", "ls"))


# ---------------------------------------------------------------- movement

def test_walls_block_except_at_doors():
    room = Atlas().enter(report("etc"), came_through=Wall.E)
    parent = room.door_to("/")
    plain_wall = next((LAST_X, y) for y in range(1, LAST_Y) if room.door_at((LAST_X, y)) is None)
    assert room.blocked((0, 1)) and room.blocked(plain_wall) and room.blocked((-1, 5))
    assert not room.blocked(parent.pos)
    assert not room.blocked((COLS // 2, ROWS // 2))


# ---------------------------------------------------------------- monsters

def proc(pid, comm, cwd, tree="fsck-launcher"):
    args = f"/bin/bash /opt/fsck/bin/{comm} 9c1e" if tree == "fsck-launcher" else comm
    return Proc(pid=pid, ppid=1, comm=comm, state="S", uid=0, cwd=cwd, tree=tree, args=args)


def test_monsters_are_processes_in_this_room_only():
    room = Atlas().enter(report("etc"), came_through=Wall.E)
    procs = (proc(40, "sleep", "/etc"), proc(41, "bash", "/tmp"), proc(42, "shred", "/etc"),
             proc(43, "sudo", "/etc", tree="sudo"))
    ms = monsters_in(room, procs)
    assert [(m.pid, m.glyph) for m in ms] == [(40, "S"), (42, "S")]   # plumbing (43) and /tmp (41) excluded
    assert len({m.pos for m in ms}) == 2
    assert not {m.pos for m in ms} & set(FILE_SLOTS)


def test_monsters_limited_to_agent_pids_and_invisible_without_process_table():
    room = Atlas().enter(report("etc"), came_through=Wall.E)
    procs = (proc(40, "sleep", "/etc"), proc(42, "shred", "/etc"))
    assert [m.pid for m in monsters_in(room, procs, agent_pids={42})] == [42]
    assert monsters_in(room, None) == []


def test_door_to_the_vault_is_drawn_even_late_in_the_alphabet():
    names = [f"a{i}" for i in range(20)] + ["etc"]
    room = Atlas().enter(synthetic("/", [entry(n, "dir") for n in names]))
    assert "etc" in {d.name for d in room.doors}


def test_fixed_spots_are_inside_the_room_and_never_overlap():
    from fsck.world import MONSTER_SLOTS, wall_centre
    spots = list(FILE_SLOTS) + list(MONSTER_SLOTS) + [CHEST_POS]
    assert len(set(spots)) == len(spots)
    for x, y in spots:
        assert 0 < x < LAST_X and 0 < y < LAST_Y
    # Arriving through a centred parent door must not land on anything.
    for wall in Wall:
        dx, dy = wall.inward
        cx, cy = wall_centre(wall)
        assert (cx + dx, cy + dy) not in spots


# ---------------------------------------------------------------- telegraph and door alerts

from fsck.world import doors_toward, telegraph, threat_goal


def test_doors_point_toward_threat_rooms():
    root = Atlas().enter(report("root"))
    assert doors_toward(root, {"/etc"}) == {"etc"}
    assert doors_toward(root, {"/var/tmp/fsck/den"}) == set()        # var is not drawn at / (ls / cd)
    etc = Atlas().enter(report("etc"), came_through=Wall.E)
    assert doors_toward(etc, {"/srv"}) == {".."}                    # danger is back up the tree
    assert doors_toward(etc, {"/etc"}) == set()                     # already here


def test_threat_walks_toward_its_file_in_the_vault():
    etc = Atlas().enter(report("etc"), came_through=Wall.E)
    fstab = next(t for t in etc.things if t.name == "fstab")
    goal = threat_goal(etc, "fstab")
    assert goal == (fstab.pos[0] - 1, fstab.pos[1])
    start = (6, 2)
    assert telegraph(start, goal, 0) == start and telegraph(start, goal, 1) == goal
    mid = telegraph(start, goal, 0.5)
    assert min(start[0], goal[0]) <= mid[0] <= max(start[0], goal[0])


def test_threat_outside_the_vault_heads_for_the_door_toward_it():
    root = Atlas().enter(report("root"))
    etc_door = root.door_to("/etc")
    dx, dy = etc_door.wall.inward
    assert threat_goal(root, "fstab") == (etc_door.pos[0] + dx, etc_door.pos[1] + dy)
