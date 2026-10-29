"""bag <item> in battle says whether the item was used, from the bag count read after its taps.

Live, on tests/states/battle_zubat_fainted (NOODLE the Ivysaur out and alive, NOODLE the Zubat in slot 2 fainted, a REVIVE
in the bag) and tests/states/battle_bag_on_key_items (a POTION in the bag, the Ivysaur at 24/71). The miss is real: the
party list's cursor is put on the living Ivysaur, so the game says the REVIVE has no effect and leaves the party screen
up. And tests/states/battle_max_ether (saved live with the MAX ETHER's move list open on the lead's party entry, the
lead's moves below full PP): the report says which item is in use and never B, bag picks the move, and a PP item nobody
needs is refused. tests/states/battle_max_ether_result (A pressed on that list, the result text up): the report quotes the
text: deploy/test-box.sh run tests/test_bag_result.py
"""

import pytest
from one_turn import loadState, newPlayer, report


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


def _lead(ai) -> dict:
    return {m["name"]: int(m["pp"]) for m in ai.observe().state["party"][0]["moves"]}


@pytest.mark.parametrize("state, says, never", [
    ("battle_max_ether", ["you are using MAX ETHER", "which move"], []),
    ("battle_max_ether_result", ['the game says: "', "`press a` moves it on"], ["asks which", "press down"]),
])
def test_the_report_says_what_the_item_use_shows_and_never_says_b(state, says, never):
    ai = newPlayer()
    loadState(ai, state)
    text = report(ai)
    assert all(words in text for words in says), text
    assert not any(words in text for words in never + ["Press B", "B goes back"]), text


def test_bag_max_ether_picks_the_move_with_the_fewest_pp_left():
    ai = newPlayer()
    loadState(ai, "battle_max_ether")
    before = _lead(ai)
    low = min(before, key=lambda move: before[move])
    result = _bag(ai, "max ether")
    assert _quantity(ai, "items", "MAX ETHER") == 0, result
    after = _lead(ai)
    assert after[low] > before[low] and f"for {low}" in result, (result, before, after)
    assert all(after[m] == before[m] for m in before if m != low), (before, after)


def test_a_pp_item_nobody_needs_is_refused():
    ai = newPlayer()
    loadState(ai, "battle_max_ether")
    ai.actions._basePP = lambda move: 1  # every move then at its full PP
    result = _bag(ai, "max ether")
    assert "would do nothing" in result and "full PP" in result, result
    assert _quantity(ai, "items", "MAX ETHER") == 1
