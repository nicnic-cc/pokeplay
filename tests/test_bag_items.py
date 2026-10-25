"""bag in battle with a revive item: refused with nobody fainted, and used on the fainted party member when one has.

Live, on tests/states/battle_two_noodles (nobody fainted, a REVIVE in the bag) and tests/states/battle_zubat_fainted
(the same battle later: NOODLE the Ivysaur out against a Paras, NOODLE the Zubat in slot 2 fainted, a REVIVE in the bag):
deploy/test-box.sh run tests/test_bag_items.py
"""

import time

from one_turn import hooks, loadState, newPlayer, player_ai

hooks.install(player_ai)  # as harness/run.py does


def _party(ai) -> list:
    return ai.observe().state.get("party") or []


def test_revive_is_refused_when_nobody_has_fainted():
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["revive"], obs)
    assert "nobody in your party has fainted" in result, result
    assert all(int(e.get("quantity") or 0) == 1 for e in ai.observe().state["bag"]["items"]
               if e.get("name") == "REVIVE")


def test_revive_goes_to_the_fainted_party_member():
    ai = newPlayer()
    loadState(ai, "battle_zubat_fainted")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["revive"], obs)
    assert "party slot 2" in result, result
    for _ in range(40):  # the item text and the foe's turn play out
        if _party(ai)[1].get("hp", 0) > 0:
            break
        time.sleep(0.5)
    assert _party(ai)[1].get("hp", 0) > 0, result
