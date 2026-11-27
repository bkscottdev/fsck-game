"""fsck-game entry point. Run on the game Sprite: uv run fsck-game"""

from __future__ import annotations


def main() -> None:
    from fsck import config
    from fsck.controller import connect
    from fsck.render import FsckApp

    try:
        settings = config.load_settings()
    except config.ConfigError as exc:
        raise SystemExit(f"fsck-game: {exc}") from None
    FsckApp(lambda: connect(settings)).run()


if __name__ == "__main__":
    main()
