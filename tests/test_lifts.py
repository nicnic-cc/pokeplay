"""Lifts (pokefirered *_Elevator maps): every floor a lift's panel offers is a planner link out of its doors, and
a floor the panel refuses without a flag is shut until it is set. Giovanni's end of Rocket Hideout B4F is reached
only by the lift, which needs the lift key.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_lifts.py
"""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from pathfinder import Pathfinder

# floors per lift, counted in pokefirered's *_Elevator/scripts.inc: the panel's To* scripts
FLOORS = {"RocketHideout_Elevator": 3, "SilphCo_Elevator": 11, "CeladonCity_DepartmentStore_Elevator": 5,
          "TrainerTower_Elevator": 1}
LIFT_KEY = 677  # FLAG_CAN_USE_ROCKET_HIDEOUT_LIFT


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


@pytest.fixture(scope="module")
def planner(maps) -> Iterator[Pathfinder]:
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf.mapGraph.clear()  # Pathfinder() built it from rommaps.need()'s own connections, which show() never marks
    pf._buildMapGraph()
    pf._buildSemanticIndexes()
    pf._reachCache = {}
    yield pf
    maps.show(pf, set())
    tiles.setChanged({})


def _named(maps, suffix):
    return next(name for name in maps.names.values() if name.split("-", 2)[2] == suffix)


def test_every_floor_a_lift_offers_is_planned_to(maps, planner):
    maps.show(planner, {LIFT_KEY})
    found = {}
    for (bank, number), name in maps.names.items():
        rides = rommaps.lifts(maps.rom, bank, number)
        if not rides:
            continue
        found[name.split("-", 2)[2]] = len(rides)
        # where the walk stands inside: the lift's landing from its first floor
        inside = next(tuple(c["toTile"]) for conns in maps.connections.values() for c in conns if c["toMap"] == name)
        for line, to, tile, _, _ in rides:
            links = [c for c in maps.connections[name] if c["type"] == "lift" and c["line"] == line]
            assert links and all(c["toMap"] == maps.names[to] and tuple(c["toTile"]) == tile for c in links), (name, line)
            plan = planner.planToTile(name, inside, maps.names[to], tile)
            assert plan["found"], (name, line, maps.names[to])
    assert found == FLOORS


def test_giovannis_end_of_b4f_needs_the_lift_key(maps, planner):
    # B2F's stairs from B1F's lower floor land beside B2F's lift door (pokefirered RocketHideout_B2F/map.json)
    b2f, b4f, start = _named(maps, "RocketHideout_B2F"), _named(maps, "RocketHideout_B4F"), (23, 12)
    landing = next(tuple(c["toTile"]) for c in maps.lifts if c["toMap"] == b4f)
    maps.show(planner, set())
    assert not planner.planToTile(b2f, start, b4f, landing)["found"]
    maps.show(planner, {LIFT_KEY})
    plan = planner.planToTile(b2f, start, b4f, landing)
    assert plan["found"]
    assert [m for m, _, _ in plan["path"]][-2:] == [_named(maps, "RocketHideout_Elevator"), b4f]
