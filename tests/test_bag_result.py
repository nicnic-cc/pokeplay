"""bag <item> in battle says whether the item was used, from the bag count read after its taps.

Live, on tests/states/battle_zubat_fainted (NOODLE the Ivysaur out and alive, NOODLE the Zubat in slot 2 fainted, a REVIVE
in the bag) and tests/states/battle_bag_on_key_items (a POTION in the bag, the Ivysaur at 24/71). The miss is real: the
party list's cursor is put on the living Ivysaur, so the game says the REVIVE has no effect and leaves the party screen
up. Seen live with a MAX ETHER, whose party A opens a move list the taps never answer: deploy/test-box.sh run tests/test_bag_result.py
"""

from one_turn import loadState, newPlayer


def _bag(ai, item: str, *, row=None) -> str:
    obs = ai.observe()
    ai.actions.observation = obs
    if row is not None:
        ai.actions._battleMenuRow = lambda index, order=None: row
    return ai._perform("bag", [item], obs)


def _quantity(ai, pocket: str, item: str) -> int:
    return sum(int(e.get("quantity") or 0) for e in ai.observe().state["bag"][pocket] if e.get("name") == item)


def test_a_bag_that_missed_its_target_says_it_was_not_used():
    ai = newPlayer()
    loadState(ai, "battle_zubat_fainted")
    result = _bag(ai, "revive", row=0)
    assert _quantity(ai, "items", "REVIVE") == 1, "the miss did not happen: this test checks nothing"
    assert "used it" not in result and "none was used" in result, result
    assert "press b" in result, result


def test_a_bag_that_landed_says_it_was_used_and_the_next_report_has_no_note_on_it():
    ai = newPlayer()
    loadState(ai, "battle_bag_on_key_items")
    result = _bag(ai, "potion")
    assert "used it" in result and "none was used" not in result, result
    assert _quantity(ai, "items", "POTION") == 0
    assert "none was used" not in ai.observe().note
