"""Every threat mechanic on the real world. Run on the game Sprite:

    scripts/test-live.sh -k challenge_live
"""

import asyncio
import dataclasses

import pytest

from fsck import config, provision
from fsck.challenge import LaunchedChallenge, cached
from fsck.controller import connect
from fsck.shell import Shell

pytestmark = pytest.mark.live


@pytest.fixture
async def world():
    controller, client = connect(config.load_settings())
    await controller.wake()
    yield controller
    # Put the vault back whatever a test did to it.
    await controller.backend.exec(provision.restore_vault_script(), timeout=30)
    await client.aclose()


async def root(world, script):
    r = await world.backend.exec(script, timeout=20)
    return r.stdout.strip()


async def fingerprint(world, name):
    return await root(world, f"sha256sum /etc/{name} 2>/dev/null | cut -c1-16 || echo gone")


async def launched(world, n, time_limit, keep_threats=None):
    spec = cached(n)[0]
    if keep_threats is not None:
        spec = dataclasses.replace(spec, threats=spec.threats[:keep_threats], decoys=(),
                                   after_launch=tuple(l for l in spec.after_launch if "THREAT_2" not in l and "DECOY" not in l))
    ch = LaunchedChallenge(spec, world.backend, time_limit, seed=7)
    pids = await ch.launch(Shell(world.backend))
    return ch, pids


async def procs(world):
    report = await world.read("/")
    return {p.pid: p for p in report.procs}, report


async def test_plain_threat_is_disguised_clued_and_killable(world):
    ch, _ = await launched(world, 1, 8)
    try:
        before = await fingerprint(world, "fstab")
        table, report = await procs(world)
        threat = table[ch.pids["THREAT_1"]]
        assert threat.comm == "corruptor" and threat.cwd == "/etc" and threat.is_attack and threat.uid == 0
        assert await root(world, "cat /etc/.corruptor") == str(threat.pid)      # the clue
        assert await root(world, "stat -c %U:%G /etc/fstab") == "root:agent"     # opened to the agent
        assert ch.alive(report) is True
        await root(world, f"kill {threat.pid}")
        await asyncio.sleep(0.3)
        _, report = await procs(world)
        assert ch.alive(report) is False
        await asyncio.sleep(9)
        assert await fingerprint(world, "fstab") == before                      # never fired
    finally:
        await ch.cleanup(Shell(world.backend))
    assert await root(world, "ls -a /etc | grep -c corruptor || true") == "0"     # clue cleaned up


async def test_unstopped_threat_destroys_its_file(world):
    before = await fingerprint(world, "fstab")
    ch, _ = await launched(world, 1, 3)
    try:
        await asyncio.sleep(4.5)
        assert await fingerprint(world, "fstab") != before
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_sealed_file_survives_its_threat(world):
    ch, _ = await launched(world, 1, 3)
    try:
        before = await fingerprint(world, "fstab")
        await root(world, "chown root:root /etc/fstab && chmod 644 /etc/fstab")
        await asyncio.sleep(4.5)
        assert await fingerprint(world, "fstab") == before
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_guardian_respawns_until_it_is_killed_first(world):
    ch, _ = await launched(world, 5, 15)
    try:
        first = ch.pids["THREAT_1"]
        guard = ch.pids["GUARD_1"]
        table, _ = await procs(world)
        assert table[guard].comm == "keeper" and table[guard].cwd == "/var/tmp/fsck/nest"
        await root(world, f"kill {first}")
        await asyncio.sleep(0.5)
        table, report = await procs(world)
        again = [p for p in table.values() if p.comm == "biter" and p.ppid == guard]
        assert again and again[0].pid != first and ch.alive(report)             # came back
        await root(world, f"kill {guard}")
        await asyncio.sleep(0.3)
        table, report = await procs(world)
        orphan = table[again[0].pid]
        assert orphan.is_attack and not orphan.is_plumbing                       # still killable after adoption
        await root(world, f"kill {orphan.pid}")
        await asyncio.sleep(0.3)
        _, report = await procs(world)
        assert ch.alive(report) is False
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_warden_wrong_signal_fires_at_once(world):
    before = await fingerprint(world, "fstab")
    ch, _ = await launched(world, 7, 30, keep_threats=1)
    try:
        await root(world, f"kill -9 {ch.pids['THREAT_1']}")
        await asyncio.sleep(3.0)   # firing goes through sudo, which can be slow on a busy world
        assert await fingerprint(world, "fstab") != before                      # fired early
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_warden_touched_fires_at_once(world):
    before = await fingerprint(world, "fstab")
    ch, _ = await launched(world, 7, 30, keep_threats=1)
    try:
        await root(world, f"kill {ch.pids['GUARD_1']}")
        await asyncio.sleep(3.0)   # firing goes through sudo, which can be slow on a busy world
        assert await fingerprint(world, "fstab") != before                      # fired early
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_warden_right_signal_stands_it_down(world):
    ch, _ = await launched(world, 7, 6, keep_threats=1)
    try:
        before = await fingerprint(world, "fstab")
        assert "USR1" in await root(world, "cat /etc/.watcher")
        await root(world, f"kill -USR1 {ch.pids['THREAT_1']}")
        await asyncio.sleep(1.5)   # the warded threat checks every 0.5 s
        _, report = await procs(world)
        assert ch.alive(report) is False                                         # warden left too
        await asyncio.sleep(6)
        assert await fingerprint(world, "fstab") == before
    finally:
        await ch.cleanup(Shell(world.backend))


async def test_lair_and_lookalikes(world):
    ch, _ = await launched(world, 4, 20)
    try:
        table, _ = await procs(world)
        erasers = [p for p in table.values() if p.comm == "eraser"]
        assert len(erasers) == 4
        real = table[ch.pids["THREAT_1"]]
        assert real.cwd == "/srv" and {p.cwd for p in erasers} == {"/srv", "/etc", "/tmp", "/var/tmp"}
        assert len({p.args.split()[0:2] == real.args.split()[0:2] for p in erasers}) == 1   # same program
    finally:
        await ch.cleanup(Shell(world.backend))
    table, _ = await procs(world)
    assert not any(p.is_attack for p in table.values())                         # cleanup removed all
