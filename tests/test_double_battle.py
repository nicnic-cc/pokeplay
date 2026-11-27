"""Double battles: the game asks each of our two Pokemon in turn, and `use` acts for the one asked. The first choice
says the partner is asked next and claims no round. The last choice runs the round, a target pick confirmed on the way.

Live, on tests/states/double_partner_stuck (Route 21 North's Sis and Bro, NIDOQUEEN's SURF taken, NOODLE the
VENUSAUR on the target pick the played run sat on for 950 turns), double_first_asked (NIDOQUEEN asked) and
double_partner_asked (NIDOQUEEN's POISON STING taken, NOODLE asked):
deploy/test-box.sh run tests/test_double_battle.py
"""

import pytest
from one_turn import loadState, newPlayer


@pytest.mark.parametrize("state, move, said, asked", [
    ("double_partner_stuck", "razor leaf", '"NOODLE used RAZOR LEAF!"', None),
    ("double_first_asked", "poison sting", "Now the game asks what NOODLE does", 2),
    ("double_partner_asked", "leech seed", '"NOODLE used LEECH SEED!"', None),
])
def test_use_acts_for_the_pokemon_the_game_asks(state, move, said, asked):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("use", move.split(), obs)
    assert said in result, result
    if asked is not None:
        assert (ai.client.game_state().get("battle") or {}).get("asking") == asked, result
        assert "then the battle said" not in result, result
