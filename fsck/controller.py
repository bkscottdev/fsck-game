"""The game Sprite's hold on the world Sprite.

Owns the one channel to the world (exec), checkpoints and restores, the
heartbeat that notices when the world has died, and the last-resort rebuild.

    SpritesBackend  the real world, over the Sprites API
    Heartbeat       pure counting: when do missed reads mean "down"?
    Controller      reads rooms, keeps checkpoints, recovers a dead world

Self-test on the game Sprite (breaks the world on purpose, then recovers it):
    uv run python -m fsck.controller --selftest [--force-rebuild]
"""

from __future__ import annotations

import asyncio
import enum
import shlex
import time
from dataclasses import dataclass, field

from sprites import AsyncSpritesClient, SpritesClient

from fsck import config, provision
from fsck.protocol import ExecResult, Report, ReportError, WorldBackend, WorldUnreachable, parse_report


# ---------------------------------------------------------------- backend


class SpritesBackend:
    """WorldBackend over the Sprites API. Every command runs through bash."""

    def __init__(self, client: AsyncSpritesClient, world_name: str):
        self._client = client
        self.world_name = world_name

    @property
    def _sprite(self):
        return self._client.sprite(self.world_name)

    async def exec(self, script: str, *, timeout: float, cwd: str | None = None,
                   as_root: bool = True) -> ExecResult:
        argv = ("sudo", "-n", "bash", "-c", script) if as_root else ("bash", "-c", script)
        try:
            # The SDK's own timeout, plus a slightly longer one of ours, because
            # a dead world can stall the connection before the SDK's clock starts.
            r = await asyncio.wait_for(
                self._sprite.run(*argv, capture_output=True, timeout=timeout, cwd=cwd),
                timeout + 1.0,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # timeouts, dropped sockets, API errors: the world did not answer
            raise WorldUnreachable(f"{type(exc).__name__}: {exc}") from exc
        return ExecResult(
            code=r.returncode,
            stdout=(r.stdout or b"").decode("utf-8", errors="replace"),
            stderr=(r.stderr or b"").decode("utf-8", errors="replace"),
        )

    async def checkpoint(self, comment: str = "") -> str:
        for msg in await self._sprite.create_checkpoint(comment):
            if msg.type == "error":
                raise WorldUnreachable(f"checkpoint failed: {msg.error or msg.data}")
        ids = [c.id for c in await self._sprite.list_checkpoints() if _is_version(c.id)]
        if not ids:
            raise WorldUnreachable("checkpoint reported success but none is listed")
        return max(ids, key=lambda cid: int(cid[1:]))

    async def restore(self, checkpoint_id: str, timeout: float = 60) -> None:
        try:
            stream = await asyncio.wait_for(
                self._sprite.restore_checkpoint(checkpoint_id, timeout=timeout), timeout + 5
            )
            for msg in stream:
                if msg.type == "error":
                    raise WorldUnreachable(f"restore failed: {msg.error or msg.data}")
        except WorldUnreachable:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise WorldUnreachable(f"restore failed: {type(exc).__name__}: {exc}") from exc


def _is_version(checkpoint_id: str) -> bool:
    # list_checkpoints() also returns "Current" (the live state); only vN restore.
    return checkpoint_id[:1] == "v" and checkpoint_id[1:].isdigit()


# ---------------------------------------------------------------- heartbeat


@dataclass
class Heartbeat:
    """Every world read is a heartbeat. `misses_for_down` misses in a row = down.
    One good read resets the count."""

    misses_for_down: int = config.HEARTBEAT_MISSES
    misses: int = 0
    last_ok: float | None = None
    last_error: str = ""

    def beat(self, now: float) -> None:
        self.misses = 0
        self.last_ok = now
        self.last_error = ""

    def miss(self, reason: str) -> None:
        self.misses += 1
        self.last_error = reason

    @property
    def down(self) -> bool:
        return self.misses >= self.misses_for_down


# ---------------------------------------------------------------- controller


class Recovery(enum.Enum):
    RESTORED = "restored"   # checkpoint restored, world answering again
    REBUILT = "rebuilt"     # world destroyed and created fresh; old checkpoints are gone


@dataclass
class Controller:
    backend: WorldBackend
    rebuild: "callable"                         # async () -> None, recreates the world from scratch
    rebuild_after_s: float = 45.0
    heartbeat: Heartbeat = field(default_factory=Heartbeat)
    checkpoints: list[str] = field(default_factory=list)   # newest last, at most CHECKPOINTS_KEPT
    clock: "callable" = time.monotonic
    sleep: "callable" = asyncio.sleep

    # -- reading

    async def read(self, room: str, *, with_vault: bool = True) -> Report | None:
        """Read one room. Updates the heartbeat. Returns None when the read failed."""
        args = [room]
        if with_vault:
            args += [config.VAULT_DIR, *config.VAULT_FILES]
        script = f"bash {config.REPORTER_PATH} " + " ".join(shlex.quote(a) for a in args)
        try:
            result = await self.backend.exec(script, timeout=config.HEARTBEAT_TIMEOUT_S)
        except WorldUnreachable as exc:
            self.heartbeat.miss(str(exc))
            return None
        if not result.ok:
            # A reporter that cannot even start (linker or bash broken) exits non-zero.
            self.heartbeat.miss(f"reporter exit {result.code}: {result.stderr.strip()[:200]}")
            return None
        try:
            report = parse_report(result.stdout)
        except ReportError as exc:
            self.heartbeat.miss(f"unreadable report: {exc}")
            return None
        self.heartbeat.beat(self.clock())
        return report

    # -- checkpoints

    async def checkpoint(self, comment: str = "") -> str:
        cid = await self.backend.checkpoint(comment)
        self.checkpoints.append(cid)
        del self.checkpoints[:-config.CHECKPOINTS_KEPT]
        return cid

    @property
    def current_checkpoint(self) -> str | None:
        return self.checkpoints[-1] if self.checkpoints else None

    # -- recovery

    async def recover(self) -> Recovery:
        """Bring a dead world back. Restore the current checkpoint and wait for
        the reporter to answer; if that has not worked within rebuild_after_s,
        rebuild the world from scratch."""
        deadline = self.clock() + self.rebuild_after_s
        cid = self.current_checkpoint
        if cid is not None:
            try:
                await asyncio.wait_for(self.backend.restore(cid), max(1.0, deadline - self.clock()))
                if await self._wait_until_answering(deadline):
                    return Recovery.RESTORED
            except (WorldUnreachable, asyncio.TimeoutError) as exc:
                self.heartbeat.miss(f"restore of {cid} failed: {exc}")

        await self.rebuild()
        self.checkpoints.clear()   # the old world's checkpoints died with it
        if not await self._wait_until_answering(self.clock() + self.rebuild_after_s):
            raise WorldUnreachable("the world does not answer even after a rebuild")
        return Recovery.REBUILT

    async def _wait_until_answering(self, deadline: float) -> bool:
        while self.clock() < deadline:
            if await self.read("/", with_vault=False) is not None:
                return True
            await self.sleep(0.5)
        return False


# ---------------------------------------------------------------- wiring


def connect(settings: config.Settings | None = None) -> tuple[Controller, AsyncSpritesClient]:
    """Build the real controller. Caller closes the returned client."""
    settings = settings or config.load_settings()
    client = AsyncSpritesClient(token=settings.sprite_token)

    async def rebuild() -> None:
        # provision uses the synchronous SDK; keep it off the game's event loop.
        sync = SpritesClient(token=settings.sprite_token)
        try:
            await asyncio.to_thread(provision.rebuild_world, sync, settings.world_sprite)
        except Exception as exc:
            raise WorldUnreachable(
                f"Rebuilding the world failed ({exc}). On your machine, run "
                f"scripts/up.sh --rebuild-world, then start the game again."
            ) from exc

    controller = Controller(
        backend=SpritesBackend(client, settings.world_sprite),
        rebuild=rebuild,
        rebuild_after_s=settings.rebuild_after_s,
    )
    return controller, client


async def _selftest(force_rebuild: bool) -> int:
    controller, client = connect()
    t0 = time.monotonic()

    def say(msg: str) -> None:
        print(f"[{time.monotonic() - t0:6.2f}s] {msg}", flush=True)

    try:
        report = await controller.read(config.VAULT_DIR)
        if report is None:
            say(f"FAIL: cannot read the world: {controller.heartbeat.last_error}")
            return 1
        before = {f.name: f.sha256 for f in report.vault.files}
        say(f"world answers; vault fingerprints taken for {', '.join(before)}")

        cid = await controller.checkpoint("controller selftest")
        say(f"checkpoint {cid}")

        say("breaking the world: truncating the dynamic linker")
        try:
            await controller.backend.exec(f": > {config.LINKER_PATH}", timeout=5)
        except WorldUnreachable:
            pass
        reads = 0
        while not controller.heartbeat.down:
            await controller.read(config.VAULT_DIR)
            reads += 1
            if reads > 10:
                say("FAIL: heartbeat never reported the world down")
                return 1
        say(f"heartbeat: world down after {reads} reads ({controller.heartbeat.last_error[:80]})")

        if force_rebuild:
            controller.checkpoints.clear()   # no checkpoint to restore -> straight to rebuild
            say("forcing the rebuild path")
        outcome = await controller.recover()
        say(f"recovered: {outcome.value}")

        report = await controller.read(config.VAULT_DIR)
        after = {f.name: f.sha256 for f in report.vault.files} if report else {}
        if outcome is Recovery.RESTORED and after != before:
            say(f"FAIL: vault differs after restore: {after}")
            return 1
        say("PASS: world answers again" + (", vault intact" if outcome is Recovery.RESTORED else ""))
        return 0
    finally:
        await client.aclose()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--selftest", action="store_true", help="break the world and recover it")
    parser.add_argument("--force-rebuild", action="store_true", help="recover by rebuilding instead of restoring")
    args = parser.parse_args()
    if not args.selftest:
        parser.error("nothing to do; pass --selftest")
    raise SystemExit(asyncio.run(_selftest(args.force_rebuild)))


if __name__ == "__main__":
    main()
