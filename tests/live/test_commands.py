"""The command bar against the real world. Run on the game Sprite:

    scripts/test-live.sh -k commands
"""

import asyncio
import shlex
import uuid

import pytest
from fsck import provision

from fsck import config
from fsck.controller import connect
from fsck.render import FsckApp
from tests.live.test_screen import term_text, until

pytestmark = pytest.mark.live


@pytest.fixture
def app():
    settings = config.load_settings()
    return FsckApp(lambda: connect(settings))


@pytest.fixture(scope="module")
def world():
    s = config.load_settings()
    return provision.client(s.sprite_token).sprite(s.world_sprite)


async def root(world, script: str) -> str:
    """A root command on the world for test setup. Retries a dropped
    connection, like the game's own commands do."""
    def go():
        for attempt in range(3):
            try:
                r = world.run("sudo", "-n", "bash", "-c", script, capture_output=True, timeout=30)
                break
            except Exception:
                if attempt == 2:
                    raise
        assert r.returncode == 0, (r.stderr or b"").decode()
        return (r.stdout or b"").decode()
    return await asyncio.to_thread(go)


async def type_command(pilot, app, text: str):
    before = len(app.terminal.lines)
    await pilot.press("slash", *text, "enter")
    await until(pilot, lambda: len(app.terminal.lines) > before and not app._busy)
    await pilot.pause(0.3)


async def start(pilot, app, room: str = "/"):
    await until(pilot, lambda: app.room is not None)
    if room != "/":
        await type_command(pilot, app, f"cd {room}")
        await until(pilot, lambda: app.room.path == room)


async def test_ls_fast_travels_to_a_room_with_no_door_drawn(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await start(pilot, app)
        await type_command(pilot, app, "ls")
        assert "$ ls" in term_text(app) and "usr" in term_text(app)   # the real ls output
        key = next(k for k, name in app.travel if name == "usr")
        await pilot.press(key)
        await until(pilot, lambda: app.room.path == "/usr")
        assert app.travel == []


async def test_refused_command_explains_and_runs_nothing(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await start(pilot, app)
        before = len(app.shell.history)
        await type_command(pilot, app, "pkill sleep")
        assert any(l.startswith("refused: pkill") for l in term_text(app))
        assert any("kill <pid>" in line for line in term_text(app))
        assert len(app.shell.history) == before                 # nothing reached the world


async def test_ls_l_in_the_vault_shows_owners(app):
    async with app.run_test(size=(80, 24)) as pilot:
        await start(pilot, app, "/etc")
        await type_command(pilot, app, "ls -l")
        assert any(line.endswith(" passwd") and " root root " in line for line in term_text(app))


async def test_seal_with_chown_and_chmod_in_the_room(app, world):
    name = f"fsck-test-{uuid.uuid4().hex[:6]}"
    path = f"/etc/{name}"
    await root(world, f"echo x > {path} && chown root:agent {path} && chmod 664 {path}")
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            await start(pilot, app, "/etc")
            await type_command(pilot, app, f"chown root:root {name}")
            await type_command(pilot, app, f"chmod 644 {name}")
            assert app.shell.history[-1].ok
        assert (await root(world, f"stat -c '%U:%G %a' {path}")).strip() == "root:root 644"
        # The agent user can no longer write it.
        out = await root(world, f"sudo -u agent bash -c 'echo y > {path}' 2>&1; cat {path}")
        assert out.strip().endswith("x")
    finally:
        await root(world, f"rm -f {path}")


async def _launcher_process(world, tag: str) -> tuple[str, str]:
    """Start `sleep 300` in /etc under a service whose top process is named
    fsck-launcher, the way threats are started. Returns (service, pid)."""
    svc = f"fsck-test-{tag}"
    d = f"/opt/fsck/{svc}"
    body = f'#!/bin/bash\nsudo -n bash -c "cd /etc && exec -a /opt/fsck/bin/{svc} sleep 300" &\nwait\n'
    await root(world, f"mkdir -p {d} && printf %s {shlex.quote(body)} > {d}/fsck-launcher "
                      f"&& chmod 755 {d}/fsck-launcher")
    await asyncio.to_thread(world.run, "bash", "-c",
                            f"sprite-env services create {svc} --cmd {d}/fsck-launcher --no-stream",
                            capture_output=True, timeout=30)
    for _ in range(20):
        pid = (await root(world, f"pgrep -f '^/opt/fsck/bin/{svc}' || true")).strip()
        if pid:
            return svc, pid
        await asyncio.sleep(0.5)
    raise AssertionError("test process did not start")


async def _stop_launcher_process(world, svc: str):
    await asyncio.to_thread(world.run, "bash", "-c", f"sprite-env services delete {svc}",
                            capture_output=True, timeout=30)
    await root(world, f"pkill -f '^{svc}' || true; rm -rf /opt/fsck/{svc}")


async def test_kill_a_launched_process_by_its_id(app, world):
    svc, pid = await _launcher_process(world, uuid.uuid4().hex[:6])
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            await start(pilot, app, "/etc")
            await until(pilot, lambda: any(p.pid == int(pid) for p in app.report.procs))
            await type_command(pilot, app, f"kill {pid}")
            assert app.shell.history[-1].command == f"kill {pid}" and app.shell.history[-1].ok
        gone = (await root(world, f"kill -0 {pid} 2>/dev/null && echo alive || echo gone")).strip()
        assert gone == "gone"
    finally:
        await _stop_launcher_process(world, svc)


async def test_killing_the_machines_own_processes_is_refused(app, world):
    async with app.run_test(size=(80, 24)) as pilot:
        await start(pilot, app)
        keepalive = next(p for p in app.report.procs if p.tree == "tini" and p.pid != 1)
        before = len(app.shell.history)
        await type_command(pilot, app, f"kill {keepalive.pid}")
        assert any("keeps this machine running" in l for l in term_text(app))
        assert len(app.shell.history) == before


async def test_without_ls_the_room_renders_and_cd_still_works(app, world):
    """Spec acceptance: with /bin/ls deleted, the overview is unavailable but
    the room still renders and typed cd <name> still works."""
    await root(world, "mv /usr/bin/ls /usr/bin/ls.fsck-test")
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            await start(pilot, app)
            assert not app.room.dark and app.room.doors               # room still drawn
            await type_command(pilot, app, "ls")
            assert app.travel == []                                  # no overview
            assert any("exit status 127" in line for line in term_text(app))
            await type_command(pilot, app, "cd usr")
            await until(pilot, lambda: app.room.path == "/usr")
    finally:
        await root(world, "mv /usr/bin/ls.fsck-test /usr/bin/ls")
