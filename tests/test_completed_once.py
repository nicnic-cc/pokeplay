"""An objective id is recorded in memories.json's 'completed' at most once, however sync reaches it: done in play,
the catch-up of a fresh memory, a walkthrough that gained entries, or a memories.json that already holds a repeat.

deploy/test-box.sh run tests/test_completed_once.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
from objectives import Memory, ObjectiveBook

BADGES = {"player": {"badges": 3}}


def book(path: Path, *ids: str) -> ObjectiveBook:
    entries = [{"id": i, "done": {"flag": "never_set"}} for i in ids]
    entries[[e["id"] for e in entries].index("win-gear")]["done"] = {"badges": 3}
    path.write_text(json.dumps({"objectives": entries}))
    return ObjectiveBook.load(path)


def completedIds(memory: Memory) -> list:
    return [e["id"] for e in memory.data["completed"]]


@pytest.mark.noemu
def test_an_entry_inserted_before_a_finished_objective_does_not_record_it_again(tmp_path):
    """The stored position is a list index: an entry inserted earlier points it back at a finished objective."""
    memory = Memory(path=tmp_path / "memories.json", data=Memory.load(tmp_path / "none.json").data)
    memory.data.pop("fresh")
    old = book(tmp_path / "old.json", "find-map", "win-gear")
    memory.index = 1
    assert old.sync(BADGES, memory, turn=10)
    assert completedIds(memory) == ["win-gear"] and old.current(memory) is None

    grown = book(tmp_path / "grown.json", "find-map", "oil-hinge", "win-gear", "cross-bog")
    grown.sync(BADGES, memory, turn=20)
    assert completedIds(memory) == ["win-gear"]


@pytest.mark.noemu
def test_a_memory_holding_a_repeat_loads_with_one(tmp_path):
    path = tmp_path / "memories.json"
    entry = {"id": "win-gear", "title": "Win the gear", "turn": 10}
    path.write_text(json.dumps({"completed": [entry, {**entry, "turn": 20}]}))
    assert Memory.load(path).data["completed"] == [entry]
