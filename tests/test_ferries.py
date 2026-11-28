"""The Seagallop ferry (pokefirered data/scripts/seagallop.inc): each harbor's sailor is a planner link to every harbor
its menus offer, shut until the scene vars that open the menu hold, and a walk talks to the sailor and picks the
harbor. Reads the ROM, and plays tests/states/vermilion_city_gym for a walk from Vermilion to Five Island:
deploy/test-box.sh run tests/test_ferries.py
"""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from objectives import varId
from one_turn import loadState, newPlayer, play
from pathfinder import Pathfinder
from test_story_objectives import setStory

VERMILION_SCENE = "VAR_MAP_SCENE_VERMILION_CITY"  # 3 once the S.S. Anne has sailed
PASS_SCENE = "VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F"  # 1 with the Tri-Pass, 5 with the Rainbow Pass
CINNABAR_SCENE = "VAR_MAP_SCENE_CINNABAR_ISLAND"  # 4 once Bill's ship may take the player back to Vermilion
SEVII = set(range(8))  # Vermilion, One to Seven


def offered(origin: int, scene: int, cinnabar: int, rainbow: bool) -> set[int]:
    """The ids the sailor at origin offers, read off seagallop.inc by hand: the menu depends on the Rainbow Pass's
    scene var, then on Bill's. Vermilion's sailor also needs the S.S. Anne gone, so scene is 3 for every call."""
    if origin in (9, 10):
        return {0}
    if rainbow:
        return SEVII - {origin}
    if origin == 0:
        return {1, 2, 3} if scene >= 1 else set()
    islands = {1: {2, 3}, 2: {1, 3}}.get(origin, {1, 2})
    return islands | ({0} if cinnabar >= 4 else set())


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


@pytest.mark.noemu
@pytest.mark.parametrize("scene, cinnabar, rainbow", [(0, 0, False), (1, 0, False), (4, 0, False), (4, 4, False),
                                                      (5, 0, True), (5, 4, True), (6, 4, True)])
def test_every_harbor_links_what_its_sailor_offers(maps, planner, scene, cinnabar, rainbow):
    vars = {varId(VERMILION_SCENE): 3, varId(PASS_SCENE): scene, varId(CINNABAR_SCENE): cinnabar}
    maps.show(planner, set(), vars)
    ids = {maps.names[at]: i for i, (at, _) in maps.sailings.items()}
    for origin, (at, _) in maps.sailings.items():
        name = maps.names[at]
        open_ = {ids[c["toMap"]] for c in maps.connections[name] if c["type"] == "ferry" and not c.get("shut")}
        # Cinnabar has a pier but no sailor: Bill's cutscene is its only ship
        assert open_ == (set() if origin == 8 else offered(origin, scene, cinnabar, rainbow)), (name, vars)
    assert not any(c["toMap"] == maps.names[maps.sailings[i][0]] for c in maps.ferries for i in rommaps.TICKET_SHIPS)
    vermilion = maps.names[maps.sailings[0][0]]
    for dest in range(1, 8):
        harbor = maps.names[maps.sailings[dest][0]]
        plan = planner.planToTile(vermilion, maps.sailings[0][1], harbor, maps.sailings[dest][1])
        assert plan["found"] == (rainbow or (dest <= 3 and scene >= 1)), (harbor, vars)


def test_a_walk_sails_from_vermilion_to_five_island_and_on_to_seven_island():
    """Seven Island is on the second page of the Rainbow Pass's list, behind its OTHER line."""
    ai = newPlayer()
    loadState(ai, "vermilion_city_gym")
    for name, value in ((VERMILION_SCENE, 3), (PASS_SCENE, 5), (CINNABAR_SCENE, 4)):
        setStory(ai.client, name, value)

    play(ai, ["a"])  # the state's trash can text
    play(ai, ["goto", "Vermilion", "City"])  # goto reaches the places the report lists: Five Island is one from the pier
    five = play(ai, ["goto", "Five", "Island"])
    where = (ai.nav.locate() or {}).get("mapName", "")
    seven = play(ai, ["goto", "Seven", "Island", "Harbor"])

    assert "FiveIsland" in where, five
    assert "SevenIsland" in (ai.nav.locate() or {}).get("mapName", ""), seven
