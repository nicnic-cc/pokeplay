"""train <member>: the member goes to slot 1 through the party screen, then the walk; and what it refuses.

Live, on tests/states/moon_b2f_hm01 (Mt Moon B2F, two NOODLEs: IVYSAUR in slot 1, ZUBAT in slot 2), and
tests/states/bruno_room (the locked Elite Four room, no wild Pokemon to reach):
deploy/test-box.sh run tests/test_train_member.py
"""

import game
import menus
import player_ai
import pytest
from battle_ram import FIELD_SCREENS
from one_turn import loadState, newPlayer


def _train(ai, *words: str, hpOf2: int | None = None) -> str:
    obs = ai.observe()
    if hpOf2 is not None:
        obs.state["party"][1]["hp"] = hpOf2
    ai.actions.observation = obs
    return ai._perform("train", list(words), obs)


def _spy(ai) -> tuple[list, list]:
    """The taps of every kind, and the ones from the party and START menus alone."""
    taps, menuTaps = [], []
    tap, menuTap = ai.client.tap, ai.actions._menuTap
    ai.client.tap = lambda *a, **k: taps.append(a) or tap(*a, **k)
    ai.actions._menuTap = lambda *a, **k: menuTaps.append(a) or menuTap(*a, **k)
    return taps, menuTaps


def _lead(ai) -> str:
    return game.state(ai.client, rom=ai.maps.rom)["party"][0]["species"]


@pytest.mark.parametrize("words", [["2"], ["zubat"]])
def test_train_swaps_the_member_to_slot_1_and_walks_from_the_map(words):
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    seen = []
    walk = ai.nav.goTrain
    ai.nav.goTrain = lambda *a, **k: seen.append(
        game.screen(ai.client).get("callback2") in FIELD_SCREENS and menus.read(ai.client) is None) or walk(*a, **k)
    result = _train(ai, *words)
    assert _lead(ai) == "ZUBAT" and seen == [True], result
    assert "NOODLE (ZUBAT) Lv9 leads now" in result, result


@pytest.mark.parametrize("words, hpOf2, says, pressed", [
    (["noodle"], None, "more than one party member is called 'noodle'", False),  # both are NOODLE
    (["2"], 0, "has fainted", False),
    (["1"], None, "leads", True),  # the lead trains with no menu tap, only the walk's own
])
def test_train_refuses_before_any_press_and_the_lead_needs_no_menu(words, hpOf2, says, pressed):
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    taps, menuTaps = _spy(ai)
    result = _train(ai, *words, hpOf2=hpOf2)
    assert says in result and menuTaps == [] and bool(taps) == pressed, (result, taps)
    assert _lead(ai) == "IVYSAUR"


def test_no_train_where_no_wild_pokemon_can_be_reached():
    """In the locked Elite Four rooms train swapped the lead in and back, then listed ~100 maps, six times in a row."""
    ai = newPlayer()
    loadState(ai, "bruno_room")
    ai.nav.goTrain = lambda *a, **k: pytest.fail("train walked")
    lead = _lead(ai)
    for words in (["3"], ["team", "30"]):
        result = _train(ai, *words)
        assert "can be reached from here" in result and "leads now" not in result and len(result) < 200, result
        assert _lead(ai) == lead
    party = game.state(ai.client, rom=ai.maps.rom)["party"]
    losses = {"ELITE FOUR BRUNO": {"n": 1, "turn": 1, "levels": [p["level"] for p in party]}}
    block = player_ai.lossBlock(losses, party, wild=ai.actions.wildReachable)
    assert "can be reached from here" in block and "Train with" not in block, block
