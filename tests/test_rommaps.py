"""harness/rommaps.py: the planner's map data built from the ROM, and upstream's Pathfinder planning on it.

Reads only the ROM and the tileData JSONs, so it leaves the live game alone: docker exec -w /repo pp pytest tests/test_rommaps.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "vendor/aiPlaysPokemon/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
import rommaps
import tiles
from pathfinder import WALKABLE_TYPES, Pathfinder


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



def test_fossilsWallOffTheWayNorth(planner, maps):
    """Mt Moon's fossils block the gap north until one is taken: a plan that walked through them made heal turn
    back each time they came on screen, and step forward again when they left it."""
    b2f = "1-3-MtMoon_B2F"
    for start in ((14, 12), (14, 11)):
        plan = planner.planToObjectCategory("pokemon_center", b2f, start)
        assert plan["target"]["map"] == "16-0-Route4_PokemonCenter_1F", (start, plan["target"])
    maps.show(planner, {0x2F, 0x30})  # both hide flags set: the fossils are gone
    try:
        plan = planner.planToObjectCategory("pokemon_center", b2f, (14, 12))
        assert plan["target"]["map"] == "7-3-CeruleanCity_PokemonCenter_1F", plan["target"]
    finally:
        maps.show(planner, set())


def test_everyItemBallIsAPlace(planner, maps):
    """A ball whose script is not finditem (a starter, a gift, the Silph Scope) is still a place named for what
    it holds: the objective's hint says `goto bulbasaur`, and a wall there knew no such place."""
    for (bank, number), name in maps.names.items():
        for obj in tiles.mapEvents(maps.rom, bank, number)["objects"]:
            x, y = obj["tile"]
            if obj["graphics"] == rommaps.ITEM_BALL and obj["script"]:
                assert maps.tileData[name]["items"].get(f"{y},{x}"), (name, obj["tile"])
    lab = {mapName for mapName, *_ in planner.itemIndex["bulbasaur"]}
    assert lab == {"4-3-PalletTown_ProfessorOaksLab"}, lab
