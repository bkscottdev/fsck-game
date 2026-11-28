"""Lessons, spells and their link to the rounds. Run locally."""

import asyncio
from dataclasses import dataclass

import pytest

from fsck import config
from fsck.challenge import cached
from fsck.controller import Controller
from fsck.engine import Engine, RunState
from fsck.lessons import ALL_SPELLS, LESSONS, TAUGHT_IN, Expect, Lesson, Step, lesson_for, practice, dummy
from fsck.rules import ALWAYS_KNOWN, PLAYER_RULES, check_player, spells_needed
from fsck.shell import Shell
from tests.fakes import FakeBackend, set_vault_file

# ---------------------------------------------------------------- content


def test_every_command_is_taught_by_some_lesson():
    assert set(PLAYER_RULES) - ALL_SPELLS - ALWAYS_KNOWN - {"skip"} == set()


def test_lessons_come_before_rounds_that_unlock_something_new():
    assert lesson_for(1) is not None
    for lesson in LESSONS:
        assert 1 <= lesson.before_round <= config.ROUNDS and lesson.steps


@pytest.mark.parametrize("n", range(1, config.ROUNDS + 1))
def test_every_round_can_be_solved_with_the_spells_taught_so_far(n):
    known = {spell for spell, r in TAUGHT_IN.items() if r <= n}
    for spec in cached(n):
        for line in spec.solution:
            filled = line.replace("$THREAT_", "41").replace("$GUARD_", "42").replace("$DECOY_", "43")
            c = check_player(filled, known=known, taught_in=TAUGHT_IN)
            assert c.ok, (spec.title, line, c.message)


def test_each_step_teaches_what_it_asks_for():
    known: set[str] = set()
    for lesson in LESSONS:
        for step in lesson.steps:
            known |= set(step.teaches)
            if step.expect.kind == "command" and step.expect.name:
                assert step.expect.name in known | ALWAYS_KNOWN, (lesson.title, step.say)


def test_unlearned_forms_are_refused_with_when_they_come():
    known = {"ps", "kill"}
    c = check_player("kill -USR1 4100", known=known, taught_in=TAUGHT_IN)
    assert not c.ok and "lesson before round 7" in c.message
    assert check_player("kill 4100", known=known, taught_in=TAUGHT_IN).ok
    assert spells_needed(["ps", "-ef", "|", "grep", "x"]) == ["ps", "ps -ef", "| grep"]


# ---------------------------------------------------------------- running a lesson


@dataclass
class FakePractice:
    alive_now: bool = True
    cleaned: bool = False
    dropped: bool = False

    def alive(self, report):
        return self.alive_now

    async def cleanup(self, shell):
        self.cleaned = True


def make(lesson_steps):
    backend = FakeBackend()

    async def rebuild():
        pass

    controller = Controller(backend=backend, rebuild=rebuild)
    events = []
    practices = []

    async def start_practice(spec):
        practices.append(FakePractice())
        return practices[-1]

    engine = Engine(controller=controller, shell=Shell(backend), make_challenge=None,
                    on_event=lambda k, m: events.append((k, m)), progress_path=None,
                    state=RunState(), start_practice=start_practice, lesson_poll_s=0.01)
    lesson = Lesson(1, "test", tuple(lesson_steps))
    return engine, backend, events, practices, lesson


async def test_a_lesson_waits_for_each_action_and_hands_out_spells():
    steps = [Step("go to etc", Expect("room", room="/etc"), teaches=("ls",)),
             Step("type ls -a", Expect("command", "ls", contains="-a"), teaches=("ls -a",)),
             Step("stop it", Expect("cleared"), practice=practice(dummy("d", "/etc")), teaches=("kill",))]
    engine, backend, events, practices, lesson = make(steps)
    backend.fails = lambda s: "test -e" in s                               # no went-off marker
    task = asyncio.create_task(engine.run_lesson(lesson))
    await asyncio.sleep(0.05)
    assert engine.lesson_step == 0 and engine.state.spells == ["ls"]
    engine.notice("room", path="/etc")
    await asyncio.sleep(0.05)
    assert engine.lesson_step == 1
    engine.notice("command", name="ls", text="ls", room="/etc")            # not yet: needs -a
    await asyncio.sleep(0.05)
    assert engine.lesson_step == 1
    engine.notice("command", name="ls", text="ls -a", room="/etc")
    await asyncio.sleep(0.05)
    assert engine.lesson_step == 2 and practices
    practices[0].alive_now = False                                         # killed, did not fire
    await asyncio.wait_for(task, 2)
    assert engine.state.spells == ["ls", "ls -a", "kill"] and engine.state.lessons_done == [1]
    assert practices[0].cleaned and any(k == "spell" for k, _ in events)


async def test_a_practice_that_went_off_is_started_again():
    steps = [Step("stop it", Expect("cleared"), practice=practice(dummy("d", "/etc")))]
    engine, backend, events, practices, lesson = make(steps)
    backend.fails = None                                                   # marker present: test -e succeeds
    task = asyncio.create_task(engine.run_lesson(lesson))
    await asyncio.sleep(0.05)
    practices[0].alive_now = False                                         # went off (marker exists)
    await asyncio.sleep(0.1)
    assert len(practices) >= 2 and any("try again" in m for _, m in events)
    backend.fails = lambda s: "test -e" in s                               # now: no marker
    practices[-1].alive_now = False
    await asyncio.wait_for(task, 2)


async def test_skip_ends_the_lesson_and_still_gives_its_spells():
    steps = [Step("a", Expect("room", room="/nowhere"), teaches=("ls",)),
             Step("b", Expect("room", room="/never"), teaches=("ps -ef",))]
    engine, _, events, _, lesson = make(steps)
    task = asyncio.create_task(engine.run_lesson(lesson))
    await asyncio.sleep(0.05)
    engine.notice("skip")
    await asyncio.wait_for(task, 2)
    assert engine.state.spells == ["ls", "ps -ef"] and engine.state.lessons_done == [1]


async def test_sealed_step_checks_the_real_file():
    steps = [Step("seal fstab", Expect("sealed", "fstab"))]
    engine, backend, _, _, lesson = make(steps)
    def opened(raw):
        for f in raw["vault"]["files"]:
            if f["name"] == "fstab":
                f["group"], f["perms"] = "agent", "rw-rw-r--"
    from tests.fakes import edit_report
    edit_report(backend, opened)
    task = asyncio.create_task(engine.run_lesson(lesson))
    await asyncio.sleep(0.1)
    assert not task.done()
    def sealed(raw):
        for f in raw["vault"]["files"]:
            if f["name"] == "fstab":
                f["group"], f["perms"] = "root", "rw-r--r--"
    edit_report(backend, sealed)
    await asyncio.wait_for(task, 2)


def test_pages_show_only_what_has_been_learned():
    from fsck.rules import manual_page
    page = "\n".join(manual_page("ls", {"ls", "man"}))
    assert "-a also" not in page and "ls -a" not in page and "-l shows" not in page
    page = "\n".join(manual_page("kill", {"kill"}))
    assert "SIGNAL" not in page and "kill -9" not in page and "kill <pid>" in page
    full = "\n".join(manual_page("kill", None))
    assert "kill -USR1" in full


def test_every_page_tag_names_a_real_spell():
    import re
    for rule in PLAYER_RULES.values():
        for line in rule.page:
            m = re.match(r"^\[([^\]]+)\] ", line)
            if m:
                assert m.group(1) in ALL_SPELLS, (rule.name, line)


def test_refusal_during_the_lesson_that_teaches_it():
    c = check_player("ls -l", known={"ls"}, taught_in=TAUGHT_IN, lesson_round=1)
    assert not c.ok and "later in this lesson" in c.message
    c = check_player("ls -l", known={"ls"}, taught_in=TAUGHT_IN)
    assert "lesson before round 1" in c.message
