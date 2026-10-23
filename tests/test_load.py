"""What a load does to the model's memory: Runner.loaded rebuilds progress from the game (harness/run.py, Memory.rewind).

Runs in the box against the live emulator: docker exec -w /repo pp pytest tests/test_load.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import hooks
import player_ai
from run import Runner
from test_screens import load

hooks.install(player_ai)  # as harness/run.py does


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
    mem.note("the lighthouse key opens the north gate", 3)
    mem.save()

    Runner(ai).loaded("test_bedroom")

    for data in (mem.data, json.loads(ai.cfg.memoriesPath.read_text())):
        assert data["objective_index"] == 0
        assert data["completed"] == []
        assert data["trainer_id"] == tid
        assert [n["text"] for n in data["notes"]] == ["the lighthouse key opens the north gate"]
