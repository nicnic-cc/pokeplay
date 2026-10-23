"""hooks.install's _stuckOnDialog: a wall bumped twice is not a hidden text box; only being frozen in two directions is.

Pure logic on fake turns, no emulator: docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_stuck.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
VENDOR = ROOT / "vendor" / "aiPlaysPokemon"
for p in (ROOT / "harness", VENDOR, VENDOR / "locationTracking"):
    sys.path.insert(0, str(p))
import hooks
import player_ai

hooks.install(player_ai)

STATE = {"player": {"map_bank": 3, "map_number": 19, "x": 14, "y": 32}}
BLOCKED = "walked 0 of 1 tile(s) {}, then hit something solid. Now on 3-19-Route1 at tile (14, 32)."
NOTHING = ("pressed A - nothing responded. There is no text box on screen and nothing in front of "
           "you to talk to. Pressing A again will do the same nothing; walk somewhere else instead")


def run(turns):
    """What _stuckOnDialog says after each (action, result) turn, standing still the whole time."""
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)  # no emulator: only what the check reads
    ai.history, ai._lastRam, ai._immobileStreak = [], None, 0
    said = []
    for action, result in turns:
        ai.history.append({"action": action, "result": result})
        said.append(player_ai.PlayerAI._stuckOnDialog(ai, STATE))
    return said


def test_same_wall_twice_is_not_a_text_box():
    """Route 1 under the ledge, turns 278-280 of a real run: up, up, up into the same wall."""
    assert run([("move up", BLOCKED.format("Up"))] * 4) == [False] * 4


def test_frozen_in_two_directions_still_is():
    assert run([("move up", BLOCKED.format("Up")), ("move up", BLOCKED.format("Up")),
                ("move left", BLOCKED.format("Left"))])[-1] is True


def test_a_that_found_nothing_clears_it():
    frozen = [("move up", BLOCKED.format("Up")), ("move up", BLOCKED.format("Up")),
              ("move left", BLOCKED.format("Left"))]
    assert run(frozen + [("press a", NOTHING), ("move up", BLOCKED.format("Up"))])[-1] is False
