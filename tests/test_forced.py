"""Spin arrows and ice move the player by themselves (pokefirered sForcedMovementFuncs): on every map in the ROM, a step
onto one plans to where the game lands the player. A spin goes its arrow's way over any floor, turned by the next arrow,
until a stop tile or a blocked step. Ice slips the way the player came until off the ice or blocked.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_forced.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from pathfinder import DIRECTIONS, WALKABLE_TYPES, Pathfinder

# MB_ICE, MB_SPIN_RIGHT .. MB_SPIN_DOWN, MB_STOP_SPINNING: pokefirered include/constants/metatile_behaviors.h
ICE, STOP = 0x23, 0x58
SPINS = {0x54: "Right", 0x55: "Left", 0x56: "Up", 0x57: "Down"}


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


def _landing(layout, refused, rows, tile, way):
    """Where the game stops a player who stepped onto ``tile`` going ``way``, or None if the slide never stops."""
    spinning, seen = False, set()
    while True:
        behaviour = layout[tile][1]
        if behaviour in SPINS:
            way, spinning = SPINS[behaviour], True
        elif behaviour == STOP or not (behaviour == ICE or spinning):
            return tile
        if (tile, way) in seen:
            return None
        seen.add((tile, way))
        dx, dy = DIRECTIONS[way]
        ahead = (tile[0] + dx, tile[1] + dy)
        if (ahead not in layout or layout[ahead][0] or (*tile, way) in refused
                or rows[ahead[1]][ahead[0]] not in WALKABLE_TYPES):  # an object stands there
            return tile
        tile = ahead


def test_a_step_onto_a_spin_arrow_or_ice_plans_to_where_it_lands(maps, planner):
    checked, wrong = 0, []
    for (bank, number), name in maps.names.items():
        layout = tiles._layout(maps.rom, bank, number)
        if not any(b in SPINS or b == ICE for _, b in layout.values()):
            continue
        refused, grid = tiles.refusedSteps(maps.rom, bank, number), planner._mapGrid(name)
        rows = grid[0]
        for (x, y), (collision, behaviour) in layout.items():
            if collision or not (behaviour in SPINS or behaviour == ICE) or rows[y][x] not in WALKABLE_TYPES:
                continue
            for way, (dx, dy) in DIRECTIONS.items():
                start = (x - dx, y - dy)
                # a player rests on plain floor, a stop tile, or ice a slide was stopped on
                if (start not in layout or layout[start][0] or layout[start][1] in SPINS
                        or rows[start[1]][start[0]] not in WALKABLE_TYPES or (*start, way) in refused):
                    continue
                checked += 1
                expect = _landing(layout, refused, rows, (x, y), way)
                out = {t for t, _ in planner._walkableNeighbors(grid, start, set())}
                if expect is None or expect not in out or (expect != (x, y) and (x, y) in out):
                    wrong.append((name, start, way, expect, sorted(out)))
    assert checked, "no spin arrow or ice in the ROM: this test checks nothing"
    assert not wrong, f"{len(wrong)} of {checked} steps onto a spin arrow or ice plan elsewhere, first: {wrong[:3]}"


def _replay(layout, refused, rows, tile, directions):
    """Where the taps of a one-map plan take the player by the game's rules, or None at a tap the game refuses."""
    for way in directions:
        dx, dy = DIRECTIONS[way]
        ahead = (tile[0] + dx, tile[1] + dy)
        if (ahead not in layout or layout[ahead][0] or (*tile, way) in refused
                or rows[ahead[1]][ahead[0]] not in WALKABLE_TYPES):
            return None
        tile = _landing(layout, refused, rows, ahead, way)
    return tile


@pytest.mark.parametrize("floor, down", [("RocketHideout_B2F", "RocketHideout_B3F"),
                                         ("RocketHideout_B3F", "RocketHideout_B4F")])
def test_the_hideout_plans_ride_the_arrows_to_the_stairs_down(maps, planner, floor, down):
    """The Rocket Hideout's arrow mazes: from each stairs that lands on the floor, a plan to the stairs down whose taps
    end there by the game's rules."""
    (bank, number), name = next((key, n) for key, n in maps.names.items() if n.endswith(floor))
    layout, refused, rows = tiles._layout(maps.rom, bank, number), tiles.refusedSteps(maps.rom, bank, number), \
        planner._mapGrid(name)[0]
    stairs = next(tuple(c["fromTile"]) for c in planner.connections[name] if c["toMap"].endswith(down))
    arrivals = {tuple(c["toTile"]) for other in planner.connections.values() for c in other if c["toMap"] == name}
    assert arrivals
    for start in arrivals - {stairs}:
        plan = planner.planToTile(name, start, name, stairs)
        assert plan["found"], (floor, start)
        assert all(m == name for m, _, _ in plan["path"]), (floor, start, "the plan leaves the floor")
        assert _replay(layout, refused, rows, start, plan["directions"]) == stairs, (floor, start, plan["directions"])
