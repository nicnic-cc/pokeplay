"""Navigator._run: a walk that fails while a battle is starting says interrupted, in battle, whichever exit failed it.

A step onto a warp that starts an encounter fails the walk's next look before in_battle is on. The encounter is
random, so the battle comes from tests/states/battle_action_menu.ss0 and the failed walk is a fake _walk.
Runs in the box against the live emulator: deploy/test-box.sh run tests/test_walk_battle.py
"""

import shutil
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
import gametime
import player_ai  # noqa: F401  (puts locationTracking on sys.path for navigator)
from navigator import BOX_STOP, Navigator

STATES = Path(__file__).parent / "states"
BOX_STATES = Path("/data/states")
WARP_STUCK = ("standing on 1-1-MtMoon_1F (5, 5), which the route says opens onto 1-2-MtMoon_B1F, "
              "but no direction triggered the change.")


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


def navOn(state: str) -> Navigator:
    if not (STATES / f"{state}.ss0").exists():
        pytest.skip(f"no tests/states/{state}.ss0")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{state}.ss0", BOX_STATES / f"test_{state}.ss0")
    assert stateCommand(f"LOAD test_{state}") == "OK"
    n = Navigator()
    assert n.client is not None
    gametime.sleep(n.client, 0.5)
    return n


def failedWalk(nav, status, reason):
    nav._walk = lambda planFn, description, maxSteps, onArrive: nav._result(status, description, 3, reason)
    return nav._run(lambda m, t, caps: None, "go to Mt Moon B1F", 20)


@pytest.mark.parametrize("status, reason", [
    ("stuck", WARP_STUCK),
    ("stuck", "blocked 4x heading Up from 1-1-MtMoon_1F (5, 6)"),
    ("gave_up", "exceeded step budget"),
    ("drifted", "left Route3 onto MtMoon_1F while pacing"),
    ("interrupted", BOX_STOP),
])
def test_a_failed_walk_into_a_battle_is_interrupted(status, reason):
    nav = navOn("battle_action_menu")
    try:
        assert failedWalk(nav, status, reason) == {
            "status": "interrupted", "goal": "go to Mt Moon B1F", "steps": 3, "reason": "in battle"}
    finally:
        nav.close()


@pytest.mark.parametrize("state, status, reason", [
    ("pallet_out", "stuck", WARP_STUCK),
    ("nurse_welcome", "interrupted", BOX_STOP),
])
def test_a_failed_walk_with_no_battle_keeps_its_verdict_at_once(state, status, reason):
    nav = navOn(state)
    try:
        begun = gametime.frame(nav.client)
        assert failedWalk(nav, status, reason)["reason"] == reason
        ended = gametime.frame(nav.client)
        assert begun is not None and ended is not None
        assert ended - begun < gametime.FPS
    finally:
        nav.close()
