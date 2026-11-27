"""Reporter tests against the real world Sprite. Run on the game Sprite:

    scripts/test-live.sh            (from your machine)
"""

import re
import shlex
import time
import uuid

import pytest
from sprites import SpritesClient

from fsck.config import REPORTER_PATH, VAULT_DIR, VAULT_FILES, load_settings
from fsck.protocol import parse_report

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def world():
    s = load_settings()
    return SpritesClient(token=s.sprite_token).sprite(s.world_sprite)


def sh(world, script: str, timeout: float = 20) -> str:
    r = world.run("sudo", "-n", "bash", "-c", script, capture_output=True, timeout=timeout)
    assert r.returncode == 0, (r.stderr or b"").decode()
    return (r.stdout or b"").decode()


def report(world, room: str, *vault: str, path_env: str | None = None):
    cmd = f"bash {REPORTER_PATH} {shlex.quote(room)} " + " ".join(shlex.quote(v) for v in vault)
    if path_env is not None:
        cmd = f"env PATH={shlex.quote(path_env)} /usr/bin/bash {REPORTER_PATH} {shlex.quote(room)} " + \
              " ".join(shlex.quote(v) for v in vault)
    return parse_report(sh(world, cmd))


@pytest.fixture
def scratch(world):
    """A directory on the world full of awkward names, removed afterwards."""
    d = f"/var/tmp/fsck-test-{uuid.uuid4().hex[:8]}"
    sh(world, f"""
        set -e; mkdir -p {d}/subdir; cd {d}
        echo hi > plain.txt; chmod 640 plain.txt
        printf '#!/bin/sh\\n' > run.sh; chmod 755 run.sh
        echo x > .hidden
        ln -s subdir link-to-dir
        touch 'with space' 'quote"mark' 'back\\slash' "$(printf 'new\\nline')" "$(printf 'tab\\tchar')" 'café'
    """)
    yield d
    sh(world, f"rm -rf {shlex.quote(d)}")


def test_root_room(world):
    r = report(world, "/")
    names = {e.name: e for e in r.entries}
    assert r.cwd == "/" and r.cwd_exists
    assert names["etc"].type == "dir" and not names["etc"].link
    assert names["bin"].type == "dir" and names["bin"].link     # /bin -> usr/bin
    assert r.vault is None                                      # no vault asked for
    assert any(p.pid == 1 and p.tree == "tini" for p in r.procs)
    assert r.meters.load1 is not None and r.meters.disk_pct is not None


def test_vault_fingerprints_match_sha256sum(world):
    r = report(world, VAULT_DIR, VAULT_DIR, *VAULT_FILES)
    expected = dict(
        reversed(line.split()) for line in
        sh(world, "sha256sum " + " ".join(f"{VAULT_DIR}/{f}" for f in VAULT_FILES)).splitlines()
    )
    for name in VAULT_FILES:
        f = r.vault.file(name)
        assert f.exists and re.fullmatch(r"[0-9a-f]{64}", f.sha256)
        assert f.sha256 == expected[f"{VAULT_DIR}/{name}"]
        assert (f.owner, f.group, f.perms) == ("root", "root", "rw-r--r--")


def test_awkward_names_round_trip(world, scratch):
    r = report(world, scratch)
    names = {e.name: e for e in r.entries}
    assert set(names) == {"subdir", "plain.txt", "run.sh", ".hidden", "link-to-dir", "with space",
                          'quote"mark', "back\\slash", "new\nline", "tab\tchar", "café"}
    assert names["plain.txt"].perms == "rw-r-----" and names["plain.txt"].size == 3
    assert names["run.sh"].exec and not names["plain.txt"].exec
    assert names[".hidden"].hidden and not names["plain.txt"].hidden
    assert names["link-to-dir"].type == "dir" and names["link-to-dir"].link
    assert names["subdir"].type == "dir" and not names["subdir"].link


def test_missing_room_is_dark_not_an_error(world):
    r = report(world, "/no/such/room")
    assert r.cwd_exists is False and r.entries is None
    assert r.procs is not None


def test_tools_missing_room_still_renders(world):
    """Spec: with ls (or any tool) gone, the room still renders."""
    r = report(world, VAULT_DIR, VAULT_DIR, *VAULT_FILES, path_env="/nonexistent")
    assert r.entries and any(e.name == "passwd" for e in r.entries)   # names via bash built-ins
    assert all(e.perms is None for e in r.entries)                    # stat gone
    assert r.vault.fingerprints is False                              # sha256sum gone
    assert all(f.sha256 is None for f in r.vault.files)
    assert all(f.exists for f in r.vault.files)
    assert r.meters.disk_pct is None and r.meters.load1 is not None   # df gone, /proc read directly
    assert r.procs and all(p.cwd is None for p in r.procs)            # find gone


def test_root_process_working_directory_is_visible(world):
    # The sleeper's output must not hold the exec's stdout open.
    out = sh(world, f"cd {VAULT_DIR} && (exec -a fsck-test-sleeper sleep 20) >/dev/null 2>&1 & "
                    f"sleep 0.3; bash {REPORTER_PATH} /; kill $!")
    r = parse_report(out)
    sleeper = next(p for p in r.procs if p.args.startswith("fsck-test-sleeper"))
    assert sleeper.cwd == VAULT_DIR and sleeper.uid == 0


def test_reporter_fits_the_heartbeat_budget(world):
    """One read must finish well inside the 3 s heartbeat timeout."""
    start = time.monotonic()
    report(world, VAULT_DIR, VAULT_DIR, *VAULT_FILES)
    assert time.monotonic() - start < 1.5
