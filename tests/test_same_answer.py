"""player_ai.sameAnswer: the loop net for a search whose every answer is the same, on real run history.

Needs no emulator: deploy/test-box.sh run tests/test_same_answer.py
"""

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA"),
                str(REPO / "harness/battle")]
import player_ai

HISTORY = json.loads((Path(__file__).parent / "same_answer.json").read_text())
WINDOW, REPEATS = player_ai.Config.answerWindow, player_ai.Config.answerRepeats


def _alerts(entries) -> list:
    """The net's line after each turn, as the report would show it."""
    return [player_ai.sameAnswer(entries[:n], WINDOW, REPEATS) for n in range(1, len(entries) + 1)]


def test_theTrashCanLoopFiresWithinTheWindow():
    """Vermilion Gym after the door opened: a different can each turn, the same answer each time."""
    alerts = _alerts(HISTORY["loop"])
    first = next(i for i, a in enumerate(alerts) if a)
    assert first < WINDOW, first
    assert "\"Nope! There's only trash here.\"" in alerts[first] and "different commands" in alerts[first]


def test_variedPlayNeverFires():
    """100 turns of ordinary play with 33 text boxes: no answer comes back often enough."""
    assert not any(_alerts(HISTORY["varied"]))


def test_aLoopAlertNamesTheNearestExits():
    """The Victory Road boulder loop: exits sat in PLACES for 500 turns and were never read."""
    dest = [{"category": "exit", "found": True, "name": n, "steps": s}
            for n, s in (("Route 23, northeast part", 119), ("Route 23, northwest part", 18))]
    dest += [{"category": "exit", "found": False, "name": "Cave", "steps": None}, {"category": "door", "found": True}]
    assert player_ai.waysOff(dest) == ("Exits you can walk to from here: "
                                       "Route 23, northwest part (18 steps), Route 23, northeast part (119 steps).")
    assert player_ai.waysOff([]) == ""
