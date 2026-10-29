"""heal.healReasons and the HEALING block: a nurse only for what no item in the bag and no fight can fix.

On the party and bag of saved states, some changed in a copy to leave one thing wrong: tests/states/mtmoon_1f_2026
(the lead's RAZOR LEAF at 0 PP, VINE WHIP with PP), battle_bag_on_key_items (a POTION, the Ivysaur at 24/71),
battle_max_ether (a MAX ETHER, RAZOR LEAF at 8/25), battle_zubat_fainted (a fainted Zubat, a REVIVE) and
route6_underground_loop (on the map, RAZOR LEAF at 7/25), pewter_mart (inside the mart, the lead set to 1 HP and
the bag emptied: the mart line): deploy/test-box.sh run tests/test_heal_advice.py
"""

import copy

import pytest
from heal import healReasons
from one_turn import loadState, newPlayer, report


def _refill(party: list, bag: dict) -> tuple:
    for mon in party:
        for move in mon["moves"]:
            move["pp"] = 40
    return party, bag


def _fullHp(party: list, bag: dict) -> tuple:
    party[0]["hp"] = party[0]["max_hp"]
    party[2]["hp"] = party[2]["max_hp"]
    return party, bag


@pytest.mark.parametrize("state, change, nurse, note", [
    ("mtmoon_1f_2026", None, None, "NOODLE's RAZOR LEAF is out of PP"),
    ("battle_bag_on_key_items", _refill, None, "`bag POTION` would fix NOODLE, who is on 24/71 HP"),
    ("battle_max_ether", _fullHp, None, "`bag MAX ETHER` would fix NOODLE's RAZOR LEAF at 8/25 PP"),
    ("battle_zubat_fainted", lambda party, bag: (party, {}), "NOODLE has fainted", None),
])
def test_a_nurse_only_for_what_the_bag_and_a_fight_cannot_fix(state, change, nurse, note):
    """nurse: the reason that must be listed, or None for no reason at all."""
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    party, bag = copy.deepcopy(obs.state["party"]), copy.deepcopy(obs.state.get("bag"))
    if change is not None:
        party, bag = change(party, bag)
    reasons, notes = healReasons(party, ai._pp, bag, ai.actions.itemEffects, ai.moveBook)
    assert (nurse in reasons) if nurse else reasons == [], (reasons, notes)
    if note is not None:
        assert any(note in n for n in notes), notes
    assert not any("next battle" in n for n in notes), notes  # bag works on the map too


def test_the_map_report_names_a_low_move_without_sending_the_player_to_a_nurse():
    ai = newPlayer()
    loadState(ai, "route6_underground_loop")
    text = report(ai)
    block = text[text.index("HEALING"):].split("\n\n")[0]
    assert "NOODLE's RAZOR LEAF is on 7/25 PP" in block, block
    assert "(command: heal)" not in block and "Heal before anything risky" not in block, block


def test_a_hurt_lead_with_an_empty_bag_is_told_which_mart_sells_the_fix():
    ai = newPlayer()
    loadState(ai, "pewter_mart")
    obs = ai.observe()
    party = copy.deepcopy(obs.state["party"])
    party[0]["hp"] = 1
    state = {**obs.state, "party": party, "bag": {}}
    obs.healReasons, obs.healNotes = healReasons(party, ai._pp, {}, ai.actions.itemEffects, ai.moveBook)
    obs.healShop = ai._healShop(obs, state)
    block = obs._healing()
    label = party[0].get("nickname") or party[0]["species"]
    assert f"POTION $300 for {label} at Pewter City Mart" in block and "`buy potion`" in block, block
