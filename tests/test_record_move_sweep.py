"""PlayerAI._recordMove after a command Actions.execute refused (_requireContext): the refusal is no failed walk, so
the lastTarget/lastStatus an earlier goto left behind record nothing. A real gave_up from a goto still records.

No emulator: Actions and PlayerAI are built without __init__ and read fake state.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import objectives
import player_ai

STATE = {"player": {"map_bank": 3, "map_number": 19, "x": 14, "y": 32}}


def _player(tmp_path, context="battle"):
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)
    ai.memory = objectives.Memory(path=tmp_path / "m.json")
    ai.turn, ai._failNote = 10, ""
    ai.actions = player_ai.Actions.__new__(player_ai.Actions)
    vars(ai.actions).update(observation=SimpleNamespace(offers=lambda _command: False, context=context),
                            lastTarget="Viridian City", lastStatus="gave_up", lastRefused=None)
    return ai


def _refused(ai, verb, args):
    try:
        ai.actions.execute(verb, args)
    except player_ai.ActionError as exc:
        return str(exc)
    raise AssertionError("not refused")


def test_a_refused_talk_records_no_failed_walk(tmp_path):
    ai = _player(tmp_path)
    for _ in range(2):
        ai.turn += 1
        ai._recordMove("talk", ["bob"], _refused(ai, "talk", ["bob"]), STATE)
    assert not ai.memory.data.get("failed", {}).get("3-19", {}), ai.memory.data.get("failed")
    assert ai._failNote == ""


def test_control_a_real_gave_up_goto_still_records(tmp_path):
    ai = _player(tmp_path)
    ai.actions.observation = None  # manual console: nothing to refuse

    def goto(_args):
        ai.actions.lastTarget, ai.actions.lastStatus = "Viridian City", "gave_up"
        return "go to Viridian City: gave up after 60 steps"

    vars(ai.actions).update(goto=goto, _battleText=lambda: "", _battlePage=lambda: "", _inBattle=lambda: False,
                            _watchBattle=lambda out, *_: out, _throughChallenge=lambda out: out,
                            _throughNurse=lambda out: out)
    result = ai.actions.execute("goto", ["viridian", "city"])
    ai._recordMove("goto", ["viridian", "city"], result, STATE)
    assert ai.memory.failedMove("3-19", "goto viridian city", ai.turn)
