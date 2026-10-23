"""hooks.install's notes (harness/notes.py): each note shows its age, map and goal, 'that goal is done' once that
objective is finished, and `unnote <words>` drops only the notes holding those words.

Pure logic on a memory file in a temp folder, no emulator: docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_notes.py
"""

import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
VENDOR = ROOT / "vendor" / "aiPlaysPokemon"
for p in (ROOT / "harness", VENDOR, VENDOR / "locationTracking"):
    sys.path.insert(0, str(p))
import hooks
import notes
import player_ai
from objectives import Objective, ObjectiveBook

hooks.install(player_ai)
pytestmark = pytest.mark.noemu

LANTERN = Objective(id="lantern", title="Find the brass lantern", done={"badges": 8})
BRIDGE = Objective(id="bridge", title="Cross the rope bridge", done={"badges": 8})
PATCHED: Any = player_ai  # what hooks.install added (Memory.place, Actions.unnote) is not in the vendor types


def memory(tmp_path) -> Any:
    return player_ai.Memory(path=tmp_path / "memories.json", data=copy.deepcopy(player_ai.Memory.DEFAULTS))


def objectiveBlock(mem, turn: int) -> str:
    """The hooked PlayerAI._objectiveBlock, on the objective after LANTERN."""
    mem.index = 1
    ai = SimpleNamespace(cfg=SimpleNamespace(useObjectives=True, noteLimit=6), book=ObjectiveBook(objectives=[LANTERN, BRIDGE]),
                         memory=mem, turn=turn)
    return PATCHED.PlayerAI._objectiveBlock(ai, {"player": {}})


def test_note_from_a_finished_goal_says_so(tmp_path):
    mem = memory(tmp_path)
    mem.place = notes.where("Mossy Lane", LANTERN)
    mem.note("walk north past the mill", turn=10)
    mem.complete(LANTERN, turn=20)
    mem.data["notes"].insert(0, {"turn": 3, "text": "the bakery sells bread"})  # written before notes had a place
    mem.place = notes.where("Rope Bridge", BRIDGE)
    mem.note("the bridge creaks on the left", turn=30)

    block = objectiveBlock(mem, 30)

    assert '- walk north past the mill (written 20 turns ago, on Mossy Lane, while your goal was ' \
           '"Find the brass lantern": that goal is done)' in block
    assert "- the bakery sells bread (written 27 turns ago)" in block
    assert '- the bridge creaks on the left (written this turn, on Rope Bridge, while your goal was ' \
           '"Cross the rope bridge")' in block
    assert notes.HEADER not in block  # upstream's bare list is gone, not shown twice
    assert block.startswith("YOUR OBJECTIVE (2 of 2): Cross the rope bridge")


def test_unnote_drops_only_matching_notes(tmp_path):
    mem = memory(tmp_path)
    for text in ("walk north past the mill", "the mill door is locked", "the bakery sells bread"):
        mem.note(text, turn=1)
    actions = SimpleNamespace(memory=mem)

    assert PATCHED.Actions.unnote(actions, ["Mill", "door"]) == 'dropped 1 note containing "Mill door"'
    assert [n["text"] for n in mem.notes()] == ["walk north past the mill", "the bakery sells bread"]
    with pytest.raises(player_ai.ActionError, match="no note contains"):
        PATCHED.Actions.unnote(actions, ["lighthouse"])
    assert len(mem.notes()) == 2
    assert player_ai.parseCommand("unnote the mill") == ("unnote", ["mill"])
