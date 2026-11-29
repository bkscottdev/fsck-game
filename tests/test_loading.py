"""The loading screen holds everything until the world answers. Runs locally
against the pretend world (this tests the app's own start-up order)."""

import asyncio

from fsck.controller import Controller
from fsck.render import FsckApp, WaitScreen
from tests.fakes import FakeBackend, fixture


def make_app(silent_reads: int):
    backend = FakeBackend(report=fixture("report_root.json"), alive=False)
    calls = {"n": 0}

    original = backend.exec

    async def exec_(script, **kw):
        calls["n"] += 1
        if calls["n"] > silent_reads:
            backend.alive = True
        return await original(script, **kw)

    backend.exec = exec_

    async def rebuild():
        pass

    app = FsckApp(lambda: (Controller(backend=backend, rebuild=rebuild), None))
    return app, backend


async def test_nothing_runs_until_the_world_answers():
    app, backend = make_app(silent_reads=3)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.05)
        assert isinstance(app.screen, WaitScreen)
        await pilot.press("d", "slash")                 # keys do nothing while loading
        assert not app.command_mode and app.room is None
        for _ in range(100):
            if app.room is not None and app.blocking is None:
                break
            await pilot.pause(0.1)
        assert app.room is not None and not isinstance(app.screen, WaitScreen)
        x, y = app.player
        await pilot.press("d")
        assert app.player == (x + 1, y)                 # input works once loaded
        assert app.controller.heartbeat.misses == 0     # waking misses are forgiven


async def test_crash_blocks_input_until_the_world_is_restored():
    app, backend = make_app(silent_reads=0)
    async with app.run_test(size=(80, 24)) as pilot:
        for _ in range(50):
            if app.room is not None and app.blocking is None:
                break
            await pilot.pause(0.1)
        app._on_event("crash", "The world crashed: sudo stopped working. Restoring it…")
        await pilot.pause(0.05)
        assert isinstance(app.screen, WaitScreen) and "sudo stopped working" in app.blocking.explain
        x, y = app.player
        await pilot.press("d", "slash")
        assert app.player == (x, y) and not app.command_mode     # nothing moves while restoring
        app._on_event("restored", "The world is back. Lives left: 2.")
        await pilot.pause(0.05)
        assert isinstance(app.screen, WaitScreen) and app.blocking.ready    # stays up to be read
        waiting = asyncio.create_task(app._wait_for_continue())
        await pilot.press("d")
        assert app.player == (x, y) and not waiting.done()
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert waiting.done()                                             # the run carries on
        assert app.blocking is None and not isinstance(app.screen, WaitScreen)
        await pilot.press("d")
        assert app.player == (x + 1, y)


async def test_up_and_down_walk_the_command_history_like_bash():
    app, backend = make_app(silent_reads=0)
    async with app.run_test(size=(80, 24)) as pilot:
        for _ in range(50):
            if app.room is not None and app.blocking is None:
                break
            await pilot.pause(0.1)
        for cmd in ("pwd", "id"):
            await pilot.press("slash", *cmd, "enter")
            await pilot.pause(0.1)
        await pilot.press("slash")
        box = app.query_one("#command")
        await pilot.press("up")
        assert box.value == "id"          # newest first
        await pilot.press("up")
        assert box.value == "pwd"
        await pilot.press("up")
        assert box.value == "pwd"         # stops at the oldest
        await pilot.press("down")
        assert box.value == "id"
        await pilot.press("down")
        assert box.value == ""            # back to an empty line


async def test_ctrl_b_and_the_menu_command_go_back_to_the_menu():
    from fsck.render import BACK_TO_MENU
    for keys in (("ctrl+b",), ("slash", "ctrl+b"), ("slash", *"menu", "enter")):
        app, _ = make_app(silent_reads=0)
        async with app.run_test(size=(80, 24)) as pilot:
            for _ in range(50):
                if app.room is not None and app.blocking is None:
                    break
                await pilot.pause(0.1)
            await pilot.press(*keys)
            await pilot.pause(0.2)
        assert app.return_value == BACK_TO_MENU, keys
