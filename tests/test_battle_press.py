"""press in battle: a direction on the action and move menus says where the cursor landed, or that it is already at that edge, without the menu wait; an A through a party wipe reads as the battle moving on.

Live, on tests/states/battle_action_menu and battle_move_menu (Mt Moon, cursors on FIGHT and TACKLE) and party_wiped:
docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_battle_press.py
"""

import time

import pytest

from one_turn import hooks, loadState, newPlayer, player_ai

hooks.install(player_ai)  # as harness/run.py does


@pytest.mark.parametrize("state, button, landed", [
    ("battle_action_menu", "right", "BAG"),
    ("battle_move_menu", "down", "LEECH SEED"),
])
def test_cursor_move_is_reported_at_once(state, button, landed):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    start = time.monotonic()
    result = ai._perform("press", [button], obs)
    took = time.monotonic() - start
    assert f"cursor is on {landed}" in result
    assert took < 1.0, f"{took:.2f}s: {result}"


@pytest.mark.parametrize("state, button, still", [
    ("battle_action_menu", "left", "FIGHT"),
    ("battle_move_menu", "up", "TACKLE"),
])
def test_press_at_menu_edge_says_so_at_once(state, button, still):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    start = time.monotonic()
    result = ai._perform("press", [button], obs)
    took = time.monotonic() - start
    assert f"still on {still}" in result
    assert took < 1.0, f"{took:.2f}s: {result}"


def test_blackout_presses_report_the_battle_moving_on():
    """A party wipe's messages land after the tap: each A must read as progress, not three alike (the repeat alert)."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    results = []
    for _ in range(8):
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", ["a"], obs))
        if not ai.client.game_state().get("in_battle"):
            break
    assert "battle moved on" in results[0], results
    assert "battle is over" in results[-1], results
    assert not any(results[i] == results[i - 1] == results[i - 2] for i in range(2, len(results))), results
