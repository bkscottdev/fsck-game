"""Pure drawing and terminal helpers. Run locally."""

import pytest

from fsck.protocol import Entry, ExecResult, parse_report
from fsck.render import (
    MOVES, QUIT_KEY, SCROLL_LINE, SCROLL_PAGE, TRAVEL_KEYS, Terminal, breadcrumb, clean, grid_cells,
    meter_bar, meter_style, preview_command, refusal_lines, resolve, travel_lines, travel_list,
)
from fsck.rules import check_player
from fsck.shell import LogLine
from fsck.world import COLS, ROWS, Atlas, Glyph, Wall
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
    assert cells[5][5] == (Glyph.PLAYER, "player")
    parent = room.door_to("/")
    assert cells[parent.pos[1]][parent.pos[0]] == (Glyph.DOOR, "door")
    vault = next(t for t in room.things if t.vault)
    assert cells[vault.pos[1]][vault.pos[0]][1] == "vault"
    assert cells[room.chest[1]][room.chest[0]] == (Glyph.CHEST, "chest")


# ---------------------------------------------------------------- terminal

def test_terminal_keeps_history_and_shows_the_newest():
    term = Terminal(width=20, rows=3)
    term.command(LogLine("you", "/etc", "cat passwd", ExecResult(0, "a\nb\nc\nd\n", "")))
    assert [t for t, _ in term.visible()] == ["b", "c", "d"]
    assert term.lines[0].plain == "$ cat passwd"
    assert term.wrapped()[0].text == "/etc $ cat passwd"     # the prompt shows the folder


def test_command_output_is_drawn_exactly_as_printed():
    term = Terminal(width=40, rows=10)
    out = "  a  b\tc\n   indented\n"
    term.command(LogLine("you", "/", "x", ExecResult(0, out, "")))
    assert [r.text for r in term.wrapped()[1:]] == ["  a  b  c", "   indented"]


def test_speech_wraps_under_the_badge_and_portraits_are_whole():
    from fsck.render import SPEAKERS, banner, speech
    term = Terminal(width=30, rows=20)
    term.put(speech("Init", "one two three four five six seven"))
    rows = [r.text for r in term.wrapped()]
    badge = SPEAKERS["Init"]["badge"]
    assert rows[0].startswith(badge) and all(r.startswith(" " * len(badge)) for r in rows[1:])
    assert term.lines[0].plain == "Init: one two three four five six seven"
    term.put(speech("agent", "hi", portrait=True))
    assert len(term.wrapped()) == len(rows) + len(SPEAKERS["agent"]["portrait"])
    term.put(banner("QUEST · A very long title that does not fit", "magenta", right="◆ 25 coins"))
    assert all(len(r.text) == 30 for r in term.wrapped()[-1:])


def test_terminal_scrolls_within_bounds():
    term = Terminal(width=20, rows=4)
    for i in range(10):
        term.add(f"line {i}")
    term.scroll(-1000)
    assert [t for t, _ in term.visible()] == ["line 0", "line 1", "line 2"]   # last row is the notice bar
    term.scroll(1000)
    assert term.offset == 0 and [t for t, _ in term.visible()][-1] == "line 9"


def test_new_output_does_not_move_a_reader_who_scrolled_up():
    term = Terminal(width=20, rows=4)
    for i in range(10):
        term.add(f"line {i}")
    term.scroll(-3)
    before = term.visible()
    term.add("new a\nnew b")
    assert term.visible() == before                       # the view stayed put
    assert "2 new lines below" in term.notice()
    term.to_bottom()
    assert term.visible()[-1][0] == "new b" and term.notice() == ""


def test_at_the_bottom_new_output_shows_at_once():
    term = Terminal(width=20, rows=3)
    term.add("a\nb\nc")
    term.add("d")
    assert [t for t, _ in term.visible()] == ["b", "c", "d"] and term.notice() == ""


def test_terminal_wraps_long_lines_to_the_pane_width_when_drawn():
    term = Terminal(width=10, rows=5)
    term.add("abcdefghijKLMNO")
    assert [t for t, _ in term.visible()] == ["abcdefghij", "KLMNO"]
    term.width = 20                                       # the pane moved to the wide layout
    assert [t for t, _ in term.visible()] == ["abcdefghijKLMNO"]
    assert clean("a\x1b[31mb") == "a?[31mb" and clean("\tc") == "        c"


def test_failed_and_unanswered_commands_say_so():
    term = Terminal()
    term.command(LogLine("you", "/", "cat nope", ExecResult(1, "", "cat: nope: No such file")))
    term.command(LogLine("agent", "/", "sleep 9", None))
    text = [l.plain for l in term.lines]
    assert "(exit status 1)" in text and "(the world did not answer)" in text
    assert "agent$ sleep 9" in text


def test_travel_list_and_lines():
    travel = travel_list([f"d{i}" for i in range(12)])
    assert travel[9] == ("0", "d9") and travel[10] == ("A", "d10")
    assert travel_lines(travel, width=200)[0].startswith("Go there (press the key):   1 d0   2 d1")


def test_refusal_lines_list_the_suggestions():
    reason, tries = refusal_lines(check_player("kill -9 -1").message)
    assert "group of processes" in reason and tries.startswith("Try:") and "kill <pid>" in tries


def test_every_door_has_its_name_beside_it_inside_the_room():
    from fsck.render import door_labels
    from fsck.world import LAST_X, LAST_Y
    for fixture_name in ("report_root.json", "report_etc.json"):
        room = Atlas().enter(parse_report(fixture(fixture_name)), came_through=Wall.E)
        labels = door_labels(room)
        for x, y, ch, _ in labels:
            assert 0 < x < LAST_X and 0 < y < LAST_Y          # never on a wall, never over a door
        text_rows = {}
        for x, y, ch, _ in labels:
            text_rows.setdefault(y, {})[x] = ch
        for d in room.doors:
            near = "".join(ch for y in (d.pos[1] - 1, d.pos[1], d.pos[1] + 1)
                           for _, ch in sorted(text_rows.get(y, {}).items()))
            assert d.name[:4] in near, (fixture_name, d.name)


def test_labels_are_drawn_but_things_win():
    room = Atlas().enter(parse_report(fixture("report_etc.json")), came_through=Wall.E)
    cells = grid_cells(room, (30, 6), [])
    assert any(style == "label" for row in cells for _, style in row)
    for t in room.things:
        assert cells[t.pos[1]][t.pos[0]][1] != "label"


@pytest.mark.parametrize("change, start, lost, word", [
    ({}, "aaa", False, "ok"),
    ({"group": "agent", "perms": "rw-rw-r--"}, "aaa", False, "open"),
    ({"sha256": "bbb"}, "aaa", False, "HIT"),
    ({"exists": False, "sha256": None}, "aaa", False, "GONE"),
    ({"sha256": "bbb"}, "aaa", True, "LOST"),
    ({"sha256": "bbb"}, None, False, "ok"),            # no round started yet: nothing to compare with
])
def test_vault_panel_says_what_happened_to_each_file(change, start, lost, word):
    import dataclasses
    from fsck.protocol import VaultFile
    from fsck.render import vault_status
    f = VaultFile("group", True, "aaa", "rw-r--r--", "root", "root", 0, 0, 10)
    f = dataclasses.replace(f, **change)
    assert vault_status(f, start, lost)[0] == word


def test_ps_output_hides_fscks_own_lines_but_keeps_the_worlds():
    from fsck.render import without_plumbing
    ps = """root  10958  0.0  sudo -n bash -c cd -- /var/tmp/fsck && ps aux | grep glider
root  10963  0.0  bash -c cd -- /var/tmp/fsck && ps aux | grep glider
root  10965  0.0  grep glider
root  31612  0.0  /bin/bash /opt/fsck/bin/glider 24c6
sprite   88  0.0  /bin/bash /opt/fsck/fsck-launcher /opt/fsck/run/ab12.sh
root     90  0.0  bash /opt/fsck/run/ab12.sh
root      1  0.0  /.pilot/tini -- tail -f /dev/null"""
    kept = without_plumbing(ps).split("\n")
    assert [l.split()[1] for l in kept] == ["10965", "31612", "1"]
