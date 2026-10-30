"""The hunt block counts the balls that can be thrown where the player stands: Safari Balls in the Safari Zone.

The hunted kind's Safari battle never reaches the hunt block's battle half (render returns at the Safari branch).
Run: deploy/test-box.sh run tests/test_safari_balls.py
"""

import player_ai
import pytest
from one_turn import loadState, newPlayer

STATE = {"player": {"map_bank": 1, "map_number": 63, "x": 16, "y": 27}}


@pytest.mark.noemu
@pytest.mark.parametrize("safari, bag, says, never", [
    ({"steps": 400, "balls": 30}, 0, "30 Safari Ball(s) left", ["no Poke Balls", "Poke Mart", "Marts"]),
    ({"steps": 400, "balls": 30}, 5, "30 Safari Ball(s) left", ["5 Poke Ball", "no Poke Balls"]),
    (None, 0, "no Poke Balls. Buy some at a Poke Mart", []),
    (None, 5, "5 Poke Ball(s)", ["Safari"]),
])
def test_the_hunt_counts_the_balls_that_can_be_thrown_here(safari, bag, says, never):
    """Run turns 17151 and 17170: 30 Safari Balls left, and the hunt block sent the model to buy balls."""
    obs = player_ai.Observation(turn=9, state=STATE, fix=None, safari=safari, balls=bag,
                                pursuit=player_ai.Pursuit(verb="catch", target="Kangaskhan", turn=5))
    block = obs._pursuitBlock(player_ai.Config())
    assert says in block and not any(word in block for word in never), block


def test_a_safari_battle_at_the_hunted_kind_tells_no_one_to_run_from_it():
    ai = newPlayer()
    loadState(ai, "safari_battle_start")
    ai.pursuit = player_ai.Pursuit(verb="catch", target="paras")
    report = ai.observe().render(ai.cfg, ai.history)
    assert "SAFARI ZONE BATTLE" in report and "bag safari ball" in report, report
    assert "no Poke Balls" not in report and "CATCH IT" not in report, report
