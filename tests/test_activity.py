from fsck.activity import SHOW_AFTER_S, Activity


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_quick_work_is_not_shown():
    clock = Clock()
    a = Activity(clock=clock)
    with a.doing("Checking your work"):
        clock.now += SHOW_AFTER_S / 2
        assert a.current() is None


def test_slow_work_is_shown_with_seconds_and_cleared_after():
    clock = Clock()
    a = Activity(clock=clock)
    with a.doing("Checking your work"):
        clock.now += 2
        assert a.current() == ("Checking your work", 2, False)
    assert a.current() is None


def test_player_wait_beats_background_work():
    clock = Clock()
    a = Activity(clock=clock)
    with a.doing("Init is writing your next quest", background=True):
        clock.now += 5
        assert a.current()[2] is True
        with a.doing("Running: ls"):
            clock.now += 1
            assert a.current()[0] == "Running: ls"
        assert a.current()[0] == "Init is writing your next quest"


def test_newest_wait_is_shown():
    clock = Clock()
    a = Activity(clock=clock)
    with a.doing("Init is preparing your quest"):
        clock.now += 1
        with a.doing("Setting up the quest"):
            clock.now += 1
            assert a.current()[0] == "Setting up the quest"
