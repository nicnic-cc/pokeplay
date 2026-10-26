"""objectives.py's ObjectiveBook.sync: the turn count on an objective starts when it becomes the current one,
also when a finished walkthrough gets new entries.

Pure logic, no emulator: deploy/test-box.sh run tests/test_objectives.py
"""

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking"):
    sys.path.insert(0, str(p))
from objectives import Memory, Objective, ObjectiveBook

pytestmark = pytest.mark.noemu

LANTERN = Objective(id="lantern", title="Find the brass lantern", done={"badges": 1})
BRIDGE = Objective(id="bridge", title="Cross the rope bridge", done={"badges": 8})
STATE = {"player": {"badges": 1, "trainer_id": 7}, "party": []}


def test_new_objective_after_a_finished_walkthrough_starts_at_zero(tmp_path):
    mem = Memory(path=tmp_path / "memories.json", data=copy.deepcopy(Memory.DEFAULTS))
    ObjectiveBook(objectives=[LANTERN]).sync(STATE, mem, turn=100, announce=False)
    assert mem.data["objective_id"] is None  # finished

    ObjectiveBook(objectives=[LANTERN, BRIDGE]).sync(STATE, mem, turn=545, announce=False)

    assert mem.data["objective_id"] == "bridge"
    assert mem.turnsOnObjective(545) == 0
