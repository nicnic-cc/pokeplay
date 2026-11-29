"""player_ai's notes (notes.py): each note shows its age, map and goal, 'that goal is done' once that
objective is finished, and `unnote <words>` drops only the notes holding those words.

Pure logic on a memory file in a temp folder, no emulator: deploy/test-box.sh run tests/test_notes.py
"""

import copy
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking", ROOT / "web"):
    sys.path.insert(0, str(p))
import notes
import player_ai
from objectives import Objective, ObjectiveBook
from run import Runner

pytestmark = pytest.mark.noemu

LANTERN = Objective(id="lantern", title="Find the brass lantern", done={"badges": 8})
BRIDGE = Objective(id="bridge", title="Cross the rope bridge", done={"badges": 8})
PATCHED: Any = player_ai  # Any: the tests pass fakes (SimpleNamespace) as self


def memory(tmp_path) -> Any:
    return player_ai.Memory(path=tmp_path / "memories.json", data=copy.deepcopy(player_ai.Memory.DEFAULTS))


def objectiveBlock(mem, turn: int) -> str:
    """PlayerAI._objectiveBlock, on the objective after LANTERN."""
    mem.index = 1
    ai = SimpleNamespace(cfg=SimpleNamespace(useObjectives=True, noteLimit=6), book=ObjectiveBook(objectives=[LANTERN, BRIDGE]),
                         memory=mem, turn=turn, dexCaught=None, _foeLines=lambda _s, _o: [])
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


def noteRunner(tmp_path, mem) -> Runner:
    """A runner with no game, so queued note writes can be checked on the memory alone."""
    player: Any = SimpleNamespace(memory=mem, turn=7, inbox=SimpleNamespace(), run=lambda: None,
                                  cfg=SimpleNamespace(logPath=tmp_path / "run.jsonl", noteLimit=6))
    return Runner(player)


def test_note_writes_change_the_next_report(tmp_path):
    mem = memory(tmp_path)
    mem.place = notes.where("Mossy Lane", LANTERN)
    mem.note("the mill door is locked", turn=3)
    mem.note("the bakery sells bread", turn=4)
    mem.data["notes"][0]["time"] = "2026-03-14T09:00:00"
    mem.data["notes"][1]["time"] = "2026-03-14T09:10:00"
    firstId = mem.data["notes"][0]["id"]
    runner = noteRunner(tmp_path, mem)

    added = runner.queueNote("add", {"text": "the ferry leaves at dawn"})
    assert added["state"] == "applied"
    assert "- the ferry leaves at dawn (written this turn, on Mossy Lane, while your goal was " \
           '"Find the brass lantern")' in objectiveBlock(mem, 7)
    assert mem.data["notes"][-1]["by"] == "user"
    assert "by" not in objectiveBlock(mem, 7)

    edited = runner.queueNote("edit", {"id": firstId, "text": "the mill gate is locked"})
    assert edited["state"] == "applied"
    assert [n["text"] for n in mem.data["notes"]][:2] == ["the mill gate is locked", "the bakery sells bread"]
    assert (mem.data["notes"][0]["turn"], mem.data["notes"][0]["time"]) == (3, "2026-03-14T09:00:00")

    refused = runner.queueNote("edit", {"id": firstId, "text": "the bakery sells bread"})
    assert refused["state"] == "error" and "another note" in refused["error"]

    dropped = runner.queueNote("drop", {"id": firstId})
    assert dropped["state"] == "applied"
    report = objectiveBlock(mem, 7)
    assert "the mill gate is locked" not in report and "the bakery sells bread" in report

    written = [json.loads(line) for line in (tmp_path / "run.jsonl").read_text().splitlines()]
    assert [e["change"] for e in written] == ["add", "edit", "drop"]
    assert all(e["kind"] == "note-change" and "turn" not in e for e in written)
    spec = importlib.util.spec_from_file_location("live", ROOT / "web" / "live.py")
    assert spec and spec.loader
    liveModule = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(liveModule)
    live: Any = liveModule
    live.LOG = tmp_path / "run.jsonl"
    assert live.parsedTurns() == []

    with runner.noteLock:  # a turn or a load holds this while a write is queued
        held = runner.queueNote("add", {"text": "the ferry runs at noon"})
        assert held["state"] == "queued"
        assert "the ferry runs at noon" not in [n["text"] for n in mem.data["notes"]]


def test_legacy_note_gets_an_id_that_survives_a_refresh(tmp_path):
    path = tmp_path / "memories.json"
    path.write_text(json.dumps({"notes": [{"turn": 2, "text": "the gate sticks"}]}))

    first = player_ai.Memory.load(path)
    noteId = first.data["notes"][0]["id"]
    assert noteId
    second = player_ai.Memory.load(path)
    assert second.data["notes"][0]["id"] == noteId

    second.note("  the  gate  sticks  ", turn=9)
    assert len(second.data["notes"]) == 1
    assert second.data["notes"][0]["id"] == noteId
    assert second.data["notes"][0]["text"] == "the gate sticks"
    assert json.loads(path.read_text())["notes"][0]["id"] == noteId


def test_load_keeps_a_user_note_but_cuts_a_later_model_note(tmp_path):
    mem = memory(tmp_path)
    mem.data["notes"] = [
        {"turn": 1, "text": "the early gate", "time": "2026-03-14T09:00:00"},
        {"turn": 5, "text": "the later gate", "time": "2026-03-14T10:00:00"},
        {"turn": 6, "text": "the north ferry", "time": "2026-03-14T10:10:00", "by": "user"},
    ]

    dropped = noteRunner(tmp_path, mem).cutNotes(datetime.fromisoformat("2026-03-14T09:30:00"))

    assert dropped == "1 later notes dropped"
    assert [n["text"] for n in mem.data["notes"]] == ["the early gate", "the north ferry"]
    assert "by" not in objectiveBlock(mem, 6)
