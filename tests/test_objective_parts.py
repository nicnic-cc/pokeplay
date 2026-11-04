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
from objectives import OBJECTIVES_FILE, Context, ObjectiveBook, isSatisfied, readVars

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
SWITCHES = "the lock on his door opens when you find two switches"


def _namedFlags() -> set:
    lua = (REPO / "harness/mGBA/mgba_server.lua").read_text()
    table = re.search(r"local NAMED_FLAGS = \{(.*?)\n\}", lua, re.DOTALL)
    assert table
    return set(re.findall(r"^\s*(\w+) = \{", table.group(1), re.MULTILINE))


@pytest.mark.noemu
def test_everyConditionalPartCanShowAndHide():
    """Each part's `until` and `after` is read without a warning, holds with every named flag set and var raised, and fails with none."""
    flags = _namedFlags()
    table = json.loads((REPO / "harness/flag_ids.json").read_text())  # decomp names need the set ids, not the state's
    allIds = set(table["flags"].values()) | {i for ids in table["short"].values() for i in ids}
    raised, zero = dict.fromkeys(table["vars"].values(), 0xFFFF), dict.fromkeys(table["vars"].values(), 0)
    parts = [(o["id"], p) for o in json.loads(OBJECTIVES_FILE.read_text())["objectives"]
             for p in (o["detail"] if isinstance(o["detail"], list) else []) if isinstance(p, dict)]
    assert parts
    for oid, part in parts:
        assert part.get("text") and (part.get("until") or part.get("after")), (oid, part)
        for key in ("until", "after"):
            if key not in part:
                continue
            warnings = io.StringIO()
            with contextlib.redirect_stdout(warnings):
                held = isSatisfied(part[key], Context({"flags": dict.fromkeys(flags, True)}, setFlags=allIds, setVars=raised))
                unheld = isSatisfied(part[key], Context({"flags": dict.fromkeys(flags, False)}, setFlags=set(), setVars=zero))
            assert not warnings.getvalue(), (oid, warnings.getvalue())
            assert held and not unheld, (oid, part[key])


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


def _shown(objectiveId: str, setIds: set, setVars=None) -> str:
    book = ObjectiveBook.load()
    objective = book.at(book.indexOf(objectiveId))
    return objective.detailText(Context({}, setFlags=set(setIds), setVars={} if setVars is None else setVars))


@pytest.mark.noemu
def test_everyPartShowsWithNoFlagAndHidesWithAll():
    """With nothing set every part without an `after` shows, with all set and every var raised only the plain and `after`-only parts stay: the sweep cannot say so for decomp names."""
    table = json.loads((REPO / "harness/flag_ids.json").read_text())
    allIds = set(table["flags"].values()) | {i for ids in table["short"].values() for i in ids}
    raised, zero = dict.fromkeys(table["vars"].values(), 0xFFFF), dict.fromkeys(table["vars"].values(), 0)
    for objective in ObjectiveBook.load().objectives:
        if not isinstance(objective.detail, list):
            continue
        plain = " ".join(p if isinstance(p, str) else p["text"] for p in objective.detail
                         if isinstance(p, str) or ("after" in p and "until" not in p))
        warnings = io.StringIO()
        with contextlib.redirect_stdout(warnings):
            none = objective.detailText(Context({}, setFlags=set(), setVars=zero))
            everything = objective.detailText(Context({}, setFlags=allIds, setVars=raised))
        assert not warnings.getvalue(), (objective.id, warnings.getvalue())
        assert none == " ".join(p if isinstance(p, str) else p["text"] for p in objective.detail
                                if isinstance(p, str) or "after" not in p), objective.id
        assert everything == plain, objective.id


@pytest.mark.noemu
@pytest.mark.parametrize("names, pc, talk", [([], False, False), (["FLAG_TEMP_2"], True, False),
                                             (["FLAG_HELPED_BILL_IN_SEA_COTTAGE"], False, True)])
def test_billsPcStepShowsOnlyBetweenTheTeleporterAndTheCellSeparator(names, pc, talk):
    """BILL_IN_TELEPORTER is FLAG_TEMP_2 (Route25_SeaCottage scripts.inc): set when Bill walks in, cleared when the PC runs."""
    flags = json.loads((REPO / "harness/flag_ids.json").read_text())["flags"]
    text = _shown("get-ss-ticket", {flags[n] for n in names})
    assert ("Use the PC in the cottage" in text) == pc
    assert ("Talk to Bill for the S.S. Ticket" in text) == talk


@pytest.mark.noemu
def test_theGhostSentenceGoesOnceTheGhostIsCalmed():
    """The game sets VAR_MAP_SCENE_POKEMON_TOWER_6F to 1 when the ghost is calmed (PokemonTower_6F scripts.inc) and no script sets it back."""
    var = json.loads((REPO / "harness/flag_ids.json").read_text())["vars"]["VAR_MAP_SCENE_POKEMON_TOWER_6F"]
    ghost = "a ghost blocks the stairs"
    assert ghost in _shown("rescue-mr-fuji", set())
    assert ghost in _shown("rescue-mr-fuji", set(), {var: 0})
    for value in (1, 2):
        text = _shown("rescue-mr-fuji", set(), {var: value})
        assert ghost not in text and "On the seventh floor beat the three Rockets" in text


@pytest.mark.noemu
def test_theGhostSentenceStaysWhenTheVarsCannotBeRead():
    """A game that cannot be read must not drop a step: it shows, and the warning says why."""
    def unreadable():
        raise RuntimeError("no emulator")
    warnings = io.StringIO()
    with contextlib.redirect_stdout(warnings):
        book = ObjectiveBook.load()
        text = book.at(book.indexOf("rescue-mr-fuji")).detailText(Context({}, setFlags=set(), setVars=unreadable))
    assert "a ghost blocks the stairs" in text and "could not read the game's vars" in warnings.getvalue()


@pytest.mark.parametrize("state, value", [("pallet_out", False), ("lab_starters", True)])
def test_aVarConditionReadsTheSavedGame(ai, state, value):
    """Oak sets VAR_MAP_SCENE_PALLET_TOWN_OAK to 1 when he stops the player in the grass: 0 in pallet_out, 1 in lab_starters.
    No saved state is past the Pokemon Tower ghost (route12_snorlax_flute has the flute without FLAG_RESCUED_MR_FUJI), so its var is 0 in both."""
    load(ai, state)
    ctx = Context(ai.client.game_state(), setVars=lambda: readVars(ai.client))
    warnings = io.StringIO()
    with contextlib.redirect_stdout(warnings):
        assert isSatisfied({"var": {"VAR_MAP_SCENE_PALLET_TOWN_OAK": 1}}, ctx) == value
        assert not isSatisfied({"var": {"VAR_MAP_SCENE_POKEMON_TOWER_6F": 1}}, ctx)
    assert not warnings.getvalue()


@pytest.mark.noemu
def test_theCardKeySentenceGoesOnceTheLastDoorIsOpen():
    """FLAG_SILPH_11F_DOOR is the door to Giovanni's room, set by the door's own script and cleared by none."""
    flags = json.loads((REPO / "harness/flag_ids.json").read_text())["flags"]
    key = "Open the locked doors with the Card Key"
    assert key in _shown("beat-giovanni-silph", set())
    text = _shown("beat-giovanni-silph", {flags["FLAG_SILPH_11F_DOOR"]})
    assert key not in text and "Giovanni is with Silph's president" in text and "Beat Giovanni" in text
