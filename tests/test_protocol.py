"""Parser tests. Pure logic, run locally: uv run pytest"""

import copy
import json

import pytest

from fsck.protocol import ReportError, parse_report

GOOD = {
    "schema": 1,
    "time": 1795806467,
    "cwd": "/etc",
    "cwd_exists": True,
    "truncated": False,
    "entries": [
        {"name": "passwd", "type": "file", "link": False, "exec": False, "hidden": False,
         "perms": "rw-r--r--", "owner": "root", "group": "root", "uid": 0, "gid": 0, "size": 980},
        {"name": ".corruptor", "type": "file", "link": False, "exec": False, "hidden": True,
         "perms": None, "owner": None, "group": None, "uid": None, "gid": None, "size": None},
        {"name": "cron.d", "type": "dir", "link": False, "exec": False, "hidden": False,
         "perms": "rwxr-xr-x", "owner": "root", "group": "root", "uid": 0, "gid": 0, "size": 4096},
    ],
    "procs": [
        {"pid": 1, "ppid": 0, "comm": "tini", "state": "S", "uid": 1001, "cwd": None,
         "tree": "tini", "args": "/.pilot/tini -- tail -f /dev/null"},
        {"pid": 97, "ppid": 95, "comm": "sleep", "state": "S", "uid": 0, "cwd": "/etc",
         "tree": "fsck-launcher", "args": "/bin/bash /opt/fsck/bin/sleep 9c1e"},
        {"pid": 120, "ppid": 0, "comm": "bash", "state": "S", "uid": 1001, "cwd": None,
         "tree": "bash", "args": "bash -c reporter"},
    ],
    "meters": {"disk_pct": 62, "load1": 0.4, "mem_pct": 30},
    "vault": {"path": "/etc", "fingerprints": True, "files": [
        {"name": "passwd", "exists": True, "sha256": "ab12", "perms": "rw-r--r--", "owner": "root",
         "group": "root", "uid": 0, "gid": 0, "size": 980},
        {"name": "group", "exists": False, "sha256": None, "perms": None, "owner": None,
         "group": None, "uid": None, "gid": None, "size": None},
    ]},
}


def dump(obj) -> str:
    return json.dumps(obj)


def test_good_report_parses():
    r = parse_report(dump(GOOD))
    assert r.cwd == "/etc"
    assert [e.name for e in r.entries] == ["passwd", ".corruptor", "cron.d"]
    assert r.entries[1].hidden and r.entries[1].perms is None
    assert r.meters.load1 == 0.4
    assert r.vault.file("passwd").sha256 == "ab12"
    assert r.vault.file("group").exists is False
    assert r.vault.file("nope") is None


def test_bytes_input_and_trailing_newline():
    assert parse_report((dump(GOOD) + "\n").encode()).cwd == "/etc"


def test_plumbing_processes_are_flagged():
    procs = {p.pid: p for p in parse_report(dump(GOOD)).procs}
    assert not procs[1].is_plumbing        # the world's own tree
    assert not procs[97].is_plumbing       # started by the launcher
    assert procs[120].is_plumbing          # an exec session


@pytest.mark.parametrize("section", ["entries", "procs", "meters", "vault"])
def test_each_section_may_be_null(section):
    raw = copy.deepcopy(GOOD)
    raw[section] = None
    assert getattr(parse_report(dump(raw)), section) is None


@pytest.mark.parametrize("text, reason", [
    ("", "printed nothing"),
    ("not json", "not JSON"),
    ("[1, 2]", "should be a JSON object"),
])
def test_unreadable_output(text, reason):
    with pytest.raises(ReportError, match=reason):
        parse_report(text)


def test_wrong_schema_is_named():
    raw = copy.deepcopy(GOOD)
    raw["schema"] = 2
    with pytest.raises(ReportError, match="schema is 2, this game reads schema 1"):
        parse_report(dump(raw))


def test_missing_field_names_its_location():
    raw = copy.deepcopy(GOOD)
    del raw["procs"][1]["tree"]
    with pytest.raises(ReportError, match=r"procs\[1\]: missing field 'tree'"):
        parse_report(dump(raw))


def test_missing_section_is_an_error_not_a_null():
    raw = copy.deepcopy(GOOD)
    del raw["vault"]
    with pytest.raises(ReportError, match="missing field 'vault'"):
        parse_report(dump(raw))


def test_wrong_type_names_both_types():
    raw = copy.deepcopy(GOOD)
    raw["entries"][0]["size"] = "980"
    with pytest.raises(ReportError, match=r"entries\[0\]: field 'size' should be int, got str"):
        parse_report(dump(raw))


def test_boolean_is_not_accepted_as_a_number():
    raw = copy.deepcopy(GOOD)
    raw["procs"][0]["pid"] = True
    with pytest.raises(ReportError, match="got a boolean"):
        parse_report(dump(raw))


def test_unknown_entry_type():
    raw = copy.deepcopy(GOOD)
    raw["entries"][0]["type"] = "socket"
    with pytest.raises(ReportError, match="unknown type 'socket'"):
        parse_report(dump(raw))
