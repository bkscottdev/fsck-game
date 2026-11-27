"""Pure drawing and terminal helpers. Run locally."""

import pytest

from fsck.protocol import Entry, ExecResult, parse_report
from fsck.render import (
    MOVES, QUIT_KEY, SCROLL_LINE, SCROLL_PAGE, TRAVEL_KEYS, Terminal, breadcrumb, clean, grid_cells,
    meter_bar, meter_style, preview_command, refusal_lines, resolve, travel_lines, travel_list,
)
from fsck.rules import check_player
from fsck.shell import LogLine
from fsck.world import COLS, ROWS, Atlas, Wall
from tests.fakes import fixture


@pytest.mark.parametrize("pct, style", [(None, "grey37"), (10, "green"), (70, "green"),
                                        (71, "dark_orange"), (90, "dark_orange"), (91, "bold red")])
def test_meter_colours_follow_the_spec(pct, style):
    assert meter_style(pct) == style


def test_meter_bar():
    assert meter_bar(0) == "░░░░░░" and meter_bar(100) == "██████" and meter_bar(50) == "███░░░"
    assert meter_bar(None) == "??????"


def test_keys_do_not_overlap():
    """WASD moves; arrows and hjkl scroll; travel keys use neither."""
    assert set(MOVES) == set("wasd")
    assert not set(MOVES) & (set(SCROLL_LINE) | set(SCROLL_PAGE))
    assert not set(TRAVEL_KEYS) & (set(MOVES) | set(SCROLL_LINE) | set(SCROLL_PAGE))
    assert QUIT_KEY == "ctrl+q" and QUIT_KEY not in MOVES


@pytest.mark.parametrize("room, arg, target", [
    ("/etc", "ssh", "/etc/ssh"), ("/etc", "..", "/"), ("/", "..", "/"), ("/etc", "/usr/bin", "/usr/bin"),
    ("/etc", "", "/"), ("/usr/lib", "../bin", "/usr/bin"),
])
def test_cd_resolution(room, arg, target):
    assert resolve(room, arg) == target


def test_breadcrumb():
    assert breadcrumb("/") == "/" and breadcrumb("/usr/lib") == "/ usr › lib"


def _entry(name, size=100, exec=False):
    return Entry(name, "file", False, exec, False, "rw-r--r--", "root", "root", 0, 0, size)


def test_stepping_on_a_file_runs_what_a_player_would_type():
    assert preview_command(_entry("passwd")) == "cat passwd"
    assert preview_command(_entry("it's")) == "cat 'it'\"'\"'s'"
    assert preview_command(_entry("ld.so.cache", size=50_000)) == "head -n 40 ld.so.cache"
    assert preview_command(_entry("bash", exec=True)) == "stat bash"
    assert check_player(preview_command(_entry("passwd"))).ok     # it is a command the player may type


def test_grid_has_room_size_and_draws_everything():
    room = Atlas().enter(parse_report(fixture("report_etc.json")), came_through=Wall.E)
    cells = grid_cells(room, (5, 5), [])
    assert len(cells) == ROWS and all(len(r) == COLS for r in cells)
    assert cells[5][5] == ("@", "player")
    parent = room.door_to("/")
    assert cells[parent.pos[1]][parent.pos[0]] == ("+", "door")
    vault = next(t for t in room.things if t.vault)
    assert cells[vault.pos[1]][vault.pos[0]][1] == "vault"
    assert cells[room.chest[1]][room.chest[0]] == ("#", "chest")


# ---------------------------------------------------------------- terminal

def test_terminal_keeps_history_and_shows_the_newest():
    term = Terminal(width=20, rows=3)
    term.command(LogLine("you", "/etc", "cat passwd", ExecResult(0, "a\nb\nc\nd\n", "")))
    assert [t for t, _ in term.visible()] == ["b", "c", "d"]
    assert term.lines[0] == ("$ cat passwd", "bold green")


def test_terminal_scrolls_within_bounds_and_new_output_returns_to_bottom():
    term = Terminal(width=20, rows=3)
    for i in range(10):
        term.add(f"line {i}")
    term.scroll(-1000)
    assert [t for t, _ in term.visible()] == ["line 0", "line 1", "line 2"]
    term.scroll(1)
    assert term.visible()[0][0] == "line 1"
    term.add("new")
    assert term.visible()[-1][0] == "new" and term.offset == 0


def test_terminal_wraps_long_lines_and_cleans_control_bytes():
    term = Terminal(width=10, rows=5)
    term.add("abcdefghijKLMNO")
    assert [t for t, _ in term.lines] == ["abcdefghij", "KLMNO"]
    assert clean("a\x1b[31mb") == "a?[31mb" and clean("\tc") == "        c"


def test_failed_and_unanswered_commands_say_so():
    term = Terminal()
    term.command(LogLine("you", "/", "cat nope", ExecResult(1, "", "cat: nope: No such file")))
    term.command(LogLine("agent", "/", "sleep 9", None))
    text = [t for t, _ in term.lines]
    assert "(exit status 1)" in text and "(the world did not answer)" in text
    assert "agent$ sleep 9" in text


def test_travel_list_and_lines():
    travel = travel_list([f"d{i}" for i in range(12)])
    assert travel[9] == ("0", "d9") and travel[10] == ("A", "d10")
    assert travel_lines(travel, width=200)[0].startswith("Go there (press the key):   1 d0   2 d1")


def test_refusal_lines_list_the_suggestions():
    reason, tries = refusal_lines(check_player("kill -9 -1").message)
    assert "group of processes" in reason and tries.startswith("Try:") and "kill <pid>" in tries
