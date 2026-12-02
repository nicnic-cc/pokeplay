"""A walk on a boulder map whose way is over water is never refused as no_route (Navigator._boulderPlan).

boulders.route walks dry floor only, so a way no push opens is the plain plan's. Reads only the ROM, so it leaves the
live game alone: deploy/test-box.sh run tests/test_boulder_water.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from navigator import Navigator
from pathfinder import WATER, Pathfinder

CAPS = {"strength", "surf"}
FRESH_HIDDEN = {0x58}  # as tests/test_boulders.py: Route 23 sets it


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


@pytest.fixture(scope="module")
def planner(maps) -> Pathfinder:
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf._buildMapGraph()
    pf._buildSemanticIndexes()
    pf._reachCache = {}
    return pf


@pytest.fixture(autouse=True)
def fresh(maps, planner):
    maps.show(planner, set(FRESH_HIDDEN))
    yield
    maps.show(planner, set())
    tiles.setChanged({})


class _Client:
    """A client with no boulder moved and no flag set: every boulder stands where the ROM puts it."""

    def read_range(self, address, length):
        return bytes(length)

    def read(self, specs):
        return bytes(0x120)  # the flags range, every bit clear


def _ram(maps, name, tile):
    bank, number = next(k for k, v in maps.names.items() if v == name)
    return bank, number, *tile


def _walkFrom(maps, planner, monkeypatch, name, start, goal):
    """(what _boulderPlan returns, whether the plain plan with every boulder and shut tile in the way finds the goal)."""
    monkeypatch.setattr(rommaps, "load", lambda *a: maps)
    nav = Navigator(pathfinder=planner, client=_Client(), connect=False)
    planFn = lambda m, t, caps: planner.planToTile(m, t, name, goal, capabilities=caps)
    puzzle = maps.puzzle(planner, name)
    walls = {tile for _, tile, _, _, _ in maps.boulders[name]} | {t for _, shut in puzzle.shut for t in shut}
    planner.avoid = {name: walls}
    free = planFn(name, start, CAPS)["found"]
    planner.avoid = {}
    return nav._boulderPlan(planFn, name, start, _ram(maps, name, start), CAPS, set()), free


def test_noBoulderMapRefusesAWayOverWater(maps, planner, monkeypatch):
    # Every landing on water (a fall between Seafoam's currents) to every exit of its map: where the plain plan finds a
    # way with no boulder moved, the walk plans it instead of answering no_route.
    checked = 0
    for name in maps.boulders:
        grid = maps.tileData[name]["tiles"]
        landings = {tuple(c["toTile"]) for conns in planner.connections.values() for c in conns if c["toMap"] == name}
        exits = {tuple(c["fromTile"]) for c in planner.connections[name] if c["toMap"] != name}
        for start in sorted(t for t in landings if grid[t[1]][t[0]] == WATER):
            for goal in sorted(exits):
                outcome, free = _walkFrom(maps, planner, monkeypatch, name, start, goal)
                if free:
                    checked += 1
                    assert outcome != "no_route", (name, start, goal)
    assert checked, "no landing on water has a way off: the check covers nothing"
