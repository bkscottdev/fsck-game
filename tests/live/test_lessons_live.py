"""Lesson 1 played through the screen against the real world. Run on the game Sprite:

    scripts/test-live.sh -k lessons_live
"""

import pytest

from fsck import config, provision
from fsck.challenge import make_from_cache
from fsck.controller import connect
from fsck.render import FsckApp
from tests.live.test_commands import type_command
from tests.live.test_screen import term_text, until

pytestmark = pytest.mark.live


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROGRESS_FILE", tmp_path / "progress.json")
    settings = config.load_settings()
    return FsckApp(lambda: connect(settings), make_challenge=lambda c: make_from_cache(lambda: c.backend),
                   challenges_need_controller=True)


async def step_is(pilot, app, n, timeout=30):
    await until(pilot, lambda: app.engine and app.engine.lesson and app.engine.lesson_step == n, timeout)


async def test_lesson_one_from_first_step_to_round_one(app):
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await step_is(pilot, app, 0)
            assert app.engine.state.spells == []
            await type_command(pilot, app, "ls -a")                     # not learned yet
            assert any("You have not learned 'ls'" in l for l in term_text(app))

            await type_command(pilot, app, "cd /etc")                   # step 1: reach the vault
            await step_is(pilot, app, 1)
            await type_command(pilot, app, "ls")
            await step_is(pilot, app, 2)
            await type_command(pilot, app, "man ls")
            assert any(l.startswith("ls - list a room") for l in term_text(app))
            await step_is(pilot, app, 3)
            await until(pilot, lambda: app.engine.practice and app.engine.practice.pids, 30)
            pid = app.engine.practice.pids["THREAT_1"]
            await type_command(pilot, app, "ls -a")
            assert ".practice-note" in term_text(app)
            await step_is(pilot, app, 4)
            await type_command(pilot, app, "cat .practice-note")
            assert str(pid) in term_text(app)
            await step_is(pilot, app, 5)
            await type_command(pilot, app, "ps aux")
            await step_is(pilot, app, 6)
            await type_command(pilot, app, f"kill {pid}")
            await step_is(pilot, app, 7, 30)
            await type_command(pilot, app, "chown root:root fstab")
            await step_is(pilot, app, 8)
            await type_command(pilot, app, "chmod 644 fstab")
            await until(pilot, lambda: app.engine.lesson is None, 30)
            assert app.engine.state.lessons_done == [1]
            assert set(app.engine.state.spells) == {"ls", "pwd", "man", "ls -a", "cat", "ps", "kill",
                                                    "chown", "ls -l", "chmod"}
            assert any(l.startswith("New spell: chmod") for l in term_text(app))
            try:
                await until(pilot, lambda: any("Round 1 of 10" in l for l in term_text(app)), 30)
            except AssertionError:
                raise AssertionError("terminal ended with: " + " || ".join(term_text(app)[-8:]))
    finally:
        controller, client = connect(config.load_settings())
        await controller.backend.exec(provision.restore_vault_script(), timeout=30)
        await client.aclose()
