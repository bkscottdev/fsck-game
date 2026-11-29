"""Challenge checking and building. Run locally."""

import dataclasses
import json

import pytest

from fsck import config
from fsck.challenge import CACHE_DIR, build_job, cached, parse_spec, retarget, validate

ALL = set(config.VAULT_FILES)


def spec(n, **changes):
    s = cached(n)[0]
    return dataclasses.replace(s, **changes)


def threat(s, i=0, **changes):
    ts = list(s.threats)
    ts[i] = dataclasses.replace(ts[i], **changes)
    return dataclasses.replace(s, threats=tuple(ts))


@pytest.mark.parametrize("n", range(1, config.ROUNDS + 1))
def test_every_cached_round_is_valid(n):
    assert cached(n), f"no cached challenge for round {n}"
    for s in cached(n):
        assert validate(s, config.difficulty(n), ALL) == []


def problems(s, n):
    return " | ".join(validate(s, config.difficulty(n), ALL))


@pytest.mark.parametrize("make, n, reason", [
    (lambda: spec(1, decoys=spec(2).decoys), 1, "at most 0 decoys"),
    (lambda: threat(spec(1), room="/srv"), 1, "'lair', which is not unlocked"),
    (lambda: spec(3, decoys=(dataclasses.replace(spec(3).decoys[0], name="gnawer"),) + spec(3).decoys[1:]), 3, "'lookalike'"),
    (lambda: threat(spec(1), payload="shred -u /etc/passwd"), 1, "must act on /etc/fstab"),
    (lambda: threat(spec(1), payload="rm -rf /"), 1, "payload refused"),
    (lambda: threat(spec(1), name="ls"), 1, "not a real command"),
    (lambda: threat(spec(3), room="/usr/share"), 3, "is not allowed"),
    (lambda: threat(spec(3), room="/opt/fsck/x"), 3, "cannot be entered"),
    (lambda: spec(1, solution=("cd /etc", "cat .corruptor")), 1, "never kills $THREAT_1"),
    (lambda: spec(3, solution=("cd /etc", "kill $THREAT_1")), 3, "stands in /var/tmp/fsck/den"),
    (lambda: spec(5, solution=("cd /etc", "kill $THREAT_1")), 5, "before its guardian"),
    (lambda: spec(7, solution=("cd /etc", "kill -9 $THREAT_1", "cd /var/tmp/fsck/hole", "kill $THREAT_2")), 7, "needs kill -USR1"),
    (lambda: spec(7, after_launch=("echo $THREAT_2 > /etc/.nibbler",)), 7, "no clue names the signal"),
    (lambda: spec(1, after_launch=("echo x > /etc/passwd",)), 1, "touches a vault file directly"),
    (lambda: spec(1, after_launch=("echo $DECOY_1 > /etc/.x",)), 1, "$DECOY_1 does not exist"),
    (lambda: spec(1, solution=("cat /opt/fsck/run/x.conf", "cd /etc", "kill $THREAT_1")), 1, "would be refused"),
])
def test_bad_challenges_are_refused_with_the_reason(make, n, reason):
    assert reason in problems(make(), n)


def test_gone_target_is_refused_then_retargeted():
    s = spec(1)
    present = ALL - {"fstab"}
    assert "already gone" in " ".join(validate(s, config.difficulty(1), present))
    moved = retarget(s, present)
    assert moved.threats[0].target in present and moved.threats[0].payload.endswith(moved.threats[0].target)
    assert validate(moved, config.difficulty(1), present) == []


def test_three_threats_with_two_files_left_may_share():
    s = retarget(spec(9), {"fstab", "group"})
    assert {t.target for t in s.threats} == {"fstab", "group"}
    assert validate(s, config.difficulty(9), {"fstab", "group"}) == []


def test_parse_reports_what_is_wrong():
    from fsck.challenge import ChallengeError
    raw = json.loads((CACHE_DIR / "round01-a.json").read_text())
    del raw["threats"]
    with pytest.raises(ChallengeError, match="'threats' must be a non-empty list"):
        parse_spec(raw)
    with pytest.raises(ChallengeError, match="not JSON"):
        parse_spec("{")


def test_job_script_starts_everything_and_hides_which_is_real():
    s = spec(7)
    job = build_job(s, 30, job_id="abcd", seed=1)
    assert len(job.all_tokens) == 2 + 1 + len(s.decoys)               # threats + one warden + decoys
    assert job.threat_tokens < job.all_tokens
    assert "chown 0:$AGENT_GID /etc/fstab && chmod 664 /etc/fstab" in job.script
    assert "AGENT_GID=$(getent passwd agent | cut -d: -f4)" in job.script
    assert job.script.count("ROLE=decoy") == len(s.decoys)
    assert "ROLE=warden" in job.script and "SIGNAL=USR1" in job.script
    assert "D=$((EPOCHSECONDS + 30))" in job.script
    assert job.script.rstrip().endswith("wait")
    assert job.clue_paths == ["/etc/.watcher", "/etc/.nibbler"]


def test_start_order_is_shuffled():
    s = spec(6)
    orders = {tuple(l for l in build_job(s, 30, seed=k).script.splitlines() if l.startswith("( cd")) for k in range(6)}
    assert len(orders) > 1


def test_a_clue_that_names_nothing_is_refused():
    s = dataclasses.replace(spec(1), after_launch=("echo look > /etc/.corruptor",))
    assert "no clue names $THREAT_1" in problems(s, 1)


def test_clues_must_start_in_the_vault():
    s = dataclasses.replace(spec(3), after_launch=("echo $THREAT_1 > /var/tmp/fsck/.gnawer",))
    assert "no clue in /etc" in problems(s, 3)


def test_from_round_four_a_room_is_enough():
    assert "no clue names" not in problems(spec(4), 4)
