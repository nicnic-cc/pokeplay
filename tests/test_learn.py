"""Navigator._walk learns a step the game refused on ground the planner calls open: the next plan goes round it, and
the learned step is dropped once the player is on another map.

Runs in the box against the live emulator, from tests/states/bedroom.ss0:
docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_learn.py
"""

import shutil
import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
import hooks
import player_ai
from navigator import Navigator

hooks.install(player_ai)  # as harness/run.py does

STATES = Path(__file__).parent / "states"
BOX_STATES = Path("/data/states")
BEDROOM = "4-1-PalletTown_PlayersHouse_2F"
HIDDEN = [2, 4, "Down"]  # a barrier: the game refuses (2, 4) -> (2, 5), the way round is (1, 4), (1, 5)


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


@pytest.fixture
def nav():
    """A Navigator in the bedroom, standing on (2, 3) above the barrier, with the barrier hidden from its planner."""
    if not (STATES / "bedroom.ss0").exists():
        pytest.skip("no tests/states/bedroom.ss0: remake it with tests/make_states.py")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "bedroom.ss0", BOX_STATES / "test_bedroom.ss0")
    assert stateCommand("LOAD test_bedroom") == "OK"
    time.sleep(0.5)
    n = Navigator()
    steps = n.pf.tileData[BEDROOM]["blockedSteps"]
    kept = list(steps)
    try:
        assert n.goToTile(BEDROOM, (2, 3))["status"] == "arrived"
        steps.remove(HIDDEN)
        n.pf._reachCache.clear()
        yield n
    finally:
        steps[:] = kept
        n.pf._reachCache.clear()
        if n.client is not None:
            n.client.close()


def test_a_refused_step_is_learned_and_walked_round(nav):
    result = nav.goToTile(BEDROOM, (2, 5))
    assert result["status"] == "arrived", result
    p = nav.client.position()
    assert (p["x"], p["y"]) == (2, 5)
    assert HIDDEN in nav.pf.tileData[BEDROOM]["blockedSteps"]
    downstairs = next(c for c in nav.pf.connections[BEDROOM] if c["toMap"] != BEDROOM)
    result = nav.goToTile(downstairs["toMap"], downstairs["toTile"])
    assert result["status"] == "arrived", result
    assert HIDDEN not in nav.pf.tileData[BEDROOM]["blockedSteps"]
