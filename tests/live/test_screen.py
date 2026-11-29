"""The real screen against the real world, driven by Textual's test pilot
(a driver that presses keys and reads the app's state). Run on the game Sprite:

    scripts/test-live.sh -k screen
"""

import asyncio

import pytest

from fsck import config
from fsck.controller import connect
from fsck.render import FsckApp
from fsck.world import Wall

pytestmark = pytest.mark.live

KEY_TOWARD = {Wall.N: "w", Wall.S: "s", Wall.E: "d", Wall.W: "a"}


def term_text(app) -> list[str]:
    return [line.plain for line in app.terminal.lines]


async def until(pilot, check, timeout=15.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting for the screen")
        await pilot.pause(0.1)


@pytest.fixture
def app():
    settings = config.load_settings()
    return FsckApp(lambda: connect(settings))


async def walk_through(pilot, app, door):
    """Stand just inside `door`, then step into it."""
    dx, dy = door.wall.inward
    app.player = (door.pos[0] + dx, door.pos[1] + dy)
    await pilot.press(KEY_TOWARD[door.wall])


async def test_starts_at_root_and_fits_80x24(app):
    async with app.run_test(size=(config.TERMINAL_COLS, config.TERMINAL_ROWS)) as pilot:
        await until(pilot, lambda: app.room is not None)
        assert app.room.path == "/"
        room = app.query_one("#room")
        assert (room.size.width, room.size.height) == (config.GRID_COLS, config.GRID_ROWS)
        assert app.query_one("#panel").outer_size.width == config.PANEL_COLS
        term = app.query_one("#terminal")
        assert (term.size.width, term.size.height) == (config.TERMINAL_COLS, config.TERMINAL_PANE_ROWS)


async def test_wasd_moves_arrows_do_not_and_walls_block(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        x, y = app.player
        for key, expected in (("d", (x + 1, y)), ("s", (x + 1, y + 1)), ("a", (x, y + 1)), ("w", (x, y)),
                              ("right", (x, y)), ("l", (x, y)), ("up", (x, y)), ("k", (x, y))):
            await pilot.press(key)
            assert app.player == expected, key
        plain = next((1, yy) for yy in range(1, config.GRID_ROWS - 1) if app.room.door_at((0, yy)) is None)
        app.player = plain                       # next to the west wall, not a door
        await pilot.press("a")
        assert app.player == plain


async def test_walk_into_vault_and_back(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        door = app.room.door_to("/etc")
        await walk_through(pilot, app, door)
        await until(pilot, lambda: app.room.path == "/etc")
        assert app.room.is_vault
        assert app.room.entry_wall is door.wall.opposite         # came in through the facing wall
        assert app.shell.history[-1].command == "cd etc"         # the real command, logged

        back = app.room.door_to("/")
        await walk_through(pilot, app, back)
        await until(pilot, lambda: app.room.path == "/")
        dx, dy = door.wall.inward
        assert app.player == (door.pos[0] + dx, door.pos[1] + dy)  # standing by the etc door


async def test_stepping_on_a_vault_file_previews_it(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        await walk_through(pilot, app, app.room.door_to("/etc"))
        await until(pilot, lambda: app.room.path == "/etc")
        passwd = next(t for t in app.room.things if t.name == "passwd")
        app.player = (passwd.pos[0] - 1, passwd.pos[1])
        await pilot.press("d")
        await until(pilot, lambda: "$ cat passwd" in term_text(app))
        assert any(line.startswith("root:x:0:0") for line in term_text(app))
        assert app.shell.history[-1].command == "cat passwd"


async def test_typed_cd_reaches_a_room_with_no_drawn_door(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        assert "usr" in app.room.unshown_doors
        await pilot.press("slash")
        assert app.command_mode
        await pilot.press(*"cd usr", "enter")
        await until(pilot, lambda: app.room.path == "/usr")
        await pilot.press("escape")
        assert not app.command_mode
        await pilot.press("slash", *"cd /proc", "enter")
        await pilot.pause(0.5)
        assert app.room.path == "/usr" and any("refused: /proc is sealed" in l for l in term_text(app))


async def test_q_does_not_quit_but_ctrl_q_does(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        await pilot.press("q")
        await pilot.pause(0.2)
        assert app.is_running
        await pilot.press("ctrl+q")
        await pilot.pause(0.2)
        assert not app.is_running


async def test_wide_terminal_puts_a_tall_output_pane_on_the_right(app):
    async with app.run_test(size=(140, 40)) as pilot:
        await until(pilot, lambda: app.room is not None)
        await pilot.pause(0.2)
        term, room = app.query_one("#terminal"), app.query_one("#room")
        assert app.query_one("#body").has_class("wide")
        assert term.region.x >= room.region.right and term.size.height >= 35


async def test_reading_old_output_is_not_interrupted(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.room is not None)
        await pilot.press("slash", *"ls /usr/bin", "enter")
        await until(pilot, lambda: len(app.terminal.lines) > 50)
        await pilot.press("up", "up", "up")
        before = app.terminal.visible()
        await pilot.press("slash", *"ls", "enter")
        await until(pilot, lambda: app.terminal.unseen > 0)
        assert app.terminal.visible() == before and "new line" in app.terminal.notice()
        await pilot.press("end")
        assert app.terminal.offset == 0
