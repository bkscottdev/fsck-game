"""The start menu. Runs locally: no world needed."""

from fsck.menu import MenuApp, choices


def test_a_run_in_progress_is_resumed_first_and_can_be_restarted():
    keys = [c.key for c in choices(run_round=3, coins=None, quests_done=0)]
    assert keys == ["challenge", "new", "adventure", "quit"]
    assert [c.key for c in choices(None, 37, 2)] == ["challenge", "adventure", "quit"]
    assert "37 coins, 2 quests done" in choices(None, 37, 2)[1].about


async def test_arrows_and_enter_choose():
    app = MenuApp(choices(None, 0, 0))
    async with app.run_test() as pilot:
        await pilot.press("down", "enter")
    assert app.return_value == "adventure"


async def test_number_keys_choose_and_quit_returns_none():
    app = MenuApp(choices(3, 0, 0))
    async with app.run_test() as pilot:
        await pilot.press("2")
    assert app.return_value == "new"
    app = MenuApp(choices(None, 0, 0))
    async with app.run_test() as pilot:
        await pilot.press("q")
    assert app.return_value is None
