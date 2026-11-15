"""`check` reads out only the trainers the player has met: beaten (the game's trainer flags) or lost to (the memory).

Pure logic on the real trainers.json, no emulator: deploy/test-box.sh run tests/test_check_met.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness" / "battle", ROOT / "harness" / "locationTracking"):
    sys.path.insert(0, str(p))
import player_ai
from matchup import Roster


def _actions(beatenIds, losses):
    actions = player_ai.Actions.__new__(player_ai.Actions)
    roster = Roster.load()
    vars(actions).update(roster=roster, data=object(), memory=SimpleNamespace(data={"losses": losses}),
                         nav=SimpleNamespace(beatenTrainers=lambda: beatenIds))
    return actions, roster


def test_only_a_beaten_or_lost_to_trainer_is_checkable():
    brock = _actions(None, {})[1].data["brock"]["ids"]
    actions, _ = _actions(set(brock), {"ELITE FOUR LORELEI": {"n": 1}})
    assert actions._metTrainers() == {"brock", "lorelei"}
    with pytest.raises(player_ai.ActionError) as refused:
        actions.check(["lance"])
    assert "lance" not in str(refused.value).split("Known:")[-1].lower()
    nobody, _ = _actions(set(), {})
    with pytest.raises(player_ai.ActionError, match="not met a trainer"):
        nobody.check(["brock"])
