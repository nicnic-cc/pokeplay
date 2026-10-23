"""harness/rommaps.py: the planner's map data built from the ROM against the paint, and upstream's Pathfinder
planning on it.

Reads only the ROM and the tileData JSONs, so it leaves the live game alone: docker exec -w /repo pp pytest tests/test_rommaps.py
"""

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "vendor/aiPlaysPokemon/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
import rommaps
import tiles
from pathfinder import BLOCKED, WALKABLE_TYPES, WATER, Pathfinder

PAINTED_OPEN = {1, 3, 6, 7, 8}  # walkable, tall grass, ledges; painted doors (9, 10) follow their own convention
# Painted tiles you can walk on that the game's layout calls solid or water, per map, checked by eye on 2026-10-23:
# ledge ends drawn too long (Route 4), corridors the game doesn't have (Mt Moon B2F), shores and fences off by one.
PAINT_ERRORS = {"1-3-MtMoon_B2F": 41, "1-39-VictoryRoad_1F": 12, "1-95-PowerPlant": 2,
                "3-11-SaffronCity_Connection": 22, "3-22-Route4": 8, "3-28-Route10": 32, "3-3-CeruleanCity": 13,
                "3-4-LavenderTown": 9, "3-44-Route25": 6, "3-6-CeladonCity": 34, "3-7-FuchsiaCity": 51}


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


@pytest.fixture(scope="module")
def planner(maps, tmp_path_factory) -> Pathfinder:
    empty = tmp_path_factory.mktemp("empty")
    pf = Pathfinder(tileDataDir=str(empty), connectionDataDir=str(empty), encounterDataDir=str(empty))
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf._buildMapGraph()
    pf._buildSemanticIndexes()
    return pf


def test_romTypesAgreeWithThePaint(maps):
    """Where a painted grid fits the ROM clearly, the paint lets you walk nowhere the game blocks, bar its listed errors."""
    wrong, fitted = {}, 0
    for path in sorted((TRACKING / "tileData").glob("*.json")):
        painted = json.loads(path.read_text())
        bank, number = map(int, path.stem.split("-")[:2])
        fit = tiles.paintedOffset(bank, number, painted["tiles"], maps.rom)
        if fit is None:
            continue
        fitted += 1
        rows = painted["tiles"]
        grid = maps.tileData[path.stem]["tiles"]
        bad = sum(1 for y, row in enumerate(grid) for x, t in enumerate(row)
                  if 0 <= y + fit[1] < len(rows) and 0 <= x + fit[0] < len(rows[0])
                  and rows[y + fit[1]][x + fit[0]] in PAINTED_OPEN and t in (BLOCKED, WATER))
        if bad:
            wrong[path.stem] = bad
    assert fitted >= 45
    assert wrong == PAINT_ERRORS


def test_everyCrossingPressesIntoItsWarp(maps):
    """A door or step-on warp's fromTile plus its press is the warp tile; arrows and stairs press from on the warp."""
    for (bank, number), name in maps.names.items():
        warpTiles = {w["tile"] for w in tiles.mapEvents(maps.rom, bank, number)["warps"]}
        for conn in maps.connections[name]:
            if conn["type"] == "edge":
                continue
            dx, dy = tiles.STEP[conn["press"]]
            x, y = conn["fromTile"]
            assert (x + dx, y + dy) in warpTiles or (x, y) in warpTiles, (name, conn)
            assert maps.tileData[name]["tiles"][y][x] in WALKABLE_TYPES, (name, conn)


@pytest.mark.parametrize("fromMap, fromTile, toMap, toTile", [
    ("4-1-PalletTown_PlayersHouse_2F", (6, 6), "3-19-Route1", (14, 32)),  # bedroom out to Route 1
    ("3-0-PalletTown", (12, 10), "3-1-ViridianCity", (29, 27)),
    ("3-2-PewterCity", (24, 22), "3-22-Route4", (19, 6)),               # to Mt Moon's door, by Route 3
])
def test_plansAcrossMaps(planner, fromMap, fromTile, toMap, toTile):
    path = planner.findPath(fromMap, fromTile, toMap, toTile)
    assert path and path[-1] == (toMap, *toTile)


@pytest.mark.parametrize("fromMap, fromTile, category, inside", [
    ("3-1-ViridianCity", (29, 27), "mart", "5-3-ViridianCity_Mart"),
    ("3-2-PewterCity", (24, 22), "pokemon_center", "6-5-PewterCity_PokemonCenter_1F"),
])
def test_talksAcrossTheCounter(planner, maps, fromMap, fromTile, category, inside):
    """The clerk and the nurse stand behind a counter: the plan ends in front of it, facing them."""
    plan = planner.planToObjectCategory(category, fromMap, fromTile)
    assert plan["found"] and plan["target"]["map"] == inside, plan["reason"]
    (_, x, y), face = plan["path"][-1], plan["interact"]["face"]
    dx, dy = tiles.STEP[face]
    assert tiles._layout(maps.rom, *map(int, inside.split("-")[:2]))[(x + dx, y + dy)][1] == rommaps.COUNTER

