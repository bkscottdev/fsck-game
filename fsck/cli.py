"""fsck-game entry point. Run on the game Sprite:

    uv run fsck-game          resume a run in progress, or start one
    uv run fsck-game --new    start a new run
    uv run fsck-game --explore    walk the world with no rounds
"""

from __future__ import annotations

import argparse


def main() -> None:
    from fsck import config
    from fsck.controller import connect
    from fsck.engine import load_progress
    from fsck.render import FsckApp
    import os

    from fsck.challenge import make_from_cache
    from fsck.stand_in import make_stand_in

    parser = argparse.ArgumentParser(prog="fsck-game", description="Defend a real Linux machine.")
    parser.add_argument("--new", action="store_true", help="start a new run instead of resuming")
    parser.add_argument("--explore", action="store_true", help="walk the world with no rounds")
    parser.add_argument("--no-lessons", action="store_true", help="skip the lessons; every spell is known")
    args = parser.parse_args()

    try:
        settings = config.load_settings()
    except config.ConfigError as exc:
        raise SystemExit(f"fsck-game: {exc}") from None

    state = None if args.new else load_progress(config.PROGRESS_FILE)
    if args.explore:
        FsckApp(lambda: connect(settings), state=state).run()
    elif os.environ.get("FSCK_DEMO_DAMAGE") == "1":
        FsckApp(lambda: connect(settings), make_challenge=make_stand_in(), state=state).run()
    else:
        # Real challenges from challenges/cache (Layer 8 adds the antagonist).
        FsckApp(lambda: connect(settings), make_challenge=lambda c: make_from_cache(lambda: c.backend),
                state=state, challenges_need_controller=True, lessons=not args.no_lessons).run()


if __name__ == "__main__":
    main()
