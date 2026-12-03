"""A load keeps the turn count of an objective the game still has the player on (Runner.rebuildProgress in run.py).

Runs against a test box's emulator: deploy/test-box.sh run tests/test_load_turns.py
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import game
import player_ai
from run import Runner
from test_screens import load


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def remember(ai, objective: str, started: int):
    ai.memory.data.update(trainer_id=game.state(ai.client, rom=ai.maps.rom)["player"]["trainer_id"], objective_index=0,
                          objective_id=objective, objective_started_turn=started)
    ai.memory.save()
    ai.turn = 600


def test_load_to_the_same_objective_keeps_when_it_started(ai):
    load("bedroom")
    first = ai.book.objectives[0].id
    remember(ai, first, started=100)

    Runner(ai).loaded("test_bedroom")

    assert ai.memory.data["objective_id"] == first
    assert ai.memory.data["objective_started_turn"] == 100
    assert ai.memory.turnsOnObjective(ai.turn) == 500


def test_load_to_another_objective_starts_its_count_now(ai):
    load("bedroom")
    remember(ai, "an-objective-the-game-is-past", started=100)

    Runner(ai).loaded("test_bedroom")

    assert ai.memory.data["objective_started_turn"] == ai.turn
