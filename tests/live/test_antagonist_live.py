"""The antagonist through the real model gateway, in the real game. Run on the game Sprite:

    scripts/test-live.sh -k antagonist_live
"""

import pytest

from fsck import config
from fsck.antagonist import make_antagonist
from fsck.challenge import cached
from fsck.controller import connect
from fsck.narrator import Narrator
from fsck.render import FsckApp
from tests.live.test_screen import term_text, until

pytestmark = pytest.mark.live


async def test_a_model_written_round_launches_on_the_world(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROGRESS_FILE", tmp_path / "progress.json")
    monkeypatch.setattr(config, "INTERMISSION_S", 0.0)
    settings = config.load_settings()
    notes = []
    app = FsckApp(lambda: connect(settings),
                  make_challenge=lambda c: make_antagonist(lambda: c.backend, settings, on_note=notes.append),
                  challenges_need_controller=True, lessons=False, narrator=Narrator(settings))
    async with app.run_test(size=(120, 40)) as pilot:
        await until(pilot, lambda: app.engine and app.engine.challenge and getattr(app.engine.challenge, "pids", None), 90)
        ch = app.engine.challenge
        assert notes == [], notes                                   # the model's challenge was used
        assert ch.spec.title not in {s.title for s in cached(1)}
        await until(pilot, lambda: app.report and ch.alive(app.report), 20)
        assert any(l.startswith("agent: ") for l in term_text(app))
        await until(pilot, lambda: app.engine.narrator and app.engine.narrator.memory, 30)   # Init spoke
        assert any(l.startswith("Init: ") for l in term_text(app))
        await ch.cleanup(app.shell)
        # The round opened its target to the agent: put the vault back for the next tests.
        from fsck import provision
        await app.controller.backend.exec(provision.restore_vault_script(), timeout=30)
