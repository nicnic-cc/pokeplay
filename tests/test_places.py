"""PLACES YOU CAN WALK TO: a map keeps every one of its own exits on the list, however far and however many.

Reads only the ROM: deploy/test-box.sh run tests/test_places.py
"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import player_ai
import rommaps
from pathfinder import RETURN_TARGET, Pathfinder


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    maps = rommaps.RomMaps(str(roms[0]))
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    return pf


def _exits(pf, curMap):
    return [c for c in pf.connections.get(curMap, [])
            if c.get("toTile") and c.get("toMap") not in (None, curMap, RETURN_TARGET)]


def _shown(pf, curMap):
    """The names _places lists when ten dead-end doors stand nearer than every exit of curMap."""
    limit = player_ai.Config().destinationLimit
    near = [{"kind": "npc", "category": "npc", "name": f"Shopkeeper {i}", "map": curMap, "tile": (0, 0),
             "found": True, "steps": i} for i in range(1, limit + 1)]
    far = [{"kind": "exit", "category": player_ai.EXIT_CATEGORY, "name": player_ai.friendlyMapName(m), "map": m,
            "tile": (0, 0), "found": True, "steps": 100 + i}
           for i, m in enumerate(sorted({c["toMap"] for c in _exits(pf, curMap)}))]
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(pf=pf), cfg=SimpleNamespace(destinationLimit=limit)))
    obs = player_ai.Observation(turn=1, state={}, fix=None)
    obs.destinations = player_ai.PlayerAI._keepOwnExits(ai, near + far, curMap)
    return obs._places(limit)


def test_everyMapListsAllItsExits(planner):
    missing = {}
    for curMap in planner.connections:
        shown = _shown(planner, curMap)
        lost = [m for m in {c["toMap"] for c in _exits(planner, curMap)}
                if f"  {player_ai.friendlyMapName(m)}  " not in shown]
        if lost:
            missing[curMap] = lost
    assert not missing


def test_shipCorridorListsTheCaptainsOffice(planner):
    assert "  SS Anne Captains Office  " in _shown(planner, "1-6-SSAnne_2F_Corridor")


def test_mapNamesSplitGluedCapitals(planner):
    glued = [n for n in map(player_ai.friendlyMapName, planner.connections) if re.search(r"[A-Z]{2}[a-z]", n)]
    assert not glued


@pytest.mark.parametrize("asked", ["S.S. Anne", "ss anne", "SS Anne"])
def test_gotoNamesTheShip(planner, asked):
    names = sorted({player_ai.friendlyMapName(c["toMap"]) for c in _exits(planner, "3-5-VermilionCity")})
    assert player_ai._bestMatch(asked, [(n, n) for n in names]) == ("SS Anne Exterior", "SS Anne Exterior")


def test_aNumberStillHasToMatch():
    assert player_ai._bestMatch("Route 2", [("Route 22", "Route 22")]) is None


def _goto(pf, curMap, asked):
    """Actions.goto on curMap whose list holds only curMap's exits: the reply it refuses with, or "go to <place>"."""
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": curMap, "tile": (0, 0)})
    obs.destinations = [{"category": player_ai.EXIT_CATEGORY, "name": player_ai.friendlyMapName(m), "map": m,
                         "tile": (0, 0), "found": True, "steps": 1, "interact": False}
                        for m in sorted({c["toMap"] for c in _exits(pf, curMap)})]
    walked = SimpleNamespace(goToTile=lambda *a, **k: k["label"], goTo=lambda name, **k: f"go to {name}", pf=pf)
    ai = cast(player_ai.Actions, SimpleNamespace(
        observation=obs, nav=walked, cfg=SimpleNamespace(moveBudget=1), lastTarget=None,
        _requireNoDialog=lambda: None, _onScreen=lambda: (None, []), _describeRun=lambda r: r))
    try:
        return player_ai.Actions.goto(ai, asked.split())
    except player_ai.ActionError as e:
        return str(e)


def test_gotoAMapNameNeverWalksElsewhere(planner):
    planner.objectIndex = {}
    wrong = {}
    for curMap in planner.connections:
        here = player_ai.friendlyMapName(curMap)
        if not _goto(planner, curMap, here).startswith("you are already on"):
            wrong[curMap] = here
        listed = {c["toMap"] for c in _exits(planner, curMap)}
        far = {c["toMap"] for m in listed for c in _exits(planner, m)} - listed - {curMap}
        for m in far:
            name = player_ai.friendlyMapName(m)
            reply = _goto(planner, curMap, name)
            went = player_ai._tokens(reply.removeprefix("go to "))
            asked = player_ai._tokens(name)
            if reply.startswith("go to ") and not (player_ai._spans(went, asked) or player_ai._spans(asked, went)):
                wrong[curMap] = f"{name} -> {reply}"
    assert not wrong
