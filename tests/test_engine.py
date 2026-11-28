"""Rounds, judging, lives and crashes, against a pretend world. Run locally."""

import asyncio
import json
from dataclasses import dataclass, field

import pytest

from fsck import config
from fsck.controller import Controller
from fsck.engine import Engine, RunState, baseline_of, judge, load_progress, save_progress
from fsck.protocol import parse_report
from fsck.shell import Shell
from tests.fakes import FakeBackend, FakeClock, edit_report, fixture, set_vault_file

# ---------------------------------------------------------------- judging

VAULT = parse_report(fixture("report_etc.json")).vault
BASE = baseline_of(VAULT)


def vault_with(**changes):
    raw = json.loads(fixture("report_etc.json"))
    for f in raw["vault"]["files"]:
        if f["name"] in changes:
            f.update(changes[f["name"]])
    return parse_report(json.dumps(raw)).vault


def test_untouched_vault_loses_nothing():
    assert judge(BASE, VAULT, ("passwd", "fstab")) == []


def test_changed_or_gone_file_is_lost():
    v = vault_with(passwd={"sha256": "0" * 64}, fstab={"exists": False, "sha256": None})
    assert judge(BASE, v, ("passwd", "fstab", "group")) == ["passwd", "fstab"]


def test_only_targets_are_judged():
    v = vault_with(passwd={"sha256": "0" * 64})
    assert judge(BASE, v, ("fstab",)) == []


def test_file_already_gone_at_round_start_is_not_lost_again():
    base = dict(BASE, fstab=None)
    v = vault_with(fstab={"exists": False, "sha256": None})
    assert judge(base, v, ("fstab",)) == []


def test_unreadable_vault_cannot_be_judged():
    assert judge(BASE, None, ("passwd",)) is None


def test_without_fingerprints_only_gone_counts():
    raw = json.loads(fixture("report_etc.json"))
    raw["vault"]["fingerprints"] = False
    for f in raw["vault"]["files"]:
        f["sha256"] = None
    raw["vault"]["files"][1]["exists"] = False
    v = parse_report(json.dumps(raw)).vault
    gone = raw["vault"]["files"][1]["name"]
    assert judge(BASE, v, config.VAULT_FILES) == [gone]


# ---------------------------------------------------------------- run state

def test_clean_round_counts_as_cleared():
    s = RunState()
    assert s.end_round([]) is False
    assert (s.round, s.rounds_cleared) == (2, 1)


def test_lost_round_moves_on_without_clearing():
    s = RunState()
    s.end_round(["fstab"])
    assert (s.round, s.rounds_cleared, s.lost_since_crash) == (2, 0, ["fstab"])


def test_third_lost_file_calls_for_the_crash_and_the_round_is_replayed():
    s = RunState(round=4, lost_since_crash=["fstab", "group"])
    assert s.end_round(["passwd"]) is True
    assert s.round == 4
    s.crash("linker destroyed", "restored")
    assert (s.lives, s.lost_since_crash, s.round) == (2, [], 4)
    assert s.results[-1].crashed


def test_last_life_ends_the_run():
    s = RunState(lives=1)
    s.crash("x", "restored")
    assert s.status == "over"


def test_clearing_the_last_round_wins():
    s = RunState(round=config.ROUNDS)
    s.end_round([])
    assert s.status == "won" and s.score == (1, 3)


def test_score_counts_files_never_lost():
    s = RunState()
    s.end_round(["fstab"])
    s.crash("x", "restored")
    s.end_round(["fstab"])
    assert s.score == (0, 2)


def test_progress_round_trips_and_finished_runs_are_not_resumed(tmp_path):
    path = tmp_path / "progress.json"
    s = RunState(round=3, lives=2, ever_lost=["fstab"])
    s.end_round(["group"])
    save_progress(path, s)
    back = load_progress(path)
    assert back == s
    s.status = "over"
    save_progress(path, s)
    assert load_progress(path) is None
    assert load_progress(tmp_path / "missing.json") is None


# ---------------------------------------------------------------- the engine

@dataclass
class ScriptedChallenge:
    """Does whatever the test says at launch."""
    targets: tuple = ("fstab",)
    time_limit_s: float = 10.0
    launch_after_s: float = 1.0
    title: str = "scripted"
    pids: set = field(default_factory=set)
    on_launch: object = None
    cleaned: bool = False

    async def launch(self, shell):
        if self.on_launch:
            self.on_launch()
        return set(self.pids)

    async def cleanup(self, shell):
        self.cleaned = True

    def alive(self, report):
        if not self.pids or report.procs is None:
            return None
        return bool({p.pid for p in report.procs} & self.pids)


def make_engine(challenge, backend=None, state=None, tmp_path=None):
    clock = FakeClock()
    backend = backend or FakeBackend()
    backend.clock = clock

    async def rebuild():
        backend.alive = True
        backend.exit_code = 0

    controller = Controller(backend=backend, rebuild=rebuild, clock=clock, sleep=clock.sleep)
    events = []

    async def make(n, diff, st, report):
        return challenge

    engine = Engine(controller=controller, shell=Shell(backend), make_challenge=make,
                    on_event=lambda kind, msg: events.append((kind, msg)),
                    progress_path=(tmp_path / "progress.json") if tmp_path else None,
                    state=state or RunState(), intermission_s=0, clock=clock, sleep=clock.sleep,
                    lessons_on=False)
    return engine, backend, events, clock


async def test_quiet_round_is_cleared_after_the_time_limit(tmp_path):
    ch = ScriptedChallenge()
    engine, _, events, _ = make_engine(ch, tmp_path=tmp_path)
    await engine.play_round()
    assert engine.state.round == 2 and engine.state.rounds_cleared == 1
    assert ch.cleaned and ("held", "Round 1: the vault held.") in events
    assert load_progress(tmp_path / "progress.json").round == 2


async def test_file_destroyed_during_the_round_is_lost():
    backend = FakeBackend()
    ch = ScriptedChallenge(on_launch=lambda: set_vault_file(backend, "fstab", exists=False))
    engine, _, events, _ = make_engine(ch, backend)
    await engine.play_round()
    assert engine.state.lost_since_crash == ["fstab"] and engine.state.rounds_cleared == 0
    assert any(kind == "lost" for kind, _ in events)


async def test_round_ends_early_when_every_threat_is_gone():
    ch = ScriptedChallenge(pids={4242}, time_limit_s=60)     # 4242 is not in the fixture's process list
    engine, _, events, clock = make_engine(ch)
    start = clock.now
    await engine.play_round()
    assert clock.now - start < 5
    assert ("held", "Round 1: the vault held.") in events


async def test_third_loss_bricks_the_world_then_it_is_restored_with_a_whole_vault():
    backend = FakeBackend()

    def brick_kills_world(script):
        if config.LINKER_PATH in script:
            backend.alive = False

    backend.on_exec = brick_kills_world
    ch = ScriptedChallenge(targets=("passwd",), on_launch=lambda: set_vault_file(backend, "passwd"))
    state = RunState(round=5, lost_since_crash=["fstab", "group"], ever_lost=["fstab", "group"])
    engine, _, events, _ = make_engine(ch, backend, state)
    await engine.play_round()
    kinds = [k for k, _ in events]
    assert kinds.index("brick") < kinds.index("crash") < kinds.index("restored")
    assert backend.restores == ["v1"]                                   # the round's checkpoint
    assert any(config.PRISTINE_VAULT_DIR in e for e in backend.execs)   # vault reinstalled
    assert (engine.state.lives, engine.state.round, engine.state.lost_since_crash) == (2, 5, [])


async def test_world_dying_mid_round_is_a_crash():
    backend = FakeBackend()
    ch = ScriptedChallenge(on_launch=lambda: setattr(backend, "exit_code", 1))   # e.g. passwd gone
    engine, _, events, _ = make_engine(ch, backend)
    await engine.play_round()
    assert engine.state.lives == config.LIVES - 1 and engine.state.round == 1
    assert ch.cleaned


async def test_full_run_of_quiet_rounds_is_won():
    engine, _, events, _ = make_engine(ScriptedChallenge())
    state = await engine.run()
    assert state.status == "won" and state.score == (config.ROUNDS, 3)
    assert events[-1][0] == "won"


def test_vault_reinstall_does_not_depend_on_passwd_or_group():
    from fsck.provision import restore_vault_script
    script = restore_vault_script()
    assert "-o root" not in script and "-g root" not in script and "-o 0 -g 0" in script
    assert script.index("/etc/passwd") < script.index("/etc/fstab")
    assert script.index("/etc/group") < script.index("/etc/fstab")


async def test_failed_vault_reinstall_rebuilds_the_world():
    backend = FakeBackend(fails=lambda s: config.PRISTINE_VAULT_DIR in s)
    ch = ScriptedChallenge(on_launch=lambda: setattr(backend, "exit_code", 1))
    engine, _, events, _ = make_engine(ch, backend)
    rebuilt = []
    original = engine.controller.rebuild

    async def counting_rebuild():
        rebuilt.append(1)
        await original()

    engine.controller.rebuild = counting_rebuild
    await engine.play_round()
    assert rebuilt and any("Rebuilding the world" in m for _, m in events)
    assert engine.state.results[-1].recovery == "rebuilt"


async def test_run_waits_for_the_player_after_a_crash():
    backend = FakeBackend()
    ch = ScriptedChallenge(on_launch=lambda: setattr(backend, "exit_code", 1))
    engine, _, events, _ = make_engine(ch, backend)
    order = []

    async def player_reads_the_screen():
        order.append(("continue", [k for k, _ in events]))

    engine.after_crash = player_reads_the_screen
    await engine.play_round()
    seen = order[0][1]
    assert "restored" in seen and seen[-1] == "init"   # waited after the world was back and Init said so


async def test_attack_that_fails_to_start_replays_the_round_without_penalty():
    from fsck.protocol import WorldUnreachable

    class FailsToStart(ScriptedChallenge):
        async def launch(self, shell):
            raise WorldUnreachable("handshake timed out")

    ch = FailsToStart()
    engine, _, events, _ = make_engine(ch)
    await engine.play_round()
    assert engine.state.lives == config.LIVES and engine.state.round == 1
    assert ch.cleaned and any(k == "relaunch" for k, _ in events)



async def test_connection_trouble_alone_is_not_a_crash():
    backend = FakeBackend()
    ch = ScriptedChallenge(on_launch=lambda: setattr(backend, "alive", False), time_limit_s=10)
    engine, _, events, _ = make_engine(ch, backend)
    await engine.play_round()
    assert engine.state.lives == config.LIVES                 # 10 s of silence: no life lost
    assert not any(k == "crash" for k, _ in events)


async def test_threats_lost_with_a_dropped_connection_replay_the_round():
    class Drops(ScriptedChallenge):
        dropped = True

        def alive(self, report):
            return False

    ch = Drops()
    engine, _, events, _ = make_engine(ch)
    await engine.play_round()
    assert engine.state.round == 1 and engine.state.rounds_cleared == 0 and engine.state.lives == config.LIVES
    assert any(k == "relaunch" for k, _ in events) and not any(k == "held" for k, _ in events)


async def test_init_reacts_to_what_happens_in_the_round():
    import types
    backend = FakeBackend()

    def procs(raw, keep):
        raw["procs"] = [p for p in raw["procs"] if "/opt/fsck/bin/" not in p["args"]]
        for pid, name, tok in keep:
            raw["procs"].append({"pid": pid, "ppid": 1, "comm": name, "state": "S", "uid": 0, "cwd": "/etc",
                                 "tree": "fsck-launcher", "args": f"/bin/bash /opt/fsck/bin/{name} {tok}"})

    class Watched(ScriptedChallenge):
        job = types.SimpleNamespace(target_of={"aaaa": "fstab"}, threat_tokens={"aaaa"}, all_tokens={"aaaa", "bbbb"})

        def token_of(self, p):
            tok = p.args.rsplit(" ", 1)[-1]
            return tok if p.is_attack and tok in self.job.all_tokens else None

        def kind_of(self, tok):
            return "threat" if tok == "aaaa" else "decoy"

        def secrets(self):
            return set(), set()

        def alive(self, report):
            return any(self.token_of(p) == "aaaa" for p in report.procs)

    ch = Watched(time_limit_s=30, on_launch=lambda: edit_report(
        backend, lambda raw: procs(raw, [(901, "biter", "aaaa"), (902, "idler", "bbbb")])))
    engine, _, events, clock = make_engine(ch, backend)
    # One step per pause: intermission, launch delay, then the round's reads.
    steps = iter([lambda: None, lambda: None, lambda: None,                                     # first read sees both
                  lambda: edit_report(backend, lambda raw: procs(raw, [(901, "biter", "aaaa")])),   # decoy killed
                  lambda: edit_report(backend, lambda raw: procs(raw, []))])                         # threat killed
    original = clock.sleep

    async def sleep(seconds):
        await original(seconds)
        next(steps, lambda: None)()
        await asyncio.sleep(0)

    engine.sleep = sleep
    await engine.play_round()
    for _ in range(20):
        await asyncio.sleep(0)
    said = [m for k, m in events if k == "init"]
    assert any("harmless" in m for m in said), said
    assert any("That was the last" in m for m in said), said
    assert any(m.startswith("Init: Something new stands in /etc") for m in said), said



async def test_round_ends_with_agent_then_init_in_order_before_moving_on():
    ch = ScriptedChallenge()
    engine, _, events, _ = make_engine(ch)

    async def slow_agent(event, **ctx):
        await asyncio.sleep(0.05)          # slower than Init: order must still hold
        return "You got lucky."

    engine.agent_voice = slow_agent
    await engine.play_round()
    kinds = [(k, m) for k, m in events]
    held = kinds.index(("held", "Round 1: the vault held."))
    assert kinds[held + 1] == ("taunt", "agent: You got lucky.")
    assert kinds[held + 2][0] == "init"                 # all shown before play_round returned
