"""fsck-game entry point. Run on the game Sprite:

    uv run fsck-game              a menu: challenge (resume or new) or adventure
    uv run fsck-game --challenge  skip the menu: resume a run in progress, or start one
    uv run fsck-game --new        skip the menu: start a new challenge run
    uv run fsck-game --adventure  skip the menu: adventure mode
    uv run fsck-game --explore    walk the world with no rounds
"""

from __future__ import annotations

import argparse


def main() -> None:
    from fsck import config
    from fsck.controller import connect
    from fsck.engine import load_progress
    from fsck.narrator import Narrator
    from fsck.render import FsckApp
    import os

    from fsck.antagonist import make_antagonist, parting_words
    from fsck.challenge import make_from_cache
    from fsck.stand_in import make_stand_in

    parser = argparse.ArgumentParser(prog="fsck-game", description="Defend a real Linux machine.")
    parser.add_argument("--new", action="store_true", help="start a new run instead of resuming")
    parser.add_argument("--explore", action="store_true", help="walk the world with no rounds")
    parser.add_argument("--no-lessons", action="store_true", help="skip the lessons; every spell is known")
    parser.add_argument("--no-antagonist", action="store_true", help="use only the hand-written challenges")
    parser.add_argument("--adventure", action="store_true",
                        help="adventure mode: untimed quests that teach bash; earn coins")
    parser.add_argument("--challenge", action="store_true",
                        help="challenge mode without the menu: resume a run, or start one")
    args = parser.parse_args()

    try:
        settings = config.load_settings()
    except config.ConfigError as exc:
        raise SystemExit(f"fsck-game: {exc}") from None

    from fsck.single import release, take_over

    note = take_over()
    if note:
        print(note, flush=True)
    import atexit
    atexit.register(release)

    state = None if args.new else load_progress(config.PROGRESS_FILE)
    if not (args.adventure or args.challenge or args.new or args.explore):
        from fsck.adventure import AdventureState
        from fsck.menu import ask

        saved = AdventureState.load()
        choice = ask(state.round if state else None, saved.coins, len(saved.completed))
        if choice is None:
            return
        args.adventure = choice == "adventure"
        if choice == "new":
            state = None
    if args.adventure:
        from fsck.adventure import ADVENTURE_DEPTH
        config.MAX_DEPTH = ADVENTURE_DEPTH     # quests nest folders deeper than the rounds' rooms
        FsckApp(lambda: connect(settings), adventure=True, adventure_settings=settings).run()
    elif args.explore:
        FsckApp(lambda: connect(settings), state=state).run()
    elif os.environ.get("FSCK_DEMO_DAMAGE") == "1":
        FsckApp(lambda: connect(settings), make_challenge=make_stand_in(), state=state).run()
    else:
        # Real challenges from challenges/cache (Layer 8 adds the antagonist).
        def challenges(controller):
            if args.no_antagonist:
                return make_from_cache(lambda: controller.backend)
            return make_antagonist(lambda: controller.backend, settings,
                                   on_note=lambda text: app.note(f"({text}; this round uses a prepared challenge)"))

        app = FsckApp(lambda: connect(settings), make_challenge=challenges, state=state,
                      challenges_need_controller=True, lessons=not args.no_lessons,
                      narrator=Narrator(settings),
                      agent_voice=lambda event, **ctx: parting_words(settings, **ctx))
        app.run()


if __name__ == "__main__":
    main()
