"""The antagonist's prompt, checks and fallback, with a pretend model. Run locally."""

import asyncio

import pytest

from fsck import antagonist, config
from fsck.antagonist import Attempt, build_prompt, make_antagonist, solution_problems, spells_by
from fsck.challenge import cached
from fsck.protocol import parse_report
from tests.fakes import fixture

ALL = set(config.VAULT_FILES)


def test_prompt_states_the_rounds_rules():
    diff = config.difficulty(3)
    system = build_prompt(diff, {"fstab", "group"}, ["Old Title"], cached(3)[0])[0]["content"]
    assert "Exactly 1 threat(s); at most 2 decoys." in system
    assert "lair:" in system and "respawn:" not in system and "warden:" not in system   # only unlocked ones
    assert "fstab, group" in system and "passwd" not in system.split("still present:")[1].split(".")[0]
    for spell in spells_by(3):
        assert spell in system
    assert "Old Title" in system and '"title": "The den"' in system                     # example + used titles


def test_round_one_prompt_keeps_threats_in_the_vault():
    system = build_prompt(config.difficulty(1), ALL, [], cached(1)[0])[0]["content"]
    assert "threats, decoys, guards AND clue files all stay in /etc this round" in system


def test_solutions_must_use_learned_spells():
    spec = cached(7)[0]                           # uses kill -USR1, taught before round 7
    assert solution_problems(spec, 7) == []
    assert any("not learned by round 3" in p for p in solution_problems(spec, 3))


def report():
    return parse_report(fixture("report_etc.json"))


async def test_a_good_model_challenge_is_used(monkeypatch, tmp_path):
    monkeypatch.setattr(antagonist, "GENERATED_DIR", tmp_path)
    spec = cached(2)[0]

    async def model(diff, present, used, settings, **kw):
        return Attempt(diff.round, True, 0.1, [], spec)

    monkeypatch.setattr(antagonist, "write_challenge", model)
    notes = []
    make = make_antagonist(lambda: None, settings=None, on_note=notes.append)
    ch = await make(2, config.difficulty(2), None, report())
    assert ch.spec.title == spec.title and notes == []
    assert list(tmp_path.glob("round02-*.json"))                       # kept for later


async def test_a_rejected_or_slow_model_falls_back_to_a_prepared_challenge(monkeypatch, tmp_path):
    monkeypatch.setattr(antagonist, "GENERATED_DIR", tmp_path)

    async def bad(diff, present, used, settings, **kw):
        return Attempt(diff.round, False, 0.1, ["solution never kills $THREAT_1"])

    monkeypatch.setattr(antagonist, "write_challenge", bad)
    notes = []
    make = make_antagonist(lambda: None, settings=None, on_note=notes.append)
    ch = await make(1, config.difficulty(1), None, report())
    assert ch.spec.title == cached(1)[0].title
    assert notes == ["the antagonist's challenge did not pass the checks"]


async def test_the_next_round_is_written_ahead(monkeypatch, tmp_path):
    monkeypatch.setattr(antagonist, "GENERATED_DIR", tmp_path)
    asked = []

    async def model(diff, present, used, settings, **kw):
        asked.append(diff.round)
        return Attempt(diff.round, True, 0.1, [], cached(diff.round)[0])

    monkeypatch.setattr(antagonist, "write_challenge", model)
    make = make_antagonist(lambda: None, settings=None)
    await make(1, config.difficulty(1), None, report())
    await asyncio.sleep(0)
    assert asked == [1, 2]


async def test_busy_model_is_retried_then_succeeds(monkeypatch):
    from fsck import llm
    calls = []

    async def chat(messages, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise llm.LLMError("HTTP 429", "the antagonist's model was busy", retryable=True, retry_after=0.01)
        return llm.Reply("{}", "m", "Groq", 0.1)

    monkeypatch.setattr(llm, "chat", chat)
    reply = await llm.chat_with_retries([], settings=None)
    assert reply.provider == "Groq" and len(calls) == 3


async def test_note_is_plain_words_not_raw_errors(monkeypatch, tmp_path):
    from fsck import llm
    monkeypatch.setattr(antagonist, "GENERATED_DIR", tmp_path)

    async def busy(*a, **kw):
        raise llm.LLMError('HTTP 429: {"error": ...}', "the antagonist's model was busy", retryable=False)

    monkeypatch.setattr(antagonist, "chat_with_retries", busy)
    notes = []
    make = make_antagonist(lambda: None, settings=None, on_note=notes.append)
    await make(1, config.difficulty(1), None, report())
    assert notes == ["the antagonist's model was busy"]


@pytest.mark.parametrize("raw, shown", [
    ("shadow_walker", "Shadow Walker"), ("vault-breach", "Vault Breach"), ("The Quiet Shredder", "The Quiet Shredder"),
    ("darkness falls", "Darkness Falls"), ("  Two  liars ", "Two liars"),
])
def test_titles_are_tidied_for_the_player(raw, shown):
    from fsck.antagonist import tidy_title
    assert tidy_title(raw) == shown


def test_round_two_keeps_decoys_and_clues_in_the_vault():
    import dataclasses as dc
    from fsck.challenge import Decoy, validate
    s = cached(2)[0]
    outside = dc.replace(s, decoys=(Decoy("idler", "/tmp"),) + s.decoys[1:])
    assert "decoy 1 standing outside the vault uses 'lair'" in " ".join(validate(outside, config.difficulty(2), ALL))
    clue = dc.replace(s, after_launch=("echo $THREAT_1 > /var/tmp/fsck/.shredder.pid",))
    assert "outside /etc" in " ".join(validate(clue, config.difficulty(2), ALL))


@pytest.mark.parametrize("line, fixed", [
    ("echo The threat's lair is in /var/tmp/fsck/burrow > /etc/.trail",
     "echo 'The threat'\"'\"'s lair is in /var/tmp/fsck/burrow' > /etc/.trail"),
    ("echo 'a note waits in /var/tmp/fsck' > /etc/.help", "echo 'a note waits in /var/tmp/fsck' > /etc/.help"),
    ("echo $THREAT_1 > /etc/.pid", "echo $THREAT_1 > /etc/.pid"),
])
def test_clue_text_is_quoted_properly(line, fixed):
    from fsck.antagonist import tidy_clue
    from fsck.rules import check_agent_line
    assert tidy_clue(line) == fixed
    assert check_agent_line(tidy_clue(line)).ok
