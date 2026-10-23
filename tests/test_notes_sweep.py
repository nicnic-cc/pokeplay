"""Sweep repros for harness/notes.py: `unnote` with no word characters, and a refreshed note's place after a load.

Pure logic on a memory file in a temp folder, no emulator.
"""

import copy
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path("/repo")
VENDOR = ROOT / "vendor" / "aiPlaysPokemon"
for p in (ROOT / "harness", VENDOR, VENDOR / "locationTracking", "/app"):
    sys.path.insert(0, str(p))
import hooks
import notes
import player_ai
from objectives import Objective
from run import Runner

hooks.install(player_ai)
pytestmark = pytest.mark.noemu

GATE = Objective(id="gate", title="Open the north gate", done={"badges": 8})
PIER = Objective(id="pier", title="Reach the pier", done={"badges": 8})
PATCHED: Any = player_ai


def memory(tmp_path) -> Any:
    return player_ai.Memory(path=tmp_path / "memories.json", data=copy.deepcopy(player_ai.Memory.DEFAULTS))


def seeded(tmp_path) -> Any:
    mem = memory(tmp_path)
    mem.note("the gym door is on the west side", turn=1)
    mem.note("the miller wants three apples", turn=2)
    return mem


def test_unnote_of_only_punctuation_keeps_every_note(tmp_path):
    """Words with no letter or digit match nothing: ValueError, and all notes stay."""
    mem = seeded(tmp_path)
    with pytest.raises(ValueError):
        notes.drop(mem, "---")
    assert len(mem.data["notes"]) == 2


@pytest.mark.parametrize("words", ["all", "Everything!"])
def test_unnote_all_keeps_every_note(tmp_path, words):
    """'all' and 'everything' would clear every note through Memory.forget: refused."""
    mem = seeded(tmp_path)
    with pytest.raises(ValueError):
        notes.drop(mem, words)
    assert len(mem.data["notes"]) == 2


def test_control_unnote_drops_only_the_matching_note(tmp_path):
    mem = seeded(tmp_path)
    assert notes.drop(mem, "gym door").startswith("dropped 1 note")
    assert [n["text"] for n in mem.data["notes"]] == ["the miller wants three apples"]


def test_a_rewritten_note_does_not_carry_a_place_the_save_never_saw(tmp_path):
    """Written at T0 on A, saved at T1, rewritten on B: cutting after T1 drops it or leaves place A, never B."""
    mem = memory(tmp_path)
    mem.place = notes.where("Mossy Lane", GATE)
    mem.note("the gate sticks in the rain", turn=5)
    mem.data["notes"][0]["time"] = "2026-03-14T09:00:00"  # T0
    savedAt = datetime.fromisoformat("2026-03-14T09:30:00")  # T1
    mem.place = notes.where("Rope Pier", PIER)
    mem.note("the gate sticks in the rain", turn=40)  # upstream refresh: new turn, same time, our stamp: place B
    runner = SimpleNamespace(player=SimpleNamespace(memory=mem))

    Runner.cutNotes(runner, savedAt, False)  # type: ignore[arg-type]

    for n in mem.data["notes"]:
        assert n.get("map") != "Rope Pier" and n.get("goal") != PIER.title, n
