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
from objectives import OBJECTIVES_FILE, Context, ObjectiveBook, isSatisfied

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
    table = json.loads((REPO / "harness/flag_ids.json").read_text())  # decomp names need the set ids, not the state's
    allIds = set(table["flags"].values()) | {i for ids in table["short"].values() for i in ids}
    parts = [(o["id"], p) for o in json.loads(OBJECTIVES_FILE.read_text())["objectives"]
             for p in (o["detail"] if isinstance(o["detail"], list) else []) if isinstance(p, dict)]
    assert parts
    for oid, part in parts:
        assert part.get("text") and part.get("until"), (oid, part)
        warnings = io.StringIO()
        with contextlib.redirect_stdout(warnings):
            held = isSatisfied(part["until"], Context({"flags": dict.fromkeys(flags, True)}, setFlags=allIds))
            unheld = isSatisfied(part["until"], Context({"flags": dict.fromkeys(flags, False)}, setFlags=set()))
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


def _shown(objectiveId: str, setIds: set) -> str:
    book = ObjectiveBook.load()
    objective = book.at(book.indexOf(objectiveId))
    return objective.detailText(Context({}, setFlags=set(setIds)))


@pytest.mark.noemu
def test_everyPartShowsWithNoFlagAndHidesWithAll():
    """With no flag set every part shows, with all set only the plain text stays: the existing sweep cannot say so for decomp names."""
    table = json.loads((REPO / "harness/flag_ids.json").read_text())
    allIds = set(table["flags"].values()) | {i for ids in table["short"].values() for i in ids}
    for objective in ObjectiveBook.load().objectives:
        if not isinstance(objective.detail, list):
            continue
        plain = " ".join(p for p in objective.detail if isinstance(p, str))
        warnings = io.StringIO()
        with contextlib.redirect_stdout(warnings):
            none = objective.detailText(Context({}, setFlags=set()))
            everything = objective.detailText(Context({}, setFlags=allIds))
        assert not warnings.getvalue(), (objective.id, warnings.getvalue())
        assert none == " ".join(p if isinstance(p, str) else p["text"] for p in objective.detail), objective.id
        assert everything == plain, objective.id


@pytest.mark.noemu
def test_theGhostSentenceGoesOnceARocketOnTheSeventhFloorIsBeaten():
    """A trainer's flag stays set, and the stairs are only reachable once the ghost is calmed, which the game keeps in a var no until reads."""
    flags = json.loads((REPO / "harness/flag_ids.json").read_text())["flags"]
    ghost = "a ghost blocks the stairs"
    assert ghost in _shown("rescue-mr-fuji", set())
    for grunt in ("TRAINER_TEAM_ROCKET_GRUNT_19", "TRAINER_TEAM_ROCKET_GRUNT_20", "TRAINER_TEAM_ROCKET_GRUNT_21"):
        text = _shown("rescue-mr-fuji", {flags[grunt]})
        assert ghost not in text and "On the seventh floor beat the three Rockets" in text


@pytest.mark.noemu
def test_theCardKeySentenceGoesOnceTheLastDoorIsOpen():
    """FLAG_SILPH_11F_DOOR is the door to Giovanni's room, set by the door's own script and cleared by none."""
    flags = json.loads((REPO / "harness/flag_ids.json").read_text())["flags"]
    key = "Open the locked doors with the Card Key"
    assert key in _shown("beat-giovanni-silph", set())
    text = _shown("beat-giovanni-silph", {flags["FLAG_SILPH_11F_DOOR"]})
    assert key not in text and "Giovanni is with Silph's president" in text and "Beat Giovanni" in text
