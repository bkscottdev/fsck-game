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
    from fsck.stand_in import make_stand_in

    parser = argparse.ArgumentParser(prog="fsck-game", description="Defend a real Linux machine.")
    parser.add_argument("--new", action="store_true", help="start a new run instead of resuming")
    parser.add_argument("--explore", action="store_true", help="walk the world with no rounds")
    args = parser.parse_args()

    try:
        settings = config.load_settings()
    except config.ConfigError as exc:
        raise SystemExit(f"fsck-game: {exc}") from None

    state = None if args.new else load_progress(config.PROGRESS_FILE)
    make = None if args.explore else make_stand_in()
    FsckApp(lambda: connect(settings), make_challenge=make, state=state).run()


if __name__ == "__main__":
    main()
