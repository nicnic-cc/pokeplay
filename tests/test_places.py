"""PLACES YOU CAN WALK TO: a busy map keeps its edges, the doors that lead on and its gym on the list, however far.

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


def _mustKeep(pf, curMap):
    """The exits a player needs offered: edges, doors onward (the far map has its own way out) and gyms."""
    keep = set()
    for c in _exits(pf, curMap):
        far = c["toMap"]
        if (c.get("type") == "edge" or far.endswith("_Gym")
                or any(d.get("toMap") not in (None, curMap, RETURN_TARGET) for d in pf.connections.get(far, []))):
            keep.add(far)
    return keep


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


def test_busyMapsListWhatLeadsOn(planner):
    busy = [m for m in planner.connections if len({c["toMap"] for c in _exits(planner, m)}) > player_ai.OWN_EXITS]
    assert "3-5-VermilionCity" in busy
    missing = {}
    for curMap in busy:
        shown = _shown(planner, curMap)
        lost = [m for m in _mustKeep(planner, curMap) if f"  {player_ai.friendlyMapName(m)}  " not in shown]
        if lost:
            missing[curMap] = lost
    assert not missing


def test_vermilionListsTheShipAndTheGym(planner):
    keep = _mustKeep(planner, "3-5-VermilionCity")
    assert {"1-4-SSAnne_Exterior", "9-6-VermilionCity_Gym"} <= keep


def test_mapNamesSplitGluedCapitals(planner):
    glued = [n for n in map(player_ai.friendlyMapName, planner.connections) if re.search(r"[A-Z]{2}[a-z]", n)]
    assert not glued


@pytest.mark.parametrize("asked", ["S.S. Anne", "ss anne", "SS Anne"])
def test_gotoNamesTheShip(planner, asked):
    names = sorted({player_ai.friendlyMapName(c["toMap"]) for c in _exits(planner, "3-5-VermilionCity")})
    assert player_ai._bestMatch(asked, [(n, n) for n in names]) == ("SS Anne Exterior", "SS Anne Exterior")


def test_aNumberStillHasToMatch():
    assert player_ai._bestMatch("Route 2", [("Route 22", "Route 22")]) is None
