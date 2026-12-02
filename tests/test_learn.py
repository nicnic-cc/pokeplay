"""Navigator._walk learns a step the game refused on ground the planner calls open: the next plan goes round it, and
the learned step is dropped once the player is on another map. A tap swallowed once, as the first after a door, is
not a wall. A walk through a warp returns only once the arrival lets go of the controls. A walk across the warp
pads of one map (Sabrina's gym) fires each pad instead of walking on from beside it.

Runs in the box against the live emulator, from tests/states/bedroom.ss0, game_corner_prize_noroute.ss0,
hideout_b1f_stairs.ss0 and saffron_gym_pads.ss0:
deploy/test-box.sh run tests/test_learn.py
"""

import shutil
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
import game
import gametime
import player_ai  # noqa: F401  (puts locationTracking on sys.path for navigator)
from navigator import Navigator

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
    n = Navigator()
    gametime.sleep(n.client, 0.5)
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
    p = vars(game.position(nav.client))
    assert (p["x"], p["y"]) == (2, 5)
    assert HIDDEN in nav.pf.tileData[BEDROOM]["blockedSteps"]
    downstairs = next(c for c in nav.pf.connections[BEDROOM] if c["toMap"] != BEDROOM)
    result = nav.goToTile(downstairs["toMap"], downstairs["toTile"])
    assert result["status"] == "arrived", result
    assert HIDDEN not in nav.pf.tileData[BEDROOM]["blockedSteps"]


def test_the_first_step_out_of_a_door_is_not_learned_as_a_wall():
    """The Game Corner's door leaves the player on a strip whose only way on is right: a tap swallowed there once,
    learned as a wall, shut the strip off from the rest of Celadon City (2026-10-28)."""
    if not (STATES / "game_corner_prize_noroute.ss0").exists():
        pytest.skip("no tests/states/game_corner_prize_noroute.ss0: a state from a played game, not remade")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "game_corner_prize_noroute.ss0", BOX_STATES / "test_game_corner.ss0")
    assert stateCommand("LOAD test_game_corner") == "OK"
    n = Navigator()
    try:
        gametime.sleep(n.client, 0.5)
        result = n.goToTile("3-6-CeladonCity", (39, 21))
        assert result["status"] == "arrived", result
    finally:
        if n.client is not None:
            n.client.close()


def test_a_walk_down_stairs_returns_once_the_arrival_lets_go():
    """Rocket Hideout B1F's arrival from the Game Corner holds the controls 1.8 s past the position settling, so the
    next report read it as a box (2026-10-28)."""
    if not (STATES / "hideout_b1f_stairs.ss0").exists():
        pytest.skip("no tests/states/hideout_b1f_stairs.ss0: a state from a played game, not remade")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "hideout_b1f_stairs.ss0", BOX_STATES / "test_hideout_stairs.ss0")
    assert stateCommand("LOAD test_hideout_stairs") == "OK"
    n = Navigator()
    try:
        gametime.sleep(n.client, 0.5)
        for target in ("10-14-CeladonCity_GameCorner", "1-42-RocketHideout_B1F"):
            here = n.locate()
            assert here is not None
            way = next(c for c in n.pf.connections[here["mapName"]] if c["toMap"] == target)
            assert n.goToTile(way["toMap"], way["toTile"])["status"] == "arrived"
            assert not n.controlsLocked(), f"held on arriving at {target}"
    finally:
        if n.client is not None:
            n.client.close()


def test_a_walk_across_warp_pads_of_one_map_fires_them():
    """Saffron Gym joins its rooms by pads that land on the same map. The plan drops the hop, so the walk pressed the
    first step after the landing from beside the pad and 192 gym walks gave up at 300 steps (2026-11-04)."""
    if not (STATES / "saffron_gym_pads.ss0").exists():
        pytest.skip("no tests/states/saffron_gym_pads.ss0: a state from a played game, not remade")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "saffron_gym_pads.ss0", BOX_STATES / "test_saffron_gym.ss0")
    assert stateCommand("LOAD test_saffron_gym") == "OK"
    n = Navigator()
    try:
        gametime.sleep(n.client, 0.5)
        result = n.goToTile("14-3-SaffronCity_Gym", (15, 10))
        assert result["status"] == "arrived", result
        p = vars(game.position(n.client))
        assert (p["x"], p["y"]) == (15, 10)
    finally:
        if n.client is not None:
            n.client.close()
