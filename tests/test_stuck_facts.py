"""stuck.facts and its renderers on hand-written histories: clean, repeat, oscillation, answer, refusal, battle.

No emulator: deploy/test-box.sh run tests/test_stuck_facts.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

HARNESS = Path(__file__).parent.parent / "harness"
sys.path[:0] = [str(HARNESS), str(HARNESS / "locationTracking")]
import dialog
import player_ai
import stuck

CFG = player_ai.Config()

CLEAN = [{"action": a, "result": r} for a, r in (
    ("press a", "nothing responded"), ("move right 1", "walked 1 tile(s) right."),
    ("goto Route 2", "arrived after 3 step(s)"), ("press b", "nothing responded"))]
REPEAT = [{"action": "move right 1", "result": "walked 1 tile(s) right."}] * 3
OSCILLATE = [{"action": action, "result": "walked"} for _ in range(3)
             for action in ("move right 1", "move left 1")]
ANSWER = [{"action": a, "result": f'{dialog.SAYS}"Nope!"'}
          for a in ("press a", "move right 1", "move left 1", "press b")]
REFUSAL = [{"action": f"move right {n}", "result": "walked 0 of 1 tile(s) right.",
            "refused": ("Route 3", (4, 5), "right")} for n in range(1, 5)]
BATTLE = [{"action": "move right 1", "result": "walked", "inBattle": True}] * 4


@pytest.mark.parametrize("history, inBattle, kind, sentence, directions", [
    (CLEAN, False, "", "", set()),
    (REPEAT, False, "repeat",
     ("you have done `move right 1` 3 times in a row and nothing changed. Do something different - a different "
      "direction, a different command, or `note` what is blocking you."), {"east"}),
    (OSCILLATE, False, "oscillation",
     ("you have been switching between `move right 1` and `move left 1` for 6 turns - they are undoing each other. "
      "Whatever you are trying to reach, these two commands are not getting you there: pick a different one, "
      "`move` the last stretch yourself, or `note` what is going wrong."), {"east", "west"}),
    (ANSWER, False, "answer",
     'The game has answered "Nope!" 4 times in your last 4 turns, to 4 different commands.', {""}),
    (REFUSAL, False, "refusal",
     ("A step right from tile (4, 5) on Route 3 has been refused 4 times in your last 4 turns, "
      "to 4 different commands."), {"east"}),
    (BATTLE, True, "", "", None),
])
def test_theFactsAndTheirRenderingsMatchTheOldNets(history, inBattle, kind, sentence, directions):
    f = stuck.facts(history, CFG, inBattle)
    assert f.kind == kind
    assert player_ai.loopAlert(history, CFG, f) == sentence
    if inBattle:
        assert (f.repeat, f.oscillation, f.answer, f.refusal) == (0, None, "", "")
    elif kind == "repeat":
        assert f.repeat == 3
    elif kind == "oscillation":
        assert f.oscillation is not None
        assert (f.oscillation.turns, f.oscillation.swings) == (6, 5)
    if directions is not None:
        assert player_ai.loopDirections(history, CFG, f) == directions
