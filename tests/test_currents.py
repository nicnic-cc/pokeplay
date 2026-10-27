"""A current carries a surfer its way (pokefirered ForcedMovement_Pushed*ByCurrent): on every map in the ROM, the
planner leaves a current tile only its way, unless the tile there is solid, which ends the push.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_currents.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from pathfinder import DIRECTIONS, Pathfinder

# MB_EASTWARD_CURRENT .. MB_SOUTHWARD_CURRENT, pokefirered include/constants/metatile_behaviors.h
CARRIES = {0x50: "Right", 0x51: "Left", 0x52: "Up", 0x53: "Down"}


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


def test_a_surfer_leaves_a_current_only_its_way(maps, planner):
    carried, wrong = 0, []
    for (bank, number), name in maps.names.items():
        layout = tiles._layout(maps.rom, bank, number)
        grid = planner._mapGrid(name)
        for (x, y), (collision, behaviour) in layout.items():
            way = CARRIES.get(behaviour)
            if way is None or collision:
                continue
            dx, dy = DIRECTIONS[way]
            ahead = layout.get((x + dx, y + dy))
            if ahead is not None and ahead[0]:
                continue  # the push stops at once: the surfer steers from here
            carried += 1
            out = {t for t, _ in planner._walkableNeighbors(grid, (x, y), {"surf"})}
            if not out <= {(x + dx, y + dy)}:
                wrong.append((name, (x, y), way, sorted(out)))
    assert carried, "no current in the ROM: this test checks nothing"
    assert not wrong, f"{len(wrong)} of {carried} current tiles let a surfer off another way, first: {wrong[:3]}"
