"""Init: what it can see, what it must never say, when it speaks. Run locally."""

import dataclasses
import json

import pytest

from fsck.narrator import Narrator, Observations, fallback_line, hint_leak, observe, template_hint
from fsck.protocol import parse_report
from tests.fakes import fixture


def with_attack(raw_before):
    raw = json.loads(raw_before)
    raw["procs"] += [
        {"pid": 4000, "ppid": 3999, "comm": "bash", "state": "S", "uid": 0, "cwd": "/home/sprite",
         "tree": "fsck-launcher", "args": "bash /opt/fsck/run/abcd.sh"},          # the launcher's job: machinery
        {"pid": 5001, "ppid": 4000, "comm": "keeper", "state": "S", "uid": 0, "cwd": "/var/tmp/fsck/nest",
         "tree": "fsck-launcher", "args": "/bin/bash /opt/fsck/bin/keeper a1b2"},
        {"pid": 5002, "ppid": 5001, "comm": "biter", "state": "S", "uid": 0, "cwd": "/etc",
         "tree": "fsck-launcher", "args": "/bin/bash /opt/fsck/bin/biter c3d4"},
        {"pid": 5003, "ppid": 4000, "comm": "idler", "state": "S", "uid": 0, "cwd": "/etc",
         "tree": "fsck-launcher", "args": "/bin/bash /opt/fsck/bin/idler e5f6"},
    ]
    raw["entries"].append({"name": ".biter", "type": "file", "link": False, "exec": False, "hidden": True,
                           "perms": "rw-r--r--", "owner": "root", "group": "root", "uid": 0, "gid": 0, "size": 5})
    for f in raw["vault"]["files"]:
        if f["name"] == "fstab":
            f["group"], f["perms"] = "agent", "rw-rw-r--"
    return parse_report(json.dumps(raw))


BEFORE = parse_report(fixture("report_etc.json"))
AFTER = with_attack(fixture("report_etc.json"))


def test_init_sees_only_what_the_machine_shows():
    obs = observe(BEFORE, AFTER)
    assert obs == Observations(new_procs=3, rooms=("/etc", "/var/tmp/fsck/nest"), opened_files=("fstab",),
                               hidden_new=1, watched=1)
    assert all("5002" not in f and ".biter" not in f for f in obs.facts())
    assert "/home/sprite" not in obs.rooms                                     # fsck's own job is not news
    assert not any("written" in f or "changed" in f for f in obs.facts())


@pytest.mark.parametrize("text, reason", [
    ("Try kill 5002 now.", "names process 5002"),
    ("Read .biter for the answer.", "names the hidden file .biter"),
    ("It only listens to USR1.", "names the signal USR1"),
    ("SIGUSR1 is the key.", "names the signal USR1"),
])
def test_leaks_are_caught(text, reason):
    assert hint_leak(text, AFTER, {".biter"}, {"USR1"}) == reason


def test_fair_hints_pass():
    assert hint_leak("Something stirs in /etc; look for what hides.", AFTER, {".biter"}, {"USR1"}) is None


def test_hint_levels_say_less_as_rounds_get_harder():
    obs = observe(BEFORE, AFTER)
    assert "ls -a in /etc" in template_hint(obs, 3) and "ps -ef" in template_hint(obs, 3)
    assert template_hint(obs, 2) == "One of them has a protector. Not everything should be stopped first."
    assert template_hint(obs, 1, 42) == "Something is wrong in the machine. 42 seconds left."
    for level in (1, 2, 3):
        assert "/var/tmp/fsck/nest" not in template_hint(obs, level)        # never where a threat stands


def test_init_is_not_told_where_threats_stand():
    obs = observe(BEFORE, AFTER)
    assert obs.rooms                                                        # the engine still knows
    assert not any("/var/tmp" in f or "nest" in f for f in obs.facts())     # Init is not told


async def test_a_hint_naming_the_threats_room_is_replaced(monkeypatch):
    from fsck import llm

    async def too_helpful(*a, **kw):
        return llm.Reply('{"line": "The keeper waits in the nest, go there now."}', "m", "Groq", 0.1)

    monkeypatch.setattr(llm, "chat", too_helpful)
    n = Narrator(settings=object())
    line = await n.say("opening", obs=observe(BEFORE, AFTER), level=3, report=AFTER)
    assert "nest" not in line and line.startswith("Something new is running.")


async def test_without_a_model_init_still_speaks_and_remembers():
    n = Narrator()
    line = await n.say("stopped", remaining=0)
    assert line == "One threat is gone. That was the last." and n.memory == [line]


async def test_a_leaking_model_line_is_replaced(monkeypatch):
    from fsck import llm

    async def leaky(*a, **kw):
        return llm.Reply('{"line": "kill 5002 and you win"}', "m", "Groq", 0.1)

    monkeypatch.setattr(llm, "chat", leaky)
    n = Narrator(settings=object())
    line = await n.say("opening", obs=observe(BEFORE, AFTER), level=2, report=AFTER)
    assert line == "One of them has a protector. Not everything should be stopped first."


async def test_level_one_hint_naming_a_place_is_replaced(monkeypatch):
    from fsck import llm

    async def too_specific(*a, **kw):
        return llm.Reply('{"line": "Something is wrong with etc, hurry."}', "m", "Groq", 0.1)

    monkeypatch.setattr(llm, "chat", too_specific)
    n = Narrator(settings=object())
    line = await n.say("opening", obs=observe(BEFORE, AFTER), level=1, seconds_left=60, report=AFTER)
    assert line == "Something is wrong in the machine. 60 seconds left."
