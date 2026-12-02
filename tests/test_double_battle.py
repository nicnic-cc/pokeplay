"""Double battles: the game asks each of our two Pokemon in turn, and `use` acts for the one asked. The first choice
says the partner is asked next and claims no round. The last choice runs the round, a target pick confirmed on the way.
`use <move> on <target>` aims a one-target move by name or screen side, read back from RAM; without `on` it goes where
the calculator's pick would aim it, and a name that fits nobody is refused before any press. The report shows both of
ours, both foes, the halved damage of a move that hits both, and a pick that counts the partner's choice.
`switch` refuses the partner on the field with no press, and a switch for the left one claims no round either.

Live, on tests/states/double_partner_stuck (Route 21 North's Sis and Bro, NIDOQUEEN's SURF taken, NOODLE the
VENUSAUR on the target pick the played run sat on for 950 turns), double_first_asked (NIDOQUEEN asked; STARMIE 34 HP
on the left, SEADRA 5 HP on the right) and double_partner_asked (NIDOQUEEN's POISON STING on SEADRA taken, NOODLE
asked):
deploy/test-box.sh run tests/test_double_battle.py
"""

import game
import pytest
from one_turn import loadState, newPlayer, report

STARMIE, SEADRA = 3, 1


@pytest.mark.parametrize("state, command, said, asked, target", [
    ("double_partner_stuck", "razor leaf", 'NOODLE is attacking with RAZOR LEAF', None, None),
    ("double_first_asked", "poison sting on starmie", "Now the game asks what NOODLE does", 2, STARMIE),
    ("double_first_asked", "poison sting on right", "POISON STING on SEADRA", 2, SEADRA),
    # Seadra has 5 HP left, so the calculator aims at Starmie, where more of the hit lands
    ("double_first_asked", "poison sting", "POISON STING on STARMIE", 2, STARMIE),
    ("double_first_asked", "poison sting on bob", "fits nobody standing", 0, None),
    ("double_partner_asked", "leech seed", '"NOODLE used LEECH SEED!"', None, None),
])
def test_use_acts_for_the_pokemon_the_game_asks(state, command, said, asked, target):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("use", command.split(), obs)
    assert said in result, result
    if asked is not None:
        battle = game.state(ai.client, rom=ai.maps.rom).get("battle") or {}
        assert battle.get("asking") == asked, result
        assert "then the battle said" not in result, result
        if target is not None:
            assert battle["battlers"][0].get("chosen_target") == target, result


def test_report_shows_both_sides_and_the_halved_spread_move():
    ai = newPlayer()
    loadState(ai, "double_partner_asked")
    text = report(ai)
    assert "chose POISON STING on SEADRA" in text, text
    assert "NOODLE (VENUSAUR)  Grass/Poison  Overgrow  acc-1   <- the game asks about this one now" in text, text
    assert "STARMIE" in text and "SEADRA" in text, text
    assert "RAZOR LEAF    Grass     25pp  71%  hits both foes, halved while both stand" in text, text
    assert "2 on the field and 0 more to come" in text, text
    # Poison Sting already finishes Seadra, so the pick counts Razor Leaf on Starmie alone
    assert "`use razor leaf` - about 34 damage lands on foes still standing, after NIDOQUEEN's POISON STING" in text


@pytest.mark.parametrize("state, member, said, slot", [
    # NOODLE the VENUSAUR stands on the right: the game refuses it, so the harness must not press for it
    ("double_first_asked", "noodle (venusaur)", "NOODLE (VENUSAUR) is already out", None),
    ("double_partner_asked", "noodle (venusaur)", "NOODLE (VENUSAUR) is already out", None),
    ("double_partner_asked", "nibble", "switched: NIBBLE (NIDOKING) (party slot 4) is out now", 3),
    # the left one only chooses: the round waits for the partner
    ("double_first_asked", "nibble", "NIDOQUEEN will go back for NIBBLE when the turn starts. Now the game asks what NOODLE does", None),
])
def test_switch_acts_for_the_pokemon_the_game_asks(state, member, said, slot):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", member.split(), obs)
    assert said in result, result
    if slot is not None:
        assert game.state(ai.client, rom=ai.maps.rom)["battle"]["battlers"][2]["party_index"] == slot, result
