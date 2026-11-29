"""Adventure mode against the real world. Run on the game Sprite:

    scripts/test-live.sh -k adventure_live
"""

import pytest

from fsck import adventure, config
from fsck.adventure import catalog, prove, write_quest
from fsck.controller import connect
from fsck.render import FsckApp
from tests.live.test_commands import type_command
from tests.live.test_screen import term_text, until

pytestmark = pytest.mark.live


async def test_every_hand_written_quest_is_proven_on_the_world():
    controller, client = connect(config.load_settings())
    try:
        await controller.wake()
        for q in catalog():
            assert await prove(controller.backend, q) == [], q.title
    finally:
        await client.aclose()


async def test_the_model_writes_a_quest_that_proves():
    settings = config.load_settings()
    controller, client = connect(settings)
    try:
        await controller.wake()
        # The model does not always succeed (measured: 5 of 8); the game then
        # uses a hand-written quest. What must hold: what it returns is proven.
        made = []
        for skill in ("find the most common item with sort | uniq -c", "unpack an archive with tar -xzf",
                      "count with wc -l and pipes"):
            try:
                made.append(await write_quest(settings, skill, [], example=catalog("init")[0],
                                              prover=lambda q: prove(controller.backend, q)))
            except Exception:
                continue
        assert made, "the model wrote no quest that passed its test run in 3 tries"
        for q in made:
            assert await prove(controller.backend, q) == [], (q.title, q.setup, q.check, q.solution)
    finally:
        await client.aclose()


async def test_play_a_quest_by_typing_its_solution(tmp_path, monkeypatch):
    monkeypatch.setattr(adventure, "STATE_FILE", tmp_path / "adventure.json")
    monkeypatch.setattr(adventure, "QUEST_LOG", tmp_path / "quest-log")
    monkeypatch.setattr(config, "MAX_DEPTH", adventure.ADVENTURE_DEPTH)
    settings = config.load_settings()
    app = FsckApp(lambda: connect(settings), adventure=True, adventure_settings=None)   # hand-written quests
    async with app.run_test(size=(120, 40)) as pilot:
        try:
            await until(pilot, lambda: app.adventure and app.adventure.current, 90)
        except AssertionError:
            raise AssertionError(f"no quest started; screens {app.screen_stack}; terminal: "
                                 + " || ".join(term_text(app)[-12:]))
        assert app.adventure.state.coins == 0                                  # a fresh save file
        assert app.room.path == adventure.HOME
        p = app.adventure.current
        await type_command(pilot, app, "start")                                  # says so, and where to go
        await until(pilot, lambda: any("The quest has begun. Go to its folder" in l for l in term_text(app)), 15)
        await type_command(pilot, app, f"cd {p.folder}")
        await until(pilot, lambda: app.room.path == p.folder)
        await type_command(pilot, app, "whoami")
        assert "adventurer" in term_text(app)
        await type_command(pilot, app, "sudo ls")
        assert any(l.startswith("refused:") for l in term_text(app))
        await type_command(pilot, app, "echo wrong > guess.txt")                 # an attempt that misses
        await until(pilot, lambda: any("Not quite" in l for l in term_text(app)), 15)
        assert list((tmp_path / "quest-log").glob("*.json"))                     # the quest was logged
        for line in p.quest.solution.splitlines():
            if line.strip():
                await type_command(pilot, app, line.strip())
        try:
            await until(pilot, lambda: app.adventure.state.coins == p.quest.reward, 30)
        except AssertionError:
            raise AssertionError(f"quest {p.quest.title!r} not completed; terminal ended: "
                                 + " || ".join(term_text(app)[-12:]))
        assert any(l.startswith(f"+{p.quest.reward} coins") for l in term_text(app))
        await pilot.press("slash", *"menu", "enter")                           # back to the start menu
        await pilot.pause(0.5)
    assert app.return_value == "menu"


async def test_the_model_designs_a_lesson_that_passes_its_test_run():
    from fsck.adventure import commands_in, learner_profile, AdventureState, write_lesson
    settings = config.load_settings()
    controller, client = connect(settings)
    try:
        await controller.wake()
        made = 0
        for q in catalog()[:3]:
            covers = commands_in(q.solution)
            try:
                lesson = await write_lesson(settings, q, covers, learner_profile(AdventureState()), controller.backend)
            except Exception:
                continue
            made += 1
            taught = set()
            for u in lesson.units:
                taught |= set(commands_in(u.solution)) | set(commands_in(u.demo))
            assert set(covers) <= taught, (q.title, covers, taught)
        assert made, "the model designed no lesson that passed its test run for 3 quests"
    finally:
        await client.aclose()


async def test_take_the_lesson_then_the_quest(tmp_path, monkeypatch):
    monkeypatch.setattr(adventure, "STATE_FILE", tmp_path / "adventure.json")
    monkeypatch.setattr(adventure, "QUEST_LOG", tmp_path / "quest-log")
    monkeypatch.setattr(config, "MAX_DEPTH", adventure.ADVENTURE_DEPTH)
    settings = config.load_settings()
    app = FsckApp(lambda: connect(settings), adventure=True, adventure_settings=None)   # plain lessons
    async with app.run_test(size=(120, 40)) as pilot:
        await until(pilot, lambda: app.adventure and app.adventure.current, 90)
        await until(pilot, lambda: any("Type lesson" in l for l in term_text(app)), 20)
        p = app.adventure.current
        await type_command(pilot, app, "lesson")
        lesson = await app.adventure._lesson_task
        for i, unit in enumerate(lesson.units, 1):
            await until(pilot, lambda: app.adventure.unit_at == (i, len(lesson.units)), 30)
            assert any(l.startswith("Init shows you:") for l in term_text(app))
            folder = f"{adventure.PRACTICE_ROOT}/{adventure.slug_of(p.quest.title)}/unit-{i}"
            await until(pilot, lambda: app.room.path == folder, 15)        # Init moved the player there
            await type_command(pilot, app, unit.solution.splitlines()[0])
        await until(pilot, lambda: app.adventure.unit_at is None, 30)
        assert set(app.adventure.state.practiced) >= {u.teaches[0] for u in lesson.units}
        await type_command(pilot, app, "ls")                                # still in the last unit's folder
        await until(pilot, lambda: any("but this task's files are in" in l for l in term_text(app)), 15)
        await type_command(pilot, app, f"cd {p.folder}")
        for line in p.quest.solution.splitlines():
            if line.strip():
                await type_command(pilot, app, line.strip())
        await until(pilot, lambda: app.adventure.state.coins == p.quest.reward, 30)
