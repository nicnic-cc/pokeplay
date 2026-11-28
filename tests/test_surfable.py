"""The planner's water is every behaviour pokefirered's sBehaviorSurfable lists (Seafoam's currents too), on every map.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_surfable.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from pathfinder import BLOCKED, WALKABLE, WALKABLE_TYPES, WATER, Pathfinder
from pathfinder import WATERFALL as PLANNER_WATERFALL

# pokefirered src/metatile_behavior.c sBehaviorSurfable, as MB_ values: pond, fast, deep, waterfall, ocean, unused,
# cycling road water, and the four currents. The planner climbs a waterfall only with Waterfall, never with Surf.
WATERFALL = 0x13
SURFABLE = {0x10, 0x11, 0x12, WATERFALL, 0x15, 0x1A, 0x1B, 0x50, 0x51, 0x52, 0x53}
CURRENTS = range(0x50, 0x54)
ICE = 0x23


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


def _layout(maps, name):
    return tiles._layout(maps.rom, *next(k for k, v in maps.names.items() if v == name))


def test_everySurfableBehaviourIsWaterOnEveryMap(maps):
    # A person's or item's tile is painted over by the object, so those are checked only to not be walkable ground.
    wrong, painted = [], 0
    for (bank, number), name in maps.names.items():
        grid, layout = maps.tileData[name]["tiles"], tiles._layout(maps.rom, bank, number)
        objects = {o["tile"] for o in tiles.mapEvents(maps.rom, bank, number)["objects"]}
        for (x, y), (collision, behaviour) in layout.items():
            if behaviour not in SURFABLE or collision:
                continue  # a solid water tile is a sea's border, which the game refuses even surfing
            if behaviour == WATERFALL:
                ok = grid[y][x] == PLANNER_WATERFALL
            elif (x, y) in objects:
                painted += 1
                ok = grid[y][x] not in WALKABLE_TYPES
            else:
                ok = grid[y][x] == WATER
            if not ok:
                wrong.append((name, x, y, hex(behaviour), grid[y][x]))
    assert painted, "no object stands on water anywhere: the object branch checks nothing"
    assert not wrong, f"{len(wrong)} surfable tiles are not planned as water, first: {wrong[:3]}"


def test_everyWaterfallIsClimbedOnlyWithWaterfall(planner, maps):
    """Every non-solid waterfall is a waterfall tile in the planner. A surfer south of one can step onto it going
    north only with Waterfall; Surf alone never climbs it. Icefall Cave Back stays out of reach until then."""
    wrong, approaches = [], 0
    for (bank, number), name in maps.names.items():
        layout, grid = tiles._layout(maps.rom, bank, number), planner._mapGrid(name)
        refused = {tuple(step) for step in grid[4]}
        for (x, y), (collision, behaviour) in layout.items():
            if behaviour & 0x1FF != WATERFALL:
                continue
            expected = BLOCKED if collision else PLANNER_WATERFALL
            if grid[0][y][x] != expected:
                wrong.append((name, (x, y), "wrong tile type", grid[0][y][x]))
            if collision:
                continue
            below = (x, y + 1)
            if (below not in layout or layout[below][0]
                    or grid[0][below[1]][below[0]] not in (WATER, PLANNER_WATERFALL)
                    or (*below, "Up") in refused):
                continue  # no surfer can stand south of it and start up
            approaches += 1
            if planner._stepTo(grid, below, "Up", {"surf"}) is not None:
                wrong.append((name, (x, y), "climbed with Surf alone"))
            if planner._stepTo(grid, below, "Up", {"surf", "waterfall"}) is None:
                wrong.append((name, (x, y), "not climbed with Waterfall"))
    assert approaches > 50, approaches
    assert not wrong, wrong[:5]
    start, goal = ("3-15-FourIsland", (38, 13)), ("1-113-FourIsland_IcefallCave_Back", (12, 23))
    assert not planner.findPath(*start, *goal, capabilities={"surf"})
    assert planner.findPath(*start, *goal, capabilities={"surf", "waterfall"})


@pytest.mark.parametrize("behaviour", sorted(SURFABLE))
def test_everySurfableBehaviourIsNamedByKinds(behaviour):
    # Walking into a tile the planner calls water must be refused by tiles.py as water too, or _surfAhead never starts.
    kind = tiles.KINDS[behaviour][1]
    assert kind == (tiles.WATERFALL if behaviour == WATERFALL else tiles.WATER)


@pytest.mark.parametrize("suffix", ["SeafoamIslands_B3F", "SeafoamIslands_B4F"])
def test_everyCurrentTileIsWater(maps, suffix):
    name = _named(maps, suffix)
    grid = maps.tileData[name]["tiles"]
    found = {(x, y): grid[y][x] for (x, y), (_, b) in _layout(maps, name).items() if b in CURRENTS}
    assert found
    wrong = {t: ty for t, ty in found.items() if ty != WATER}
    assert not wrong, f"{len(wrong)} of {len(found)} current tiles are not WATER, first: {sorted(wrong.items())[:3]}"


def _crossed(maps, plan):
    return [step for step in plan.get("path") or [] if _layout(maps, step[0])[(step[1], step[2])][1] in CURRENTS]


# (map suffix, from, to): the first pair is dry cave floor all the way, the others end on a current tile, which only
# surfing reaches.
WITHOUT_SURF = [("SeafoamIslands_B3F", (8, 14), (28, 5)), ("SeafoamIslands_B3F", (8, 14), (19, 11)),
                ("SeafoamIslands_B4F", (15, 9), (3, 1))]


@pytest.mark.parametrize("suffix,start,goal", WITHOUT_SURF)
def test_planWithoutSurfCrossesNoCurrent(maps, planner, suffix, start, goal):
    name = _named(maps, suffix)
    crossed = _crossed(maps, planner.planToTile(name, start, name, goal, capabilities=set()))
    assert not crossed, f"{len(crossed)} current tiles walked, first: {crossed[:3]}"


def test_dryPlanStillFoundAcrossFloor(maps, planner):
    name = _named(maps, "SeafoamIslands_B3F")
    assert planner.planToTile(name, (8, 14), name, (28, 5), capabilities=set()).get("path")


def test_pondIsWaterAndIceIsWalkable(maps):
    # Control: where collision is clear, a pond tile (0x10) is typed WATER and ice WALKABLE.
    def types(behaviour):
        return {maps.tileData[name]["tiles"][t[1]][t[0]] for name in maps.names.values()
                for t, (collision, b) in _layout(maps, name).items() if b == behaviour and not collision}

    assert types(0x10) == {WATER}
    assert WALKABLE in types(ICE)
    assert WATER not in types(ICE)
