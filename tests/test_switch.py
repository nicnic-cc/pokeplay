"""switch in battle: two party members with the same nickname are told apart by the species the report prints beside it, and the Pokemon already out is refused by name.

Live, on tests/states/battle_two_noodles (Mt Moon, NOODLE the Ivysaur out against a Paras, NOODLE the Zubat in slot 2):
docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_switch.py
"""

import time

import pytest
from one_turn import hooks, loadState, newPlayer, player_ai

hooks.install(player_ai)  # as harness/run.py does


def _active(ai) -> str:
    return ((ai.observe().state.get("battle") or {}).get("player_active") or {}).get("species", "")


@pytest.mark.parametrize("name", ["NOODLE (ZUBAT)", "noodle zubat", "zubat"])
def test_same_nickname_switches_to_the_named_species(name):
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", name.split(), obs)
    assert "party slot 2" in result, result
    for _ in range(40):  # the send-out animation
        if _active(ai).upper() == "ZUBAT":
            break
        time.sleep(0.5)
    assert _active(ai).upper() == "ZUBAT"


def test_the_one_already_out_is_refused():
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "already out" in result, result
