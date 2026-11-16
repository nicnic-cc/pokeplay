"""Strength puzzles (boulders.py, RomMaps.puzzle): the pushes the walk plans, replayed on the ROM's maps.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_boulders.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from boulders import Puzzle, route, shutTiles, ways
from pathfinder import DIRECTIONS, WALKABLE_TYPES, Pathfinder

CAPS = {"strength", "surf"}
# FLAG_HIDE_VICTORY_ROAD_2F_BOULDER: Route 23 sets it, and 3F's boulder clears it by falling through the hole
FRESH_HIDDEN = {0x58}
SCENES = {0x4064: 0, 0x4065: 0, 0x4066: 0, 0x4067: 0}  # VAR_MAP_SCENE_VICTORY_ROAD_*: 100 once a switch is pressed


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


def _named(maps, suffix) -> str:
    return next(n for n in maps.names.values() if n.endswith(suffix))


def test_victoryRoadFromItsEntrance(maps, planner):
    """From Route 23's door into Victory Road to the Indigo Plateau, each map's first leg is replayed as the game
    would: every push moves the boulder it names one tile, a switch sets its scene var, a fall clears the flag that
    shows its twin below. Then the walk goes on from where the leg leads, as the live walk does."""
    hidden, vars_, kept = set(FRESH_HIDDEN), dict(SCENES), {}
    indigo = _named(maps, "IndigoPlateau_Exterior")
    door = next(c for c in planner.connections[indigo] if "PokemonCenter" in c["toMap"])
    target = (indigo, tuple(door["fromTile"]))
    route23 = _named(maps, "Route23")
    entrance = next(c for c in planner.connections[route23] if c["toMap"].endswith("VictoryRoad_1F"))
    here, pushed, floors = (entrance["toMap"], tuple(entrance["toTile"])), 0, set()
    try:
        for _ in range(12):
            maps.show(planner, hidden, vars_)
            name = here[0]
            if name not in maps.boulders:
                path = planner.findPath(*here, *target, capabilities=CAPS)
                assert path, here
                entry = next((i for i, (m, *_) in enumerate(path) if m in maps.boulders), None)
                if entry is None:
                    break
                here = path[entry][0], tuple(path[entry][1:])
                continue
            floors.add(name)
            stones = [kept.get((name, i)) or (None if hide in hidden else tile)
                      for i, (_, tile, hide, _, _) in enumerate(maps.boulders[name])]
            legs = route(maps, planner, here, tuple(stones), target, hidden, CAPS)
            assert legs, here
            _, pushes, _, after = legs[0]
            puzzle = maps.puzzle(planner, name)
            for stand, direction, i in pushes:
                dx, dy = DIRECTIONS[direction]
                assert stones[i] == (stand[0] + dx, stand[1] + dy), (name, stand, direction)
                to = (stones[i][0] + dx, stones[i][1] + dy)
                if to in puzzle.holes:
                    stones[i] = None
                    hidden.discard(maps.boulders[name][i][4])
                    hidden.add(maps.boulders[name][i][2])
                    continue
                stones[i] = to
                if to in dict(puzzle.shut):
                    trigger = next(t for t in tiles.mapEvents(maps.rom, *maps.maps[name])["triggers"] if t["tile"] == to)
                    vars_[trigger["var"]], kept[name, i] = 100, to
            pushed += len(pushes)
            assert after, here  # the target is off Victory Road
            here = after
        else:
            pytest.fail("Victory Road went round in circles")
        assert floors == {_named(maps, f"VictoryRoad_{f}") for f in ("1F", "2F", "3F")}
        assert all(v == 100 for v in vars_.values()), vars_
        assert pushed
    finally:
        maps.show(planner, set())
        tiles.setChanged({})


def test_everyBoulderMapFromEachWayIn(maps, planner):
    """Every map with a boulder, from each open tile a warp or edge lands on: its puzzle builds and some way off it
    is found within the budget. A landing on water (a fall between Seafoam's currents) is not open floor: its way
    off is the plain plan's, checked in tests/test_boulder_water.py."""
    maps.show(planner, set())
    stranded = set()
    try:
        for name in maps.boulders:
            puzzle = maps.puzzle(planner, name)
            exits = frozenset(tuple(c["fromTile"]) for c in planner.connections[name] if c["toMap"] != name)
            stones = tuple(tile for _, tile, _, _, _ in maps.boulders[name])
            for x, y in {tuple(c["toTile"]) for conns in planner.connections.values() for c in conns
                         if c["toMap"] == name}:
                if puzzle.grid[y][x] in WALKABLE_TYPES and not ways(puzzle, (x, y), stones, frozenset(), exits):
                    stranded.add(name.split("-", 2)[2])
    finally:
        tiles.setChanged({})
    assert not stranded


def test_aSwitchWithABoulderOnItShutsNothing(maps):
    """A boulder pushed onto Victory Road 1F's switch left the barrier listed as a wall, so the next step of the walk
    found no way and the model was told a boulder was in the way. Every switch on every map follows the rule."""
    seen = 0
    for name, switches in maps.switches.items():
        shut = tuple((switch, frozenset(sets)) for switch, sets in switches.items())
        puzzle = Puzzle(grid=(), refused=frozenset(), shut=shut, holes=frozenset())
        for switch, tiles_ in shut:
            seen += 1
            assert tiles_ <= shutTiles(puzzle, ()), name
            assert not tiles_ & shutTiles(puzzle, (switch,)), name
    assert seen
