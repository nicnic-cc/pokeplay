"""Runner.loaded applies the memory schema: reset keys go, entries after the save are cut, rebuild keys clear.

No emulator: Runner is built without __init__ around a stub player and a real Memory.
deploy/test-box.sh run tests/test_load_sweep.py
"""

import copy
import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import objectives
import run

SAVED = datetime(2026, 10, 29, 12, 0, 0)


def _loaded(tmp_path, **seed):
    state = tmp_path / "saved.ss0"
    state.write_text("")
    os.utime(state, (SAVED.timestamp(), SAVED.timestamp()))
    data = copy.deepcopy(objectives.Memory.DEFAULTS)
    data.update(copy.deepcopy(seed))
    memory = objectives.Memory(path=tmp_path / "memories.json", data=data)
    reset = SimpleNamespace(reset=lambda: None)
    player = SimpleNamespace(
        history=[], actions=SimpleNamespace(boxes=reset, names=SimpleNamespace(given={}), looked=reset),
        memory=memory, cfg=SimpleNamespace(logPath=None, useObjectives=False), _failNote="x",
        _pendingMove=1, _pendingForget=1, _clearPursuit=lambda: None,
        nav=SimpleNamespace(loaded=lambda: None), maps=SimpleNamespace(loaded=lambda: None),
        turn=0, book=None)
    runner = run.Runner.__new__(run.Runner)
    vars(runner).update(player=player, states=tmp_path, noteLock=threading.Lock(),
                        milestones=SimpleNamespace(cut=lambda savedAt: "milestones cut"))
    runner.loaded("saved")
    return memory.data


def test_a_load_drops_the_fight_start_of_the_fight_before_it(tmp_path):
    assert "fight_start" not in _loaded(tmp_path, fight_start={"turn": 40})


def test_a_load_drops_a_loss_from_after_the_save_and_keeps_one_from_before_it(tmp_path):
    """An entry without a time is from a memory file older than the stamp: kept, as a note without one is."""
    losses = {"LEADER ERIKA": {"n": 1, "turn": 90, "time": "2026-10-29T11:59:59"},
              "RIVAL AAAAAAA": {"n": 2, "turn": 120, "time": "2026-10-29T12:00:01"},
              "LEADER BROCK": {"n": 1, "turn": 10}}
    assert set(_loaded(tmp_path, losses=losses)["losses"]) == {"LEADER ERIKA", "LEADER BROCK"}


def test_control_a_load_drops_failed_walks(tmp_path):
    assert "failed" not in _loaded(tmp_path, failed={"3-19": {}})


SEED = {
    "trainer_id": 7, "player": "RED", "starter": "bulbasaur",
    "objective_index": 3, "objective_id": "oak", "objective_title": "Oak", "objective_started_turn": 2,
    "completed": [{"id": "a", "turn": 1}], "pp_seen": {"TACKLE": 35}, "pursuit": {"goal": "x"},
    "updated": "2026-10-29T11:00:00", "met_wild": {"3-19": 1},
    "visited": ["3-19"], "arrived": {"objective": "oak", "at": {}}, "talked": {"3-19": {"x": 1}},
    "losses": {"BROCK": {"n": 1, "turn": 90, "time": "2026-10-29T11:59:59"},
               "MISTY": {"n": 1, "turn": 99, "time": "2026-10-29T12:00:01"}},
    "turns_played": 0, "last_action": "move north", "last_heal": {"turn": 8}, "fight_start": {"party": []},
    "failed": {"3-19": {"go": {"n": 1, "turn": 9}}},
    "notes": [{"text": "old", "time": "2026-10-29T11:00:00", "turn": 1},
              {"text": "new", "time": "2026-10-29T12:01:00", "turn": 9},
              {"text": "mine", "by": "user", "time": "2026-10-29T12:01:00"}],
}

# The dict the code before Memory.SCHEMA left from SEED, captured on 2026-12-03; "updated" is the save's own stamp.
EXPECTED = {
    "trainer_id": 7, "player": "RED", "starter": None,
    "objective_index": 0, "objective_id": None, "objective_title": None, "objective_started_turn": 0,
    "completed": [], "pp_seen": {"TACKLE": 35}, "pursuit": None,
    "visited": ["3-19"], "arrived": {"objective": "oak", "at": {}}, "talked": {"3-19": {"x": 1}},
    "last_action": "move north",
    "losses": {"BROCK": {"n": 1, "turn": 90, "time": "2026-10-29T11:59:59"}},
    "turns_played": 0,
    "notes": [{"text": "old", "time": "2026-10-29T11:00:00", "turn": 1},
              {"text": "mine", "by": "user", "time": "2026-10-29T12:01:00"}],
}


def test_the_load_leaves_the_memory_the_old_policy_left(tmp_path):
    data = _loaded(tmp_path, **SEED)
    data.pop("updated")  # Memory.save stamps it
    assert data == EXPECTED
