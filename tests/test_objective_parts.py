"""objectives.py's Objective.detailText: a part of an objective's detail shows until the save proves its step done.

The sweep over objectives.json needs no emulator; the Vermilion Gym pair loads states: deploy/test-box.sh run tests/test_objective_parts.py
"""

import contextlib
import io
import json
import re
import shutil
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import gametime
import player_ai
from objectives import OBJECTIVES_FILE, Context, isSatisfied

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
SWITCHES = "the lock on his door opens when you find two switches"


def _namedFlags() -> set:
    lua = (REPO / "harness/mGBA/mgba_server.lua").read_text()
    table = re.search(r"local NAMED_FLAGS = \{(.*?)\n\}", lua, re.DOTALL)
    assert table
    return set(re.findall(r"^\s*(\w+) = \{", table.group(1), re.MULTILINE))


@pytest.mark.noemu
def test_everyConditionalPartCanShowAndHide():
    """Each part's `until` is read without a warning, holds with every named flag set and fails with none."""
    flags = _namedFlags()
    parts = [(o["id"], p) for o in json.loads(OBJECTIVES_FILE.read_text())["objectives"]
             for p in (o["detail"] if isinstance(o["detail"], list) else []) if isinstance(p, dict)]
    assert parts
    for oid, part in parts:
        assert part.get("text") and part.get("until"), (oid, part)
        warnings = io.StringIO()
        with contextlib.redirect_stdout(warnings):
            held = isSatisfied(part["until"], Context({"flags": dict.fromkeys(flags, True)}))
            unheld = isSatisfied(part["until"], Context({"flags": dict.fromkeys(flags, False)}))
        assert not warnings.getvalue(), (oid, warnings.getvalue())
        assert held and not unheld, (oid, part["until"])


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


def load(ai, name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    gametime.sleep(ai.client, 0.5)


@pytest.fixture(scope="module")
def ai(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("harness")
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
    return player_ai.PlayerAI(cfg)


@pytest.mark.parametrize("state, shown", [("vermilion_city_gym", True), ("vermilion_gym_open", False)])
def test_theSwitchSentenceGoesOnceTheDoorIsOpen(ai, state, shown):
    """Flag 0x264 is clear in vermilion_city_gym and set in vermilion_gym_open."""
    load(ai, state)
    text = ai.observe().objectiveText
    assert "Beat Lt. Surge" in text
    assert (SWITCHES in text) == shown
