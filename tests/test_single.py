"""Only one game at a time. Run locally."""

import os
import subprocess
import sys

from fsck.single import release, take_over


def test_a_new_start_ends_an_older_game(tmp_path):
    pid_file = tmp_path / "game.pid"
    # A stand-in "old game": a process whose command line says fsck-game.
    old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "fsck-game"])
    pid_file.write_text(str(old.pid))
    note = take_over(pid_file, wait_s=3)
    assert note and "stopped" in note
    assert old.wait(timeout=5) is not None
    assert pid_file.read_text() == str(os.getpid())
    release(pid_file)
    assert not pid_file.exists()


def test_an_unrelated_process_is_never_touched(tmp_path):
    pid_file = tmp_path / "game.pid"
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    pid_file.write_text(str(other.pid))
    try:
        assert take_over(pid_file) is None
        assert other.poll() is None
    finally:
        other.kill()
