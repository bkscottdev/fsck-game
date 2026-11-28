"""Controller logic against a pretend world. Run locally."""

import pytest

from fsck import config
from fsck.controller import Controller, Heartbeat, Recovery
from fsck.protocol import WorldUnreachable
from tests.fakes import FakeBackend, FakeClock


def make(backend: FakeBackend | None = None, rebuild_after_s: float = 45.0):
    clock = FakeClock()
    backend = backend or FakeBackend()
    backend.clock = clock
    rebuilds = []

    async def rebuild():
        rebuilds.append(clock.now)
        backend.alive = True
        backend.exit_code = 0

    c = Controller(backend=backend, rebuild=rebuild, rebuild_after_s=rebuild_after_s,
                   clock=clock, sleep=clock.sleep)
    return c, backend, rebuilds, clock


# ---------------------------------------------------------------- heartbeat

def test_two_definite_misses_in_a_row_mean_down():
    hb = Heartbeat(misses_for_down=2)
    hb.miss("reporter exit 1", definite=True, now=1)
    assert not hb.down
    hb.miss("reporter exit 1", definite=True, now=2)
    assert hb.down


def test_one_good_read_resets_the_count():
    hb = Heartbeat(misses_for_down=2)
    hb.miss("reporter exit 1", definite=True, now=1)
    hb.beat(now=5.0)
    hb.miss("reporter exit 1", definite=True, now=6)
    assert not hb.down and hb.last_ok == 5.0


def test_silence_is_down_only_after_the_long_limit():
    hb = Heartbeat(unreachable_down_s=30)
    for t in range(0, 30):
        hb.miss("handshake timed out", definite=False, now=100 + t)
    assert not hb.down and hb.unreachable          # 29 s of silence: connection trouble, not a crash
    hb.miss("handshake timed out", definite=False, now=130)
    assert hb.down


# ---------------------------------------------------------------- reading

async def test_good_read_returns_report_and_beats():
    c, backend, _, _ = make()
    report = await c.read("/etc")
    assert report.cwd == "/etc"
    assert c.heartbeat.misses == 0 and c.heartbeat.last_ok is not None
    assert config.REPORTER_PATH in backend.execs[0] and "passwd" in backend.execs[0]


async def test_room_without_vault_does_not_ask_for_it():
    c, backend, _, _ = make()
    await c.read("/", with_vault=False)
    assert "passwd" not in backend.execs[0]


async def test_room_names_are_shell_quoted():
    c, backend, _, _ = make()
    await c.read("/tmp/it's; rm -rf /")
    assert "'/tmp/it'\"'\"'s; rm -rf /'" in backend.execs[0]


@pytest.mark.parametrize("setup, reason", [
    (dict(alive=False), "fake world is down"),
    (dict(exit_code=127), "reporter exit 127"),
    (dict(report="garbage"), "unreadable report"),
])
async def test_failed_read_is_a_miss(setup, reason):
    c, _, _, _ = make(FakeBackend(**setup))
    assert await c.read("/etc") is None
    assert c.heartbeat.misses > 0 and reason in c.heartbeat.last_error


async def test_unreachable_world_is_not_down_until_silent_for_long():
    c, backend, _, clock = make(FakeBackend(alive=False))   # no answer at all
    for _ in range(10):
        await c.read("/etc")
        clock.now += 1
    assert not c.heartbeat.down and c.heartbeat.unreachable
    clock.now += 30
    await c.read("/etc")
    assert c.heartbeat.down


async def test_two_definite_failures_mean_down():
    c, _, _, _ = make(FakeBackend(exit_code=1))              # e.g. the linker is gone
    await c.read("/etc")
    assert not c.heartbeat.down
    await c.read("/etc")
    assert c.heartbeat.down


# ---------------------------------------------------------------- checkpoints

async def test_only_the_last_two_checkpoints_are_kept():
    c, _, _, _ = make()
    for _ in range(4):
        await c.checkpoint()
    assert c.checkpoints == ["v3", "v4"] and c.current_checkpoint == "v4"


# ---------------------------------------------------------------- recovery

async def test_dead_world_is_restored_from_current_checkpoint():
    c, backend, rebuilds, _ = make()
    await c.checkpoint()
    await c.checkpoint()
    backend.alive = False
    assert await c.recover() is Recovery.RESTORED
    assert backend.restores == ["v2"] and rebuilds == []


async def test_failed_restore_falls_back_to_rebuild():
    c, backend, rebuilds, _ = make(FakeBackend(restore_fails=True))
    await c.checkpoint()
    backend.alive = False
    assert await c.recover() is Recovery.REBUILT
    assert len(rebuilds) == 1
    assert c.checkpoints == []   # the old world's checkpoints are gone


async def test_world_still_silent_after_restore_rebuilds_at_the_deadline():
    c, backend, rebuilds, clock = make(FakeBackend(restore_revives=False), rebuild_after_s=45)
    await c.checkpoint()
    backend.alive = False
    start = clock.now
    assert await c.recover() is Recovery.REBUILT
    assert rebuilds and rebuilds[0] - start == pytest.approx(45, abs=1)


async def test_no_checkpoint_means_rebuild():
    c, backend, rebuilds, _ = make()
    backend.alive = False
    assert await c.recover() is Recovery.REBUILT and backend.restores == []


async def test_world_that_never_comes_back_raises():
    c, backend, _, _ = make()

    async def rebuild_that_does_not_help():
        pass

    c.rebuild = rebuild_that_does_not_help
    backend.alive = False
    with pytest.raises(WorldUnreachable, match="even after a rebuild"):
        await c.recover()


@pytest.mark.parametrize("message, cid", [
    ("  ID: v45", "v45"), ("Checkpoint v45 created successfully", "v45"),
    ("Creating checkpoint...", None), ("  sprite checkpoint restore v45", None),
])
def test_checkpoint_id_is_read_from_the_creation_reply(message, cid):
    from fsck.controller import checkpoint_id_in
    assert checkpoint_id_in(message) == cid
