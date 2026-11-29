"""Adventure mode: quests, their checks, and what the player may type. Run locally."""

import dataclasses

import pytest

from fsck.adventure import (
    Quest, QuestError, _answers, as_adventurer, catalog, parse_quest, quest_problems,
)
from fsck.rules import check_adventure


def test_every_hand_written_quest_passes_the_checks():
    quests = catalog()
    assert len(quests) >= 8 and {q.by for q in quests} == {"init", "agent"}
    for q in quests:
        assert quest_problems(q) == [], q.title


def sample() -> Quest:
    return catalog("init")[0]


@pytest.mark.parametrize("field, value, reason", [
    ("setup", "sudo touch x", "no sudo"),
    ("solution", "curl http://x", "no network"),
    ("solution", "vim notes.txt", "no full-screen"),
    ("setup", "rm -rf ~ ", "never remove whole folders"),
    ("solution", "echo $ANSWER > chest/key", "cannot see ANSWER"),
    ("solution", "cat /opt/fsck/run/x", "machinery"),
])
def test_bad_quests_are_refused(field, value, reason):
    q = dataclasses.replace(sample(), **{field: value})
    assert any(reason in p for p in quest_problems(q)), quest_problems(q)


def test_secret_answers_come_from_setup_output_only():
    assert _answers("making ruins\nANSWER=4821\nANSWER_2=ruby\nnoise") == {"ANSWER": "4821", "ANSWER_2": "ruby"}


def test_parse_explains_what_is_missing():
    with pytest.raises(QuestError, match="'check' must be non-empty"):
        parse_quest({"title": "T", "story": "s", "goal": "g", "skill": "k", "setup": "x", "solution": "y"})


def test_commands_run_as_the_adventurer_with_limits():
    script = as_adventurer("ls -a", "/home/adventurer/quests/x", {"ANSWER": "a b"})
    assert script.startswith("runuser -u adventurer -- bash -c ")
    assert "ulimit -u 256" in script and "ANSWER='\"'\"'a b'\"'\"'" in script


@pytest.mark.parametrize("text, ok", [
    ("find . -name '*.txt' | xargs grep -n gold", True),
    ("sort runes.txt | uniq -c | sort -n | tail -1 > altar.txt", True),
    ("tar -xzf hoard.tgz && cat hoard/vault/gem.txt", True),
    ("for i in 1 2 3; do touch s$i; done", True),
    ("./golem.sh", True),
    ("vim notes.txt", False), ("sudo ls", False), ("less log", False),
    ("cat /opt/fsck/run/a.conf", False), (":(){ :|:& };:", False),
])
def test_adventure_allows_real_bash_but_not_what_breaks_the_game(text, ok):
    assert check_adventure(text).ok is ok


@pytest.mark.parametrize("text", ["quest", "hint", "skip", "coins", "cd hoard", "man tar", "help"])
def test_game_commands_are_handled_by_the_game(text):
    c = check_adventure(text)
    assert c.ok and c.local


def test_feedback_that_gives_the_answer_away_is_refused():
    from fsck.adventure import Prepared, feedback_leaks
    q = catalog("init")[0]
    p = Prepared(q, "/home/adventurer/quests/x", {"ANSWER": "4821"})
    assert feedback_leaks("The code is 4821, write it down.", p)
    assert not feedback_leaks("You wrote the code into the wrong file; read the goal again.", p)
    long_solution_line = next(l for l in q.solution.splitlines() if len(" ".join(l.split())) >= 12)
    assert feedback_leaks(f"Just run {long_solution_line}", p)


# ---------------------------------------------------------------- lessons before a quest

from fsck.adventure import Unit, commands_in, lesson_problems, parse_lesson, plain_lesson


def _unit(**kw):
    base = dict(title="Count", teaches=["wc"], concept="wc counts.", demo="wc -l gems.txt",
                task="Write the number of lines in gems.txt into n.txt.",
                setup="printf 'a\\nb\\n' > gems.txt", check='[ "$(cat n.txt)" = 2 ]',
                solution="wc -l < gems.txt > n.txt", hints=["wc counts", "wc -l counts lines"])
    base.update(kw)
    return base


def test_a_lesson_must_teach_every_command_the_quest_needs():
    lesson = parse_lesson({"title": "t", "units": [_unit()]}, covers=["wc", "find"])
    assert any("no unit teaches find" in p for p in lesson_problems(lesson))
    ok = parse_lesson({"title": "t", "units": [_unit(), _unit(title="Find", demo="find . -name '*.txt'",
                                                             solution="find . -name '*.txt' > list.txt",
                                                             check="[ -s list.txt ]")]}, covers=["wc", "find"])
    assert lesson_problems(ok) == []


def test_every_hand_written_quest_gets_a_plain_lesson_for_all_its_commands():
    for q in catalog():
        covers = commands_in(q.solution)
        lesson = plain_lesson(covers)
        assert [u.teaches[0] for u in lesson.units] == covers, q.title
        assert all(u.expect for u in lesson.units)


@pytest.mark.parametrize("text", ["lesson", "start"])
def test_lesson_and_start_are_game_commands(text):
    c = check_adventure(text)
    assert c.ok and c.local


def test_a_command_may_span_lines_inside_quotes():
    from fsck.adventure import solution_commands
    assert solution_commands("echo -e 'rune\nmap' > map.txt\ncat map.txt") == ["echo -e 'rune\nmap' > map.txt", "cat map.txt"]


def test_a_unit_may_need_no_practice_files():
    lesson = parse_lesson({"title": "t", "units": [_unit(setup="")]}, covers=["wc"])
    assert lesson.units[0].setup == "true"



def test_every_plain_example_uses_its_command():
    from fsck.adventure import PLAIN_EXAMPLES
    for cmd, example in PLAIN_EXAMPLES.items():
        assert cmd in commands_in(example), (cmd, example)


def test_a_goal_may_not_show_a_placeholder():
    q = dataclasses.replace(sample(), goal="Find the line 'The answer is $ANSWER' and write the number into x.")
    assert any("placeholder" in p for p in quest_problems(q))


def test_quoted_text_never_becomes_a_command():
    # A lesson once taught "Q": quoted text had been replaced by the word Q.
    assert commands_in('x="$(cat a.txt)"; echo "$x"') == ["cat", "echo"]
    assert commands_in('echo "$(base64 -d secret.b64)" > out.txt') == ["echo", "base64"]
    assert commands_in("grep 'a b' f | wc -l") == ["grep", "wc"]


def test_outside_the_task_folder():
    from fsck.adventure import outside
    f = "/home/adventurer/practice/q/unit-2"
    assert outside("/home/adventurer/practice/q/unit-1", f)
    assert outside("/home/adventurer/practice/q/unit-22", f)
    assert not outside(f, f) and not outside(f + "/", f) and not outside(f + "/scrolls", f)
    assert not outside(None, f)
