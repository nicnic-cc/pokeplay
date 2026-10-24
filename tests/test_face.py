"""POSITION's facing and Navigator._face: the turn before an interact press keeps the player on the approach tile.

Runs in the box against the live emulator, from tests/states/pallet_out.ss0:
docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_face.py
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
START = (4, 8)  # RAM tile on pallet_out reached walking Left, open floor left and right of it
REST = 0.6      # longer than any tap plus its step


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


@pytest.fixture
def nav():
    """A Navigator on pallet_out, the player at rest on START facing Left, its facing guess unknown."""
    if not (STATES / "pallet_out.ss0").exists():
        pytest.skip("no tests/states/pallet_out.ss0")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "pallet_out.ss0", BOX_STATES / "test_pallet_out.ss0")
    assert stateCommand("LOAD test_pallet_out") == "OK"
    time.sleep(0.5)
    n = Navigator()
    client = n.client
    assert client is not None
    for _ in range(4):
        client.tap("Left", 16)
        time.sleep(REST)
        if client.position()["x"] <= START[0]:
            break
    p = client.position()
    assert ((p["x"], p["y"]), p["facing"]) == (START, "Left")
    yield n
    client.close()


def here(nav):
    p = nav.client.position()
    return (p["x"], p["y"]), p["facing"]


def test_position_facing_follows_a_turn_and_a_walk(nav):
    nav.client.tap("Up", 4)
    time.sleep(REST)
    assert here(nav) == (START, "Up")
    nav.client.tap("Right", 16)
    time.sleep(REST)
    assert here(nav) == ((START[0] + 1, START[1]), "Right")


def test_interact_turn_stays_on_the_approach_tile(nav):
    """An interact plan facing open floor, with the guess wrong: the run ends on the approach tile, facing it, A pressed."""
    goal, plans = {}, []

    def plan(curMap, curTile, caps):
        goal.setdefault("tile", curTile)
        plans.append(curTile)
        p = nav.pf.planToTile(curMap, curTile, curMap, goal["tile"], capabilities=caps)
        return {**p, "interact": {"face": "Left", "press": "A"}}

    nav.facing = "Right"
    result = nav._run(plan, "face left", 20)
    time.sleep(REST)
    assert result["status"] == "arrived"
    assert here(nav) == (START, "Left")
    assert len(plans) == 1, f"replanned from {plans[1:]}"


@pytest.mark.parametrize("direction", ["Left", "Right"])
def test_face_from_the_guess_alone_walks_back(nav, direction):
    """A server with no facing field: the guess is all _face has, and a tap that walked is undone."""
    real = nav._positionState
    nav._positionState = lambda: {k: v for k, v in (real() or {}).items() if k != "facing"} or None
    if direction == "Right":
        nav.client.tap("Right", 4)
        time.sleep(REST)
    nav.facing = None
    assert nav._face(direction)
    time.sleep(REST)
    assert here(nav) == (START, direction)
