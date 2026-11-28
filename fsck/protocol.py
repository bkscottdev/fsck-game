"""The reporter's JSON format, and the interface every world backend provides.

The format is fixed here (schema 1). world/reporter.sh writes it; everything
else in the game reads it through parse_report(). A section the reporter could
not read is None, never missing: the screen turns each None into a defined
in-world effect (a dark room, invisible monsters, dead meters).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal, Protocol

SCHEMA = 1

# Top-of-tree command names (see reporter.sh, "tree").
WORLD_TREE = "tini"
LAUNCHER_TREE = "fsck-launcher"
RUNNER_DIR = "/opt/fsck/bin/"   # every attack process runs a program from here

EntryType = Literal["dir", "file", "other"]


class ReportError(ValueError):
    """The reporter's output could not be understood."""


@dataclass(frozen=True)
class Entry:
    name: str
    type: EntryType
    link: bool
    exec: bool
    hidden: bool
    perms: str | None   # "rw-r--r--", None if stat is unavailable
    owner: str | None
    group: str | None
    uid: int | None
    gid: int | None
    size: int | None


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int | None
    comm: str
    state: str
    uid: int | None
    cwd: str | None     # None when root may not read it (non-root processes)
    tree: str           # command name at the top of this process's tree
    args: str

    @property
    def is_attack(self) -> bool:
        """A threat, guardian, warden or decoy: they all run /opt/fsck/bin/<name>.
        Checked by program, not by tree: an orphaned threat is adopted by PID 1.
        The launcher's own processes (its sudo and the job script) are fsck's
        machinery, not something the player can act on."""
        return RUNNER_DIR in self.args

    @property
    def is_plumbing(self) -> bool:
        """An exec session the engine itself opened; never shown on screen."""
        return not self.is_attack and self.tree != WORLD_TREE


@dataclass(frozen=True)
class Meters:
    disk_pct: float | None
    load1: float | None
    mem_pct: float | None


@dataclass(frozen=True)
class VaultFile:
    name: str
    exists: bool
    sha256: str | None
    perms: str | None
    owner: str | None
    group: str | None
    uid: int | None
    gid: int | None
    size: int | None


@dataclass(frozen=True)
class Vault:
    path: str
    fingerprints: bool  # False when sha256sum is unavailable
    files: tuple[VaultFile, ...]

    def file(self, name: str) -> VaultFile | None:
        return next((f for f in self.files if f.name == name), None)


@dataclass(frozen=True)
class Report:
    schema: int
    time: int
    cwd: str
    cwd_exists: bool
    truncated: bool
    entries: tuple[Entry, ...] | None
    procs: tuple[Proc, ...] | None
    meters: Meters | None
    vault: Vault | None


# ---------------------------------------------------------------- parsing


def _get(obj: dict, key: str, kinds: tuple[type, ...], where: str, nullable: bool = False) -> Any:
    if key not in obj:
        raise ReportError(f"{where}: missing field '{key}'")
    value = obj[key]
    if value is None:
        if nullable:
            return None
        raise ReportError(f"{where}: field '{key}' is null")
    # bool is a subclass of int; do not let true/false pass as numbers.
    if isinstance(value, bool) and bool not in kinds:
        raise ReportError(f"{where}: field '{key}' should be {_names(kinds)}, got a boolean")
    if not isinstance(value, kinds):
        raise ReportError(f"{where}: field '{key}' should be {_names(kinds)}, got {type(value).__name__}")
    return value


def _names(kinds: tuple[type, ...]) -> str:
    return " or ".join(k.__name__ for k in kinds)


def _list(obj: dict, key: str, where: str) -> list | None:
    value = _get(obj, key, (list,), where, nullable=True)
    return value


NUM = (int, float)


def _entry(raw: Any, i: int) -> Entry:
    where = f"entries[{i}]"
    if not isinstance(raw, dict):
        raise ReportError(f"{where}: should be an object")
    etype = _get(raw, "type", (str,), where)
    if etype not in ("dir", "file", "other"):
        raise ReportError(f"{where}: unknown type '{etype}'")
    return Entry(
        name=_get(raw, "name", (str,), where),
        type=etype,
        link=_get(raw, "link", (bool,), where),
        exec=_get(raw, "exec", (bool,), where),
        hidden=_get(raw, "hidden", (bool,), where),
        perms=_get(raw, "perms", (str,), where, nullable=True),
        owner=_get(raw, "owner", (str,), where, nullable=True),
        group=_get(raw, "group", (str,), where, nullable=True),
        uid=_get(raw, "uid", (int,), where, nullable=True),
        gid=_get(raw, "gid", (int,), where, nullable=True),
        size=_get(raw, "size", (int,), where, nullable=True),
    )


def _proc(raw: Any, i: int) -> Proc:
    where = f"procs[{i}]"
    if not isinstance(raw, dict):
        raise ReportError(f"{where}: should be an object")
    return Proc(
        pid=_get(raw, "pid", (int,), where),
        ppid=_get(raw, "ppid", (int,), where, nullable=True),
        comm=_get(raw, "comm", (str,), where),
        state=_get(raw, "state", (str,), where),
        uid=_get(raw, "uid", (int,), where, nullable=True),
        cwd=_get(raw, "cwd", (str,), where, nullable=True),
        tree=_get(raw, "tree", (str,), where),
        args=_get(raw, "args", (str,), where),
    )


def _vault_file(raw: Any, i: int) -> VaultFile:
    where = f"vault.files[{i}]"
    if not isinstance(raw, dict):
        raise ReportError(f"{where}: should be an object")
    return VaultFile(
        name=_get(raw, "name", (str,), where),
        exists=_get(raw, "exists", (bool,), where),
        sha256=_get(raw, "sha256", (str,), where, nullable=True),
        perms=_get(raw, "perms", (str,), where, nullable=True),
        owner=_get(raw, "owner", (str,), where, nullable=True),
        group=_get(raw, "group", (str,), where, nullable=True),
        uid=_get(raw, "uid", (int,), where, nullable=True),
        gid=_get(raw, "gid", (int,), where, nullable=True),
        size=_get(raw, "size", (int,), where, nullable=True),
    )


def parse_report(text: str | bytes) -> Report:
    """Parse one line of reporter output. Raises ReportError with the reason."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    text = text.strip()
    if not text:
        raise ReportError("reporter printed nothing")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReportError(f"reporter output is not JSON ({exc.msg} at character {exc.pos})") from None
    if not isinstance(raw, dict):
        raise ReportError("reporter output should be a JSON object")

    schema = _get(raw, "schema", (int,), "report")
    if schema != SCHEMA:
        raise ReportError(f"reporter schema is {schema}, this game reads schema {SCHEMA}")

    entries = _list(raw, "entries", "report")
    procs = _list(raw, "procs", "report")

    meters_raw = _get(raw, "meters", (dict,), "report", nullable=True)
    meters = None
    if meters_raw is not None:
        meters = Meters(
            disk_pct=_get(meters_raw, "disk_pct", NUM, "meters", nullable=True),
            load1=_get(meters_raw, "load1", NUM, "meters", nullable=True),
            mem_pct=_get(meters_raw, "mem_pct", NUM, "meters", nullable=True),
        )

    vault_raw = _get(raw, "vault", (dict,), "report", nullable=True)
    vault = None
    if vault_raw is not None:
        files = _get(vault_raw, "files", (list,), "vault")
        vault = Vault(
            path=_get(vault_raw, "path", (str,), "vault"),
            fingerprints=_get(vault_raw, "fingerprints", (bool,), "vault"),
            files=tuple(_vault_file(f, i) for i, f in enumerate(files)),
        )

    return Report(
        schema=schema,
        time=_get(raw, "time", (int,), "report"),
        cwd=_get(raw, "cwd", (str,), "report"),
        cwd_exists=_get(raw, "cwd_exists", (bool,), "report"),
        truncated=_get(raw, "truncated", (bool,), "report"),
        entries=None if entries is None else tuple(_entry(e, i) for i, e in enumerate(entries)),
        procs=None if procs is None else tuple(_proc(p, i) for i, p in enumerate(procs)),
        meters=meters,
        vault=vault,
    )


# ---------------------------------------------------------------- backends


@dataclass(frozen=True)
class ExecResult:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


class WorldUnreachable(RuntimeError):
    """The world did not answer: timeout, dropped connection, or no exit code."""


class WorldBackend(Protocol):
    """What the game needs from a world. SpritesBackend is the real one;
    FakeBackend (tests only) plays back canned results."""

    async def exec(self, script: str, *, timeout: float, cwd: str | None = None,
                   as_root: bool = True) -> ExecResult:
        """Run a bash script on the world. Raises WorldUnreachable."""
        ...

    async def checkpoint(self, comment: str = "") -> str:
        """Take a checkpoint, return its id (vN)."""
        ...

    async def restore(self, checkpoint_id: str) -> None:
        """Restore a checkpoint. Returns once the restore call has finished."""
        ...
