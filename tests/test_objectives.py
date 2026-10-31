"""objectives.py's ObjectiveBook.sync: the turn count on an objective starts when it becomes the current one,
also when a finished walkthrough gets new entries.

Pure logic, no emulator: deploy/test-box.sh run tests/test_objectives.py
"""

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking"):
    sys.path.insert(0, str(p))
from objectives import Context, Memory, Objective, ObjectiveBook

pytestmark = pytest.mark.noemu

LANTERN = Objective(id="lantern", title="Find the brass lantern", done={"badges": 1})
BRIDGE = Objective(id="bridge", title="Cross the rope bridge", done={"badges": 8})
STATE = {"player": {"badges": 1, "trainer_id": 7}, "party": []}
# Every skip_if in the walkthrough holds here, on no map any objective names, with too few badges for beat-misty.
PROVED = {"player": {"badges": 1, "trainer_id": 7, "map_bank": 99, "map_number": 99}, "party": [{"species": "Pidgey"}],
          "bag": {"key": [{"name": "HM01"}]}, "set_flags": range(0x1000)}
BOOK = ObjectiveBook.load()
MAP_ONLY = [o.id for o in BOOK.objectives if set(o.done) == {"map"}]


def test_new_objective_after_a_finished_walkthrough_starts_at_zero(tmp_path):
    mem = Memory(path=tmp_path / "memories.json", data=copy.deepcopy(Memory.DEFAULTS))
    ObjectiveBook(objectives=[LANTERN]).sync(STATE, mem, turn=100, announce=False)
    assert mem.data["objective_id"] is None  # finished

    ObjectiveBook(objectives=[LANTERN, BRIDGE]).sync(STATE, mem, turn=545, announce=False)

    assert mem.data["objective_id"] == "bridge"
    assert mem.turnsOnObjective(545) == 0


@pytest.mark.parametrize("objective, ends", [(id, True) for id in MAP_ONLY] + [("beat-misty", False)])
def test_skip_if_ends_only_a_map_only_objective_in_play(tmp_path, objective, ends):
    """A place reached before its objective came up: the save proves it, and sync must not send the player back."""
    target = BOOK.objectives[BOOK.indexOf(objective)]
    assert target.looksPast(Context(PROVED)), "PROVED must meet this skip_if"
    assert not ends or '"map"' not in json.dumps(target.skipIf)  # a map in it would be no lasting proof
    mem = Memory(path=tmp_path / "memories.json", data=copy.deepcopy(Memory.DEFAULTS))
    finished = ObjectiveBook(objectives=[target]).sync(PROVED, mem, turn=5, announce=False)
    assert bool(finished) == ends
