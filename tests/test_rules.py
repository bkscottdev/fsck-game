"""Allowed and refused commands, for the player and the antagonist. Run locally."""

import pytest

from fsck.rules import AGENT_RULES, PLAYER_RULES, check_agent_line, check_player, help_lines

# ---------------------------------------------------------------- player: allowed

ALLOWED = {
    "ls": "ls",
    "ls -la": "ls -la",
    "ls -a /etc": "ls -a /etc",
    "ls -l /proc/1234/cwd": "ls -l /proc/1234/cwd",
    "cat .corruptor": "cat .corruptor",
    "cat 'with space'": "cat 'with space'",
    "head -n 5 passwd": "head -n 5 passwd",
    "tail -3 passwd": "tail -3 passwd",
    "stat passwd": "stat passwd",
    "ps": "ps",
    "ps aux": "ps aux",
    "ps -eo pid,comm,args": "ps -eo pid,comm,args",
    "ps -p 1": "ps -p 1",
    "ps aux | grep sleep": "ps aux | grep sleep",
    "ps -ef | grep -v root": "ps -ef | grep -v root",
    "kill 1234": "kill 1234",
    "kill -9 1234": "kill -9 1234",
    "kill -TERM 1234 1235": "kill -TERM 1234 1235",
    "kill -s KILL 1234": "kill -s KILL 1234",
    "lsof +D .": "lsof +D .",
    "lsof -p 99": "lsof -p 99",
    "fuser -v .": "fuser -v .",
    "chmod 644 passwd": "chmod 644 passwd",
    "chmod g-w passwd group": "chmod g-w passwd group",
    "chmod 644 *": "chmod 644 *",
    "chown root:root passwd": "chown root:root passwd",
    "chown root:root *": "chown root:root *",
    "readlink /proc/77/cwd": "readlink /proc/77/cwd",
    "grep root passwd": "grep root passwd",
    "pwd": "pwd",
    "id": "id",
}


@pytest.mark.parametrize("text, command", ALLOWED.items())
def test_allowed(text, command):
    c = check_player(text)
    assert c.ok, c.message
    assert c.command == command


def test_glob_stays_unquoted_but_odd_names_are_quoted():
    assert check_player("cat *.conf").command == "cat *.conf"
    assert check_player("cat 'a;b'").command == "cat 'a;b'"


@pytest.mark.parametrize("text", ["cd etc", "cd ..", "cd", "help"])
def test_local_commands_are_left_to_the_game(text):
    c = check_player(text)
    assert c.ok and c.local


# ---------------------------------------------------------------- player: refused

REFUSED = {
    # spec: pkill / killall / kill -9 -1 / whole-directory seals are not allowed
    "pkill sleep": "pkill kills every process whose name matches",
    "killall sleep": "killall kills every process",
    "kill -9 -1": "whole group of processes",
    "kill 0": "every process in your own group",
    "kill 1": "init",
    "kill abc": "not a process ID",
    "kill -WINCH 22": "not a signal fsck allows",
    "kill": "needs a process ID",
    "chmod -R 644 /etc": "whole tree",
    "chmod 644 /etc/passwd": "room you are standing in",
    "chmod 644 ../passwd": "room you are standing in",
    "chmod 999 passwd": "is not a mode",
    "chown -R root /etc": "whole tree",
    "chown root:root /etc/passwd": "room you are standing in",
    "chattr +i passwd": "Seal a file with chown root:root",
    "rm passwd": "rm deletes files",
    "ls; rm -rf /": "one command at a time",
    "ls && id": "one command at a time",
    "sleep 9 &": "background",
    "cat passwd > x": "Writing files",
    "cat $(echo passwd)": "run a second command",
    "cat $HOME": "Variables",
    "ps aux | sh": "only into grep",
    "ps | grep a | grep b": "Only one |",
    "ls |": "both sides",
    "vim passwd": "not a command fsck knows",
    "cat 'unclosed": "quote is not closed",
    "": "Type a command",
    "ps -x": "allowed forms",
    "ls --color": "not a flag",
}


@pytest.mark.parametrize("text, reason", REFUSED.items())
def test_refused_with_a_reason(text, reason):
    c = check_player(text)
    assert not c.ok
    assert reason in c.message
    assert c.message                     # never a refusal with no explanation


def test_refusal_shows_how_to_use_the_command():
    c = check_player("kill -9 -1")
    assert "Try: kill <pid>" in c.message


def test_every_rule_has_usage_and_appears_in_help():
    text = "\n".join(help_lines())
    for rule in PLAYER_RULES.values():
        assert rule.usage and rule.summary
        assert rule.name in text


def test_every_usage_example_is_itself_allowed():
    """The hints must never suggest a command that would be refused."""
    for rule in PLAYER_RULES.values():
        for example in rule.usage:
            filled = (example.replace("<pid>", "1234").replace("<file>", "passwd")
                      .replace("<name>", "etc").replace("<dir>", ".").replace("<command>", "kill"))
            assert check_player(filled).ok, (example, check_player(filled).message)


# ---------------------------------------------------------------- antagonist

AGENT_OK = {
    "sleep 999": "sleep 999",
    "shred -u /etc/passwd": "shred -u /etc/passwd",
    "truncate -s 0 /etc/group": "truncate -s 0 /etc/group",
    "chmod 664 /etc/passwd": "chmod 664 /etc/passwd",
    "chown root:agent /etc/passwd": "chown root:agent /etc/passwd",
    "touch /etc/.corruptor": "touch /etc/.corruptor",
    "echo $THREAT_1 > /etc/.corruptor": "echo $THREAT_1 > /etc/.corruptor",
    "echo 'stop with TERM' > /etc/.hint": "echo 'stop with TERM' > /etc/.hint",
    "mkdir /var/tmp/fsck/lair": "mkdir /var/tmp/fsck/lair",
    "cp /etc/fstab /var/tmp/fsck/fstab.bak": "cp /etc/fstab /var/tmp/fsck/fstab.bak",
}


@pytest.mark.parametrize("line, command", AGENT_OK.items())
def test_agent_allowed(line, command):
    c = check_agent_line(line)
    assert c.ok, c.message
    assert c.command == command


@pytest.mark.parametrize("line, reason", {
    "rm -rf /": "not an allowed challenge command",
    "shred -u /usr/bin/ls": "/usr is off limits",
    "shred -u /opt/fsck/reporter.sh": "/opt/fsck is off limits",
    "chmod 777 /home/sprite/x": "may only touch",
    "shred -u /etc/../usr/lib/libc.so.6": ".. is not allowed",
    "sleep 5; shred -u /etc/passwd": "one simple command per line",
    "cat /etc/passwd > /etc/x": "not allowed in challenge lines",
    "echo $(id) > /etc/x": "command substitution",
    "echo $HOME > /etc/x": "only variables allowed",
    "sleep 5 &": "one simple command per line",
    "shred passwd": "must be absolute",
}.items())
def test_agent_refused(line, reason):
    c = check_agent_line(line)
    assert not c.ok and reason in c.message


def test_agent_and_player_rules_are_separate():
    assert "kill" not in AGENT_RULES and "shred" not in PLAYER_RULES


# ---------------------------------------------------------------- kill protection

from fsck.protocol import Proc
from fsck.rules import kill_refusal, kill_targets


def _p(pid, comm, tree):
    args = f"/bin/bash /opt/fsck/bin/{comm} 9c1e" if tree == "fsck-launcher" else comm
    return Proc(pid=pid, ppid=0, comm=comm, state="S", uid=0, cwd=None, tree=tree, args=args)


PROCS = (_p(1, "tini", "tini"), _p(2, "tail", "tini"), _p(50, "sleep", "fsck-launcher"), _p(60, "bash", "sudo"))


@pytest.mark.parametrize("command, pids", [("kill 50", [50]), ("kill -9 50 51", [50, 51]), ("kill -s TERM 50", [50])])
def test_kill_targets(command, pids):
    assert kill_targets(command) == pids


def test_threats_may_be_killed():
    assert kill_refusal([50], PROCS) is None
    assert kill_refusal([999], PROCS) is None          # unknown: kill reports it itself


@pytest.mark.parametrize("pid, reason", [(2, "keeps this machine running"), (60, "fsck itself")])
def test_world_and_fsck_processes_are_protected(pid, reason):
    assert reason in kill_refusal([50, pid], PROCS)


def test_unreadable_process_table_refuses():
    assert "cannot be read" in kill_refusal([50], None)



@pytest.mark.parametrize("text", ["man kill", "kill --help", "ls --help"])
def test_man_and_help_flag_open_the_spell_book(text):
    c = check_player(text)
    assert c.ok and c.local and c.name == "man"


def test_every_command_has_a_spell_book_page():
    from fsck.rules import manual_page
    for name, rule in PLAYER_RULES.items():
        page = manual_page(name)
        assert rule.page and page[0].startswith(name)
    assert manual_page("vim") is None



def test_the_launchers_own_processes_cannot_be_killed():
    job = Proc(pid=70, ppid=69, comm="bash", state="S", uid=0, cwd="/", tree="fsck-launcher",
               args="bash /opt/fsck/run/abcd.sh")
    assert "fsck itself" in kill_refusal([70], (job,))
    assert job.is_plumbing and not job.is_attack


@pytest.mark.parametrize("command, simple", [
    ("fuser -v .", True), ("lsof +D .", True), ("kill 1234", True), ("ls -a", True),
    ("ps aux | grep x", False), ("cd etc", False), (": > /usr/lib/ld", False), ("install a b && install c d", False),
])
def test_simple_commands_take_over_the_shell(command, simple):
    from fsck.shell import _can_exec
    assert _can_exec(command) is simple
