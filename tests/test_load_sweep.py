"""Runner.loaded drops the memory a Load puts back: "fight_start" belongs to the fight before the save, so it is gone
after a Load and the next battle sets its own. A loss stamped after the save is dropped, one from before it stays.
Control: "failed" is already dropped.

No emulator: Runner is built without __init__ around a stub player. deploy/test-box.sh run tests/test_load_sweep.py
"""

import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import run

SAVED = datetime(2026, 10, 29, 12, 0, 0)


def _loaded(tmp_path, losses=None):
    state = tmp_path / "saved.ss0"
    state.write_text("")
    os.utime(state, (SAVED.timestamp(), SAVED.timestamp()))
    reset = SimpleNamespace(reset=lambda: None)
    memory = SimpleNamespace(data={"failed": {"3-19": {}}, "fight_start": {"turn": 40}, "losses": losses or {}},
                             save=lambda: None)
    player = SimpleNamespace(history=[], actions=SimpleNamespace(boxes=reset, names=SimpleNamespace(given={}), looked=reset),
                             memory=memory, cfg=SimpleNamespace(logPath=None), _failNote="x", _pendingMove=1,
                             _pendingForget=1, _clearPursuit=lambda: None, nav=SimpleNamespace(loaded=lambda: None),
                             maps=SimpleNamespace(loaded=lambda: None))
    runner = run.Runner.__new__(run.Runner)
    vars(runner).update(player=player, states=tmp_path, rebuildProgress=lambda: True)
    runner.loaded("saved")
    return memory.data


def test_a_load_drops_the_fight_start_of_the_fight_before_it(tmp_path):
    assert "fight_start" not in _loaded(tmp_path)


def test_a_load_drops_a_loss_from_after_the_save_and_keeps_one_from_before_it(tmp_path):
    """An entry without a time is from a memory file older than the stamp: kept, as a note without one is."""
    losses = {"LEADER ERIKA": {"n": 1, "turn": 90, "time": "2026-10-29T11:59:59"},
              "RIVAL AAAAAAA": {"n": 2, "turn": 120, "time": "2026-10-29T12:00:01"},
              "LEADER BROCK": {"n": 1, "turn": 10}}
    assert set(_loaded(tmp_path, losses)["losses"]) == {"LEADER ERIKA", "LEADER BROCK"}


def test_control_a_load_drops_failed_walks(tmp_path):
    assert "failed" not in _loaded(tmp_path)
