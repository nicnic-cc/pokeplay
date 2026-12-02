"""The position read's facing and Navigator._face: the turn before an interact press keeps the player on the approach tile.

Runs in the box against the live emulator, from tests/states/pallet_out.ss0:
deploy/test-box.sh run tests/test_face.py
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
    n = Navigator()
    client = n.client
    assert client is not None
    gametime.sleep(client, 0.5)
    for _ in range(4):
        client.tap("Left", 16)
        gametime.sleep(client, REST)
        if vars(game.position(client))["x"] <= START[0]:
            break
    p = vars(game.position(client))
    assert ((p["x"], p["y"]), p["facing"]) == (START, "Left")
    yield n
    client.close()


def here(nav):
    p = vars(game.position(nav.client))
    return (p["x"], p["y"]), p["facing"]


def test_position_facing_follows_a_turn_and_a_walk(nav):
    nav.client.tap("Up", 4)
    gametime.sleep(nav.client, REST)
    assert here(nav) == (START, "Up")
    nav.client.tap("Right", 16)
    gametime.sleep(nav.client, REST)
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
    gametime.sleep(nav.client, REST)
    assert result["status"] == "arrived"
    assert here(nav) == (START, "Left")
    assert len(plans) == 1, f"replanned from {plans[1:]}"


def test_a_sign_the_turn_opens_is_not_closed_by_the_a(nav, monkeypatch):
    """The game reads a sign faced Up or Down while the pad is held, so a turn toward one can open it; the A after
    that closed it again. Both are timing: whether a 4-frame turn is still held when it lands (16 frames always is),
    and whether the A comes before the text has printed, when it only finishes it (a wait makes it after)."""
    import navigator
    monkeypatch.setattr(navigator, "TURN_FRAMES", 16)
    tap = nav._tap
    monkeypatch.setattr(nav, "_tap", lambda button, *a: (button != "A" or gametime.sleep(nav.client, REST), tap(button, *a)))

    def plan(curMap, curTile, caps):
        p = nav.pf.planToTile(curMap, curTile, curMap, curTile, capabilities=caps)
        return {**p, "interact": {"face": "Up", "press": "A"}, "target": {"map": curMap, "tile": list(curTile)}}

    assert nav._run(plan, "examine the sign above", 20)["status"] == "arrived"
    assert here(nav) == (START, "Up")
    assert nav._boxUp()


@pytest.mark.parametrize("direction", ["Left", "Right"])
def test_face_from_the_guess_alone_walks_back(nav, direction):
    """A server with no facing field: the guess is all _face has, and a tap that walked is undone."""
    real = nav._positionState
    nav._positionState = lambda: {k: v for k, v in (real() or {}).items() if k != "facing"} or None
    if direction == "Right":
        nav.client.tap("Right", 4)
        gametime.sleep(nav.client, REST)
    nav.facing = None
    assert nav._face(direction)
    gametime.sleep(nav.client, REST)
    assert here(nav) == (START, direction)
