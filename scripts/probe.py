# /// script
# requires-python = ">=3.12"
# dependencies = ["sprites-py", "httpx"]
# [tool.uv]
# exclude-newer = "2026-11-20T00:00:00Z"
# ///
"""Layer 0 platform probe. Runs ON THE GAME SPRITE and tests the world Sprite.

Answers the questions the build depends on:
  1. How fast is one command on the world?
  2. Which tools does the world have, does chattr +i stop root?
  3. How fast is a checkpoint?
  4. Does restore bring back a corrupted /etc/passwd, and how fast?
  5. Can the world be genuinely crashed (3 methods), and does restore revive it?
  6. Do 20 restores in a row all succeed?
  7. Does an OpenRouter call through the Sprites gateway work, pinned to Groq?

Usage:  uv run probe.py [--loops 20] [--skip-bricks] [--skip-loop]
Results: printed as a table, and saved to ~/fsck-probe-results.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import statistics
import time
from pathlib import Path

import httpx
from sprites import SpritesClient

ENV_FILE = Path.home() / ".fsck" / "env"
RESULTS_FILE = Path.home() / "fsck-probe-results.json"
LINKER = "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
MODEL = os.environ.get("FSCK_MODEL", "meta-llama/llama-3.1-8b-instruct")

results: list[dict] = []


def load_env() -> None:
    for line in ENV_FILE.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key, shlex.split(value)[0] if value else "")


def record(check: str, ok: bool, detail: str = "", seconds: float | None = None) -> None:
    results.append({"check": check, "ok": ok, "seconds": seconds, "detail": detail})
    mark = "PASS" if ok else "FAIL"
    took = f" {seconds:6.2f}s" if seconds is not None else "        "
    print(f"[{mark}]{took}  {check}  {detail}", flush=True)


class World:
    def __init__(self, sprite):
        self.sprite = sprite
        self.sudo = ""

    def sh(self, script: str, timeout: float = 10) -> tuple[int, str, str]:
        r = self.sprite.run("bash", "-c", script, capture_output=True, timeout=timeout)
        return r.returncode, (r.stdout or b"").decode(errors="replace").strip(), (r.stderr or b"").decode(errors="replace").strip()

    def root(self, script: str, timeout: float = 10) -> tuple[int, str, str]:
        return self.sh(f"{self.sudo}bash -c {shlex.quote(script)}" if self.sudo else script, timeout)

    def alive(self, timeout: float = 3) -> bool:
        """The heartbeat: one trivial command answered within `timeout` seconds."""
        try:
            return self.sh("true", timeout=timeout)[0] == 0
        except Exception:
            return False

    def wait_until(self, want_alive: bool, limit: float) -> float | None:
        """Seconds until the world reaches the wanted state, or None if it never did."""
        start = time.monotonic()
        while time.monotonic() - start < limit:
            if self.alive() == want_alive:
                return time.monotonic() - start
            time.sleep(0.5)
        return None

    def checkpoint(self, comment: str) -> tuple[str, float]:
        start = time.monotonic()
        for msg in self.sprite.create_checkpoint(comment):
            if msg.type == "error":
                raise RuntimeError(f"checkpoint error: {msg.error or msg.data}")
        took = time.monotonic() - start
        # The list also holds a "Current" entry for the live state; only vN ids can be restored.
        numbered = [c for c in self.sprite.list_checkpoints() if re.fullmatch(r"v\d+", c.id)]
        newest = max(numbered, key=lambda c: int(c.id[1:]))
        return newest.id, took

    def restore(self, checkpoint_id: str) -> tuple[float, float | None]:
        """Returns (seconds for the restore call, seconds until commands work again)."""
        start = time.monotonic()
        for msg in self.sprite.restore_checkpoint(checkpoint_id, timeout=60):
            if msg.type == "error":
                raise RuntimeError(f"restore error: {msg.error or msg.data}")
        call = time.monotonic() - start
        back = self.wait_until(True, limit=120)
        return call, (None if back is None else call + back)


def probe_basics(w: World) -> None:
    times = []
    for _ in range(5):
        t = time.monotonic()
        w.sh("true")
        times.append(time.monotonic() - t)
    record("exec round trip (median of 5)", True, seconds=statistics.median(times))

    _, uid, _ = w.sh("id -u")
    if uid != "0":
        code, _, _ = w.sh("sudo -n true")
        w.sudo = "sudo -n " if code == 0 else ""
    record("commands run as root", uid == "0" or bool(w.sudo), f"uid={uid}, via sudo={bool(w.sudo)}")

    _, distro, _ = w.sh(". /etc/os-release && echo $PRETTY_NAME")
    _, pid1, _ = w.sh("cat /proc/1/comm")
    record("world OS and PID 1", True, f"{distro}; PID 1 = {pid1}")

    _, missing, _ = w.sh(
        "for t in bash ls ps lsof fuser chattr lsattr shred sha256sum stat systemd-run systemctl; do "
        "command -v $t >/dev/null || printf '%s ' $t; done"
    )
    record("tools present (systemd not needed)",
           not missing.replace("systemd-run", "").replace("systemctl", "").strip(),
           f"missing: {missing or 'none'}")

    # Sealing = ownership and permissions. The antagonist runs as user 'agent'.
    # Sabotaged: file group-writable by agent -> agent can write.
    # Sealed: root:root 644 -> agent cannot write.
    _, out, err = w.root(
        "f=/etc/fsck-probe; echo keep > $f; chown root:agent $f; chmod 664 $f; "
        "sudo -u agent bash -c \"echo sabotaged > $f\" 2>/dev/null && echo OPEN_OK || echo OPEN_FAILED; "
        "chown root:root $f; chmod 644 $f; "
        "sudo -u agent bash -c \"echo again > $f\" 2>/dev/null; "
        "sudo -u agent bash -c \"rm -f $f\" 2>/dev/null; "
        "[ \"$(cat $f)\" = sabotaged ] && echo SEALED_OK || echo SEAL_BYPASSED; rm -f $f; "
        "sudo -u agent sudo -n true 2>/dev/null && echo AGENT_HAS_SUDO || echo AGENT_NO_SUDO"
    )
    record("permission seal stops the agent user",
           out.split() == ["OPEN_OK", "SEALED_OK", "AGENT_NO_SUDO"], " ".join(out.split()) or err)


def probe_restore(w: World) -> str:
    w.root("mkdir -p /opt/fsck && echo marker > /opt/fsck/probe-marker")
    _, good_hash, _ = w.sh("sha256sum /etc/passwd | cut -c1-16")

    cp_id, took = w.checkpoint("fsck probe baseline")
    record("checkpoint create", True, f"id={cp_id}", seconds=took)

    w.root("printf 'corrupted by fsck probe\\n' > /etc/passwd")
    _, bad_hash, _ = w.sh("sha256sum /etc/passwd | cut -c1-16")
    call, total = w.restore(cp_id)
    _, after_hash, _ = w.sh("sha256sum /etc/passwd | cut -c1-16")
    _, marker, _ = w.sh("cat /opt/fsck/probe-marker 2>/dev/null")
    ok = after_hash == good_hash and bad_hash != good_hash and marker == "marker"
    record("restore after /etc/passwd corrupted", ok,
           f"file back={after_hash == good_hash}, /opt kept={marker == 'marker'}, call {call:.2f}s",
           seconds=total)
    return cp_id


def probe_brick(w: World, cp_id: str, name: str, script: str) -> None:
    try:
        w.root(script, timeout=5)
    except Exception:
        pass  # the command may take the world down with it
    down_after = w.wait_until(False, limit=20)
    came_back_alone = down_after is not None and w.wait_until(True, limit=15) is not None
    still_broken = w.sh(f"test -s {LINKER}")[0] != 0 if w.alive() else True

    if down_after is None:
        detail = "world never went down"
    elif came_back_alone:
        detail = f"down after {down_after:.1f}s, came back on its own"
    else:
        detail = f"down after {down_after:.1f}s, stayed down"

    try:
        call, total = w.restore(cp_id)
        intact = w.alive() and w.sh(f"test -s {LINKER}")[0] == 0
        record(f"brick by {name}: restore revives world", total is not None and intact,
               f"{detail}; broken before restore={still_broken}", seconds=total)
    except Exception as exc:
        record(f"brick by {name}: restore revives world", False, f"{detail}; restore failed: {exc}")


def probe_loop(w: World, cp_id: str, loops: int) -> None:
    times, failures = [], []
    for i in range(loops):
        try:
            _, total = w.restore(cp_id)
            if total is None:
                failures.append(f"#{i + 1}: never came back")
            else:
                times.append(total)
        except Exception as exc:
            failures.append(f"#{i + 1}: {exc}")
        print(f"        restore loop {i + 1}/{loops}", flush=True)
    detail = (f"min {min(times):.2f}s, median {statistics.median(times):.2f}s, max {max(times):.2f}s"
              if times else "no successful restores")
    if failures:
        detail += f"; failures: {'; '.join(failures)}"
    record(f"{loops} restores in a row", not failures, detail)


def probe_gateway() -> None:
    connector = os.environ.get("FSCK_CONNECTOR_ID", "")
    if not connector:
        record("OpenRouter through gateway", False, "FSCK_CONNECTOR_ID not set in ~/.fsck/env")
        return
    body = {
        "model": MODEL,
        "provider": {"order": ["Groq"], "allow_fallbacks": False},
        "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
        "max_tokens": 10,
    }
    base = f"https://api.sprites.dev/v1/gateway/openrouter/{connector}"
    tried = []
    for path in ("/api/v1/chat/completions", "/v1/chat/completions", "/chat/completions"):
        start = time.monotonic()
        try:
            r = httpx.post(base + path, json=body, timeout=30)
        except httpx.HTTPError as exc:
            tried.append(f"{path} -> {exc.__class__.__name__}")
            continue
        took = time.monotonic() - start
        if r.status_code == 200:
            data = r.json()
            reply = data["choices"][0]["message"]["content"].strip()
            record("OpenRouter through gateway", True,
                   f"path={path}, provider={data.get('provider')}, model={data.get('model')}, reply={reply!r}",
                   seconds=took)
            return
        tried.append(f"{path} -> HTTP {r.status_code} {r.text[:120]}")
    record("OpenRouter through gateway", False, " | ".join(tried))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--loops", type=int, default=20)
    parser.add_argument("--skip-bricks", action="store_true")
    parser.add_argument("--skip-loop", action="store_true")
    parser.add_argument("--only-gateway", action="store_true")
    args = parser.parse_args()

    load_env()
    if not args.only_gateway:
        client = SpritesClient(token=os.environ["SPRITE_TOKEN"])
        w = World(client.sprite(os.environ["FSCK_WORLD_SPRITE"]))
        print(f"Probing world Sprite '{w.sprite.name}'\n", flush=True)

        probe_basics(w)
        cp_id = None
        try:
            cp_id = probe_restore(w)
            if not args.skip_bricks:
                probe_brick(w, cp_id, "kill -9 1 (init)", "kill -9 1")
                probe_brick(w, cp_id, "truncating the dynamic linker", f": > {LINKER}")
                probe_brick(w, cp_id, "kernel crash (sysrq c)", "echo c > /proc/sysrq-trigger")
            if not args.skip_loop:
                probe_loop(w, cp_id, args.loops)
        finally:
            # Never leave the world broken: a failed check above may have
            # stopped between corrupting something and restoring it.
            if cp_id:
                try:
                    w.restore(cp_id)
                except Exception as exc:
                    print(f"WARNING: final restore to {cp_id} failed: {exc}. "
                          f"Rebuild with scripts/up.sh --rebuild-world", flush=True)
    probe_gateway()

    RESULTS_FILE.write_text(json.dumps(results, indent=2))
    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} checks passed. Results saved to {RESULTS_FILE}")


if __name__ == "__main__":
    main()
