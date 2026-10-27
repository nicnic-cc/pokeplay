"""The walkthrough position survives edits to objectives.json: an entry inserted behind the player is offered unless it
is already past, and a removed one does not skip the next.

deploy/test-box.sh run tests/test_walkthrough_edits.py
"""

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
from objectives import Memory, Objective, ObjectiveBook

NEVER = {"flag": "never_set"}
STATE = {"player": {"badges": 3}}


def book(*objectives: Objective) -> ObjectiveBook:
    return ObjectiveBook(objectives=list(objectives))


def played(tmp_path, walkthrough: ObjectiveBook, upTo: int) -> Memory:
    """A memory that finished the walkthrough's first upTo objectives in play."""
    memory = Memory(path=tmp_path / "memories.json", data=copy.deepcopy(Memory.DEFAULTS))
    for objective in walkthrough.objectives[:upTo]:
        memory.complete(objective, turn=1)
    memory.index = upTo
    nxt = walkthrough.at(upTo)
    memory.data["objective_id"] = nxt.id if nxt else None
    return memory


def ids(memory: Memory) -> list:
    return [e["id"] for e in memory.data["completed"]]


MAP = Objective(id="find-map", title="Find the map", done=NEVER)
GEAR = Objective(id="win-gear", title="Win the gear", done={"badges": 3})
HINGE = Objective(id="oil-hinge", title="Oil the hinge", done=NEVER)
OILED = Objective(id="oil-hinge", title="Oil the hinge", done=NEVER, skipIf={"badges": 3})
BOG = Objective(id="cross-bog", title="Cross the bog", done=NEVER)
MILL = Objective(id="fix-mill", title="Fix the mill", done=NEVER)


@pytest.mark.noemu
def test_an_entry_inserted_before_a_finished_walkthrough_end_is_offered(tmp_path):
    memory = played(tmp_path, book(MAP, GEAR), upTo=2)
    grown = book(MAP, HINGE, GEAR, BOG)
    grown.sync(STATE, memory, turn=5)
    assert grown.current(memory).id == "oil-hinge"
    assert ids(memory) == ["find-map", "win-gear"]


@pytest.mark.noemu
def test_an_entry_inserted_behind_the_player_and_already_past_is_recorded(tmp_path):
    memory = played(tmp_path, book(MAP, BOG, MILL), upTo=2)
    grown = book(MAP, OILED, BOG, MILL)
    grown.sync(STATE, memory, turn=5)
    assert grown.current(memory).id == "fix-mill"
    assert ids(memory) == ["find-map", "cross-bog", "oil-hinge"]


@pytest.mark.noemu
def test_a_removed_entry_does_not_skip_the_next(tmp_path):
    memory = played(tmp_path, book(MAP, HINGE, BOG, MILL), upTo=2)
    shrunk = book(MAP, BOG, MILL)
    shrunk.sync(STATE, memory, turn=5)
    assert shrunk.current(memory).id == "cross-bog"
