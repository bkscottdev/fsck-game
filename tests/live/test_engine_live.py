"""The engine against the real world. Run on the game Sprite:

    scripts/test-live.sh -k engine_live
"""

import pytest

from fsck import config, provision
from fsck.controller import connect
from fsck.engine import Engine, RunState
from fsck.shell import Shell
from fsck.stand_in import DamageRound

pytestmark = pytest.mark.live


async def run_one_round(target: str, state: RunState):
    controller, client = connect(config.load_settings())
    shell = Shell(controller.backend)
    events = []

    async def make(n, diff, st, report):
        return DamageRound(target=target, time_limit_s=2)

    engine = Engine(controller, shell, make, on_event=lambda k, m: events.append((k, m)),
                    progress_path=None, state=state, intermission_s=0)
    try:
        await engine.play_round()
        after = await controller.read(config.VAULT_DIR)
        return engine, events, after, shell
    finally:
        await client.aclose()


async def test_destroyed_vault_file_is_judged_lost():
    engine, events, after, shell = await run_one_round("fstab", RunState())
    try:
        assert engine.state.lost_since_crash == ["fstab"]
        assert not after.vault.file("fstab").exists              # really gone on the world
        assert any(k == "lost" for k, _ in events)
    finally:
        await shell.run(provision.restore_vault_script(), cwd="/", who="engine")


async def test_third_loss_bricks_restores_and_puts_the_vault_back():
    state = RunState(round=4, lost_since_crash=["earlier-1", "earlier-2"])
    engine, events, after, _ = await run_one_round("fstab", state)
    kinds = [k for k, _ in events]
    assert "brick" in kinds, events
    assert kinds.index("brick") < kinds.index("crash") < kinds.index("restored"), events
    assert (engine.state.lives, engine.state.round, engine.state.lost_since_crash) == (2, 4, [])
    assert after is not None                                     # world answers again
    assert all(f.exists for f in after.vault.files)              # pristine vault reinstalled
    assert after.vault.file("fstab").owner == "root"


async def test_passwd_lost_after_fstab_and_group_recovers_with_a_whole_vault():
    """The run from 27 Nov: fstab and group already gone, then passwd is
    shredded. sudo stops working, which is a crash. The round's checkpoint
    still lacks fstab and group, so putting the vault back must not depend on
    them (it once failed with: install: invalid group: 'root')."""
    controller, client = connect(config.load_settings())
    shell = Shell(controller.backend)
    try:
        await shell.run("rm -f /etc/fstab /etc/group", cwd="/", who="engine")
    finally:
        await client.aclose()
    state = RunState(round=3, lost_since_crash=["fstab", "group"], ever_lost=["fstab", "group"])
    engine, events, after, _ = await run_one_round("passwd", state)
    kinds = [k for k, _ in events]
    assert "crash" in kinds and "restored" in kinds, events
    assert not any("could not be put back" in m for _, m in events), events
    assert engine.state.lives == 2 and engine.state.lost_since_crash == []
    assert after is not None and all(f.exists for f in after.vault.files)
    assert all((f.owner, f.group) == ("root", "root") for f in after.vault.files)


async def test_full_game_loads_then_plays_a_round(tmp_path, monkeypatch):
    """What `fsck-game` does: loading screen, first room, then round 1 to the end."""
    from fsck.render import FsckApp, WaitScreen
    from fsck.stand_in import make_stand_in

    monkeypatch.setattr(config, "PROGRESS_FILE", tmp_path / "progress.json")
    settings = config.load_settings()
    app = FsckApp(lambda: connect(settings), make_challenge=make_stand_in(time_limit_s=2), lessons=False)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.05)
        assert isinstance(app.screen, WaitScreen)
        for _ in range(600):
            if app.engine is not None and app.engine.state.round == 2:
                break
            await pilot.pause(0.1)
        assert app.room is not None and app.engine.state.round == 2
        assert app.engine.state.rounds_cleared == 1
        await pilot.press("d")    # still playable
        assert any("Round 1: the vault held." in line.plain for line in app.terminal.lines)
    assert (tmp_path / "progress.json").exists()      # progress went to the test's file, not the real one
