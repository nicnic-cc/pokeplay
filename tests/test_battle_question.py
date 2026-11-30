"""A battle's YES/NO is up only while its cursor is drawn, never because a page ends in "?".
Seen at run turn 46901: a trainer's "Oh, see? We lost. Happy now?" was read as a question and the next command refused. Live turns 50894 to 50911: a move-learning question read closed, so `no` looped.
Live on saved states: deploy/test-box.sh run tests/test_battle_question.py
"""

import battle_ram
import pytest
from one_turn import loadState, newPlayer


@pytest.mark.parametrize("state, open_", [
    ("battle_use_next_yesno", True),  # "Use next POKéMON?"
    ("grunt_change_question", True),  # a trainer's "change POKéMON?"
    ("learn_gust_question", True),  # "Delete a move to make room for GUST?"
    ("greg_defeated", False),  # a trainer's defeat line
    ("battle_action_menu", False),
])
def test_a_yes_no_is_up_only_with_its_cursor_drawn(state, open_):
    ai = newPlayer()
    loadState(ai, state)
    assert battle_ram.yesNoWaiting(ai.client) is open_
    assert battle_ram.battleChoice(ai.client)["open"] is open_


def test_a_learn_prompt_names_the_mon_that_leveled():
    """A bench Pokemon can level and evolve while another is out (live turn 50894)."""
    ai = newPlayer()
    loadState(ai, "learn_gust_question")
    obs = ai.observe()
    assert obs.learn is not None
    assert obs.learn.nickname == "VENOMOTH"
    assert "VENOMOTH (VENOMOTH" in obs.learnBlock
