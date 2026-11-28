"""What a load does to the model's memory: Runner.loaded rebuilds progress from the game, cuts the log and notes, and drops the failed walks (run.py).

And Runner.autosave never saves the game before the map. Runs against a test box's emulator: deploy/test-box.sh run tests/test_load.py
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import player_ai
from run import Runner
from test_screens import BOX_STATES, load, stateCommand


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def test_load_puts_the_objective_back_where_the_game_is(ai):
    load("bedroom")
    mem = ai.memory
    tid = ai.client.game_state()["player"]["trainer_id"]
    mem.data.update(trainer_id=tid, objective_index=5, objective_id="ahead", objective_title="Ahead",
                    completed=[{"id": f"o{i}", "title": f"O{i}", "turn": i} for i in range(5)])
    mem.data["notes"] = [{"turn": 3, "text": "the lighthouse key opens the north gate", "time": "2000-01-01T00:00:00"}]
    mem.recordFail("3-19", "goto north gate", 4, "stuck")
    mem.save()

    Runner(ai).loaded("test_bedroom")
    assert not mem.isFresh  # the sync worked: the next turn plays on, not in catch-up

    for data in (mem.data, json.loads(ai.cfg.memoriesPath.read_text())):
        assert data["objective_index"] == 0
        assert data["completed"] == []
        assert data["trainer_id"] == tid
        assert [n["text"] for n in data["notes"]] == ["the lighthouse key opens the north gate"]
        assert "failed" not in data  # a walk that failed after the save


def test_load_past_mt_moon_lands_past_its_objectives(ai):
    """In Cerulean's gym neither Mt Moon objective's `done` holds, so only their skip_if gets past them."""
    load("cerulean_gym")
    mem = ai.memory
    mem.data.update(trainer_id=ai.client.game_state()["player"]["trainer_id"], objective_index=0)
    mem.save()

    Runner(ai).loaded("test_cerulean_gym")
    ids = [o.id for o in ai.book.objectives]
    assert mem.data["objective_index"] > ids.index("cross-mt-moon")


SAVED = datetime(2026, 3, 14, 9, 30, 0)


def at(minutes: int) -> str:
    return (SAVED + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def seedBranch(ai, tmp_path) -> Runner:
    """A fake save at SAVED, two turns before it and two after, a note on each side."""
    states = tmp_path / "states"
    states.mkdir()
    (states / "orchard.ss0").write_bytes(b"")
    os.utime(states / "orchard.ss0", (SAVED.timestamp(), SAVED.timestamp()))
    lines = [{"time": at(-2), "turn": 7, "action": "move north"},
             "not json at all",
             {"time": at(0), "turn": 8, "action": "talk"},
             {"time": at(1), "turn": 9, "action": "move west"},
             {"time": at(3), "turn": 10, "action": "use ladder"}]
    ai.cfg.logPath.write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines))
    ai.memory.data["notes"] = [{"turn": 7, "text": "the miller wants three apples", "time": at(-2)},
                               {"turn": 9, "text": "the ladder is behind the barn", "time": at(1)}]
    ai.memory.save()
    ai.turn = 10
    return Runner(ai, states=states)


def test_load_cuts_the_log_and_later_notes_at_the_save(ai, tmp_path):
    seedBranch(ai, tmp_path).loaded("orchard")

    kept = ai.cfg.logPath.read_text().splitlines()
    assert [json.loads(x)["turn"] for x in kept if x.startswith("{")] == [7, 8]
    assert "not json at all" in kept
    (side,) = tmp_path.glob("run-abandoned-*.jsonl")
    assert [json.loads(x)["turn"] for x in side.read_text().splitlines()] == [9, 10]
    assert ai.turn == 8
    disk = json.loads(ai.cfg.memoriesPath.read_text())
    assert disk["turns_played"] == 8
    assert [n["text"] for n in disk["notes"]] == ["the miller wants three apples"]


def test_load_keeps_later_notes_when_asked(ai, tmp_path):
    seedBranch(ai, tmp_path).loaded("orchard", keepNotes=True)

    disk = json.loads(ai.cfg.memoriesPath.read_text())
    assert len(disk["notes"]) == 2


def test_load_with_a_garbled_log_leaves_it_and_carries_on(ai, tmp_path):
    runner = seedBranch(ai, tmp_path)
    ai.cfg.logPath.write_bytes(b'{"time": "2026-03-14T09:40:00", "turn": 3}\n\xff\xfe torn write\n')
    runner.loaded("orchard")

    assert b"\xff\xfe" in ai.cfg.logPath.read_bytes()
    assert not list(tmp_path.glob("run-abandoned-*.jsonl"))
    assert [n["text"] for n in json.loads(ai.cfg.memoriesPath.read_text())["notes"]] == ["the miller wants three apples"]


@pytest.mark.parametrize(("state", "saves"), [("intro_oak", False), ("bedroom", True)])
def test_autosave_skips_the_game_before_the_map(ai, tmp_path, monkeypatch, state, saves):
    """A title-screen autosave became the newest save, and the next box boot loaded it (2026-10-29)."""
    import run
    calls = []
    monkeypatch.setattr(run, "stateCommand", lambda command, **_: calls.append(command) or "OK")
    load(state)
    Runner(ai, autosaveEvery=1, states=tmp_path).autosave(ai.observe())
    assert bool(calls) == saves, calls


def test_save_renames_the_temp_onto_the_final_state():
    """A killed box leaves a temp file, never a cut .ss0 for the boot load or the page's state list."""
    load("bedroom")
    name = "test_safe_save"
    final = BOX_STATES / f"{name}.ss0"
    temp = BOX_STATES / f"{name}.ss0.tmp"
    final.unlink(missing_ok=True)
    temp.unlink(missing_ok=True)

    started = datetime.now()
    assert stateCommand(f"SAVE {name}") == "OK"
    finished = datetime.now()

    assert final.exists()
    assert not temp.exists()
    assert sorted(BOX_STATES.glob(f"{name}*")) == [final]
    savedAt = datetime.fromtimestamp(final.stat().st_mtime)
    assert started <= savedAt <= finished
    assert stateCommand(f"LOAD {name}") == "OK"
