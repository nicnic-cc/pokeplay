"""A person in the way is said to move on only while their movement type, read live, walks (Navigator._standing): a
beaten grunt who faces down was pushed into 20 times, each refusal saying he may move on.

Loads lab_starters (Oak above the player, facing down, no box up) and route4pc_free (a wanderer):
deploy/test-box.sh run tests/test_standing_person.py
"""

import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import gametime
import navigator
import npcs
import player_ai
import rommaps
from conftest import stateCommand

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
WANDERER = 19  # the sprite of route4pc_free's wandering person


@pytest.fixture(scope="module")
def ai(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("harness")
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
    return player_ai.PlayerAI(cfg)


def load(ai, name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    gametime.sleep(ai.client, 0.5)
    ai.nav.loaded()


def test_aRefusedStepIntoAStanderSaysHeStays(ai):
    load(ai, "lab_starters")
    ram = ai.nav._ramPos()
    who = npcs.ahead(npcs.read(ai.nav.client, ram), ram, "Up")
    assert who and who.movement in rommaps.STANDING, who
    said = ai.nav.blockedBy("Up")
    assert navigator.STAYS in said and navigator.MAY_MOVE not in said, said


def test_aWandererMayMoveOn(ai):
    load(ai, "route4pc_free")
    walker = next(p for p in npcs.read(ai.nav.client, ai.nav._ramPos()) if p.gfx == WANDERER)
    assert walker.movement not in rommaps.STANDING, walker
    assert navigator.MAY_MOVE in ai.nav._standing(walker.tile, walker)
