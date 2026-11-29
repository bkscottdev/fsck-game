"""Play real rounds through the screen, as a player would. Run on the game Sprite:

    scripts/test-live.sh -k play_live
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
    monkeypatch.setattr(config, "INTERMISSION_S", 0.0)
    settings = config.load_settings()
    return FsckApp(lambda: connect(settings), make_challenge=lambda c: make_from_cache(lambda: c.backend, seed=1),
                   challenges_need_controller=True, lessons=False)


async def wait_for_threats(pilot, app):
    await until(pilot, lambda: app.engine and app.engine.challenge and getattr(app.engine.challenge, "pids", None), 60)
    await until(pilot, lambda: app.report and any(p.pid == app.engine.challenge.pids["THREAT_1"]
                                                  for p in (app.report.procs or ())), 20)


async def test_round_one_is_won_by_reading_the_clue_and_killing_in_the_room(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_threats(pilot, app)
        pid = app.engine.challenge.pids["THREAT_1"]
        await until(pilot, lambda: any(l.startswith("Init: ") for l in term_text(app)), 30)   # Init's opening hint
        assert "/etc" in app._threat_rooms()
        assert "1 threat" in str(app._status()) and "/etc" not in str(app._status()).split("⚠")[-1]
        assert app.alert_doors() == set()                                      # no door points the way

        await type_command(pilot, app, f"kill {pid}")                            # from / : refused
        assert any("not in this room" in l for l in term_text(app))
        await type_command(pilot, app, "cd /etc")
        await until(pilot, lambda: app.room.path == "/etc")
        await until(pilot, lambda: any(m.pid == pid and m.glyph == "C" for m in app.monsters))   # corruptor
        await type_command(pilot, app, "cat .corruptor")
        assert str(pid) in term_text(app)
        await type_command(pilot, app, f"kill {pid}")
        await until(pilot, lambda: any("the vault held" in l for l in term_text(app)), 60)
        assert app.engine.state.rounds_cleared == 1 and app.engine.state.round == 2


async def test_round_one_is_lost_if_nobody_acts(app, monkeypatch):
    import dataclasses
    short = (dataclasses.replace(config.DIFFICULTY[0], time_limit_s=10),) + config.DIFFICULTY[1:]
    monkeypatch.setattr(config, "DIFFICULTY", short)     # a 10 s round, so the test does not wait 3 minutes
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_threats(pilot, app)
        await until(pilot, lambda: app.engine.state.round == 2 or app.engine.state.lost_since_crash, 120)
        assert app.engine.state.lost_since_crash == ["fstab"]
        assert any(l.startswith("Lost: fstab") for l in term_text(app))
    controller, client = connect(config.load_settings())
    await controller.backend.exec(provision.restore_vault_script(), timeout=30)
    await client.aclose()
