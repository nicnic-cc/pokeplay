"""rommaps.py: the planner's map data built from the ROM, and upstream's Pathfinder planning on it.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_rommaps.py
"""

import json
import re
import sys
from itertools import pairwise
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "harness/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
import rommaps
import tiles
from pathfinder import (
    BLOCKED,
    CUTTABLE,
    LEDGE_HOP_DIRECTION,
    SMASHABLE_ROCK,
    STRENGTH_BOULDER,
    WALKABLE_TYPES,
    WATER,
    Pathfinder,
)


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
    return pf


def test_rommaps_shares_one_rom_object(maps):
    assert maps.rom is maps.trainers.data
    assert maps.rom is maps.species.data
    assert tiles._rom() is maps.rom


def test_everyCrossingPressesIntoItsWarp(maps):
    """A door or step-on warp's fromTile plus its press is the warp tile; arrows and stairs press from on the warp.
    fromTile is walkable, or an object stands on walkable ground there (Mt Ember's grunts, a boulder)."""
    for (bank, number), name in maps.names.items():
        warpTiles = {w["tile"] for w in tiles.mapEvents(maps.rom, bank, number)["warps"]}
        rom = tiles.romBlocks(maps.rom, bank, number)
        for conn in maps.connections[name]:
            if conn["type"] in ("edge", "ferry"):  # a ferry presses into its sailor, not a warp
                continue
            dx, dy = tiles.STEP[conn["press"]]
            x, y = conn["fromTile"]
            assert (x + dx, y + dy) in warpTiles or (x, y) in warpTiles, (name, conn)
            underObject = (name, x, y) in maps.fixed - maps.warpTiles and maps._typeOf(bank, number, rom[x, y]) in WALKABLE_TYPES
            assert maps.tileData[name]["tiles"][y][x] in WALKABLE_TYPES or underObject, (name, conn)


@pytest.mark.parametrize("fromMap, fromTile, toMap, toTile", [
    ("4-1-PalletTown_PlayersHouse_2F", (6, 6), "3-19-Route1", (14, 32)),  # bedroom out to Route 1
    ("3-0-PalletTown", (12, 10), "3-1-ViridianCity", (29, 27)),
    ("3-2-PewterCity", (24, 22), "3-22-Route4", (19, 6)),               # to Mt Moon's door, by Route 3
])
def test_plansAcrossMaps(planner, fromMap, fromTile, toMap, toTile):
    path = planner.findPath(fromMap, fromTile, toMap, toTile)
    assert path and path[-1] == (toMap, *toTile)


def test_everySeamTileCrosses(planner):
    """Each tile of every map's edge seams, open on both sides: a plan crosses it to the tile it meets. The search
    tried each seam at its first tile only, and a person stands on Cerulean's first tile north, so no plan left
    Cerulean for Route 24."""
    stand, wrong = WALKABLE_TYPES | {WATER}, []
    for name, conns in planner.connections.items():
        for conn in (c for c in conns if c["type"] == "edge"):
            along = (1, 0) if conn["direction"] in ("north", "south") else (0, 1)
            for i in range(conn["width"]):
                (x, y), (tx, ty) = ((a + i * along[0], b + i * along[1]) for a, b in (conn["fromTile"], conn["toTile"]))
                if (planner.tileData[name]["tiles"][y][x] in stand
                        and planner.tileData[conn["toMap"]]["tiles"][ty][tx] in stand
                        and not planner.findPath(name, (x, y), conn["toMap"], (tx, ty), capabilities={"surf"})):
                    wrong.append((name, (x, y), conn["toMap"]))
    assert not wrong, f"{len(wrong)} seam tiles not crossed, first: {wrong[:5]}"


def test_planReentersItsMap(planner):
    """Route 4's top strip east of its ledge opens only onto a pond in Cerulean, reached by surfing in from Route
    24: from Route 4's way into Cerulean, the plan to LASS CRISSY leaves Route 4 and comes back into it."""
    plan = planner.planToTile("3-22-Route4", (107, 10), "3-22-Route4", (75, 3), capabilities={"surf"})
    assert plan["found"], plan["reason"]
    assert {"3-3-CeruleanCity", "3-43-Route24"} <= {m for m, *_ in plan["path"]}
    assert not planner.planToTile("3-22-Route4", (107, 10), "3-22-Route4", (75, 3))["found"]  # no way in on foot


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

def test_plannerStepsAreTheGames(planner, maps):
    """Every step between two open, dry tiles of every map: the planner takes it exactly when the game does. A
    planner that walked a barrier sent goto at Mt Moon B2F's fence about 50 times. Not compared, on purpose: a
    tile the planner paints over (warp, person, item ball, boulder) and a ledge, which have their own rules."""
    wrong = []
    for (bank, number), name in maps.names.items():
        layout, grid = tiles._layout(maps.rom, bank, number), planner._mapGrid(name)
        painted, refused = grid[0], tiles.refusedSteps(maps.rom, bank, number)
        for (x, y), (collision, behaviour) in layout.items():
            if collision or painted[y][x] not in WALKABLE_TYPES:
                continue  # a wall, water, ledge, or a tile the planner paints over
            for direction, (dx, dy) in tiles.STEP.items():
                ahead = layout.get((x + dx, y + dy))
                if ahead is None or ahead[0] or painted[y + dy][x + dx] not in WALKABLE_TYPES:
                    continue
                if painted[y + dy][x + dx] in LEDGE_HOP_DIRECTION or painted[y][x] == BLOCKED:
                    continue
                game = (x, y, direction) not in refused
                # the one-step rule: a step onto a spin arrow or ice goes on to where the slide stops (test_forced.py)
                if game != (planner._stepTo(grid, (x, y), direction, set()) is not None):
                    wrong.append((name, (x, y), direction, "game allows" if game else "game refuses"))
    assert not wrong, f"{len(wrong)} steps differ, first: {wrong[:5]}"


def test_tm46IsReachedFromAbove(planner):
    """Mt Moon B2F's TM46 stands behind a fence seen from the south: the way in is down B1F's ladder, never
    across the fence from row 14 to row 13."""
    plan = planner.planToItem("TM46", "1-3-MtMoon_B2F", (28, 15))
    assert plan["found"], plan["reason"]
    steps = plan["path"]
    assert any(m == "1-2-MtMoon_B1F" for m, *_ in steps), steps
    for (m, x, y), (n, x2, y2) in pairwise(steps):
        assert not (m == n == "1-3-MtMoon_B2F" and (y, y2) == (14, 13)), ((x, y), (x2, y2))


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


def test_blockersNameTheFossil(planner, maps):
    """With both fossils in place there is no way from B2F's south side to Route 4 past B1F, and blockers names
    the fossil the way runs through: told only "no route found", the model wrote that the path was blocked and
    gave up. Once the fossils are gone the way is open, and nothing is named on a way no object shuts."""
    b2f, route4 = "1-3-MtMoon_B2F", ("3-22-Route4", (32, 5))
    assert not planner.planToTile(b2f, (13, 9), *route4)["found"]
    assert maps.blockers(planner, b2f, (13, 9), *route4) == [(b2f, (13, 7), "a fossil")]
    assert not planner.planToTile(b2f, (13, 9), *route4)["found"]  # the walls are back
    assert maps.blockers(planner, b2f, (13, 9), "3-3-CeruleanCity", (107, 3)) == []
    maps.show(planner, {0x2F, 0x30})
    try:
        assert planner.planToTile(b2f, (13, 9), *route4)["found"]
    finally:
        maps.show(planner, set())


def test_unreachedObjectIsStillKnown(planner):
    """Misty is in the index but no plan reaches her from behind Mt Moon's fossils: told "no object named", goto
    said the place did not exist. A name no object has still says so."""
    b2f, name = "1-3-MtMoon_B2F", "LEADER MISTY"
    assert any(e[3] == name for entries in planner.objectIndex.values() for e in entries)
    plan = planner.planToObjectName(name, b2f, (13, 9))
    assert not plan["found"] and "known, but no route" in plan["reason"], plan["reason"]
    assert planner.planToObjectName("NO SUCH NAME", b2f, (13, 9))["reason"] == "no object named 'NO SUCH NAME' known"


def test_blockersNameEveryWallThatShutsAWay(planner, maps):
    """Each object wall of every map lifted alone (a boulder, a cut tree, a fossil): where that opens a tile on its
    map, blockers from beside the wall to that tile names walls, and lifting just those opens the way. Only Mt
    Moon's fossils were seen live, and a wall blockers missed leaves the model with "no route found". The check
    lifts the named walls instead of looking for this one: two fossils side by side shut the same gap, and
    naming either is true."""
    def paint(tiles_):
        for (name, x, y), tile in tiles_.items():
            planner.tileData[name]["tiles"][y][x] = tile
        planner._reachCache.clear()

    grounds = {(name, x, y): ground for name, (x, y), ground, _ in maps.walls
               if planner.tileData[name]["tiles"][y][x] != ground}  # standing, not hidden by show()
    cases = []
    for (name, x, y), ground in grounds.items():
        grid, wall = planner.tileData[name]["tiles"], planner.tileData[name]["tiles"][y][x]
        for dx, dy in tiles.STEP.values():
            sx, sy = x + dx, y + dy
            if not (0 <= sy < len(grid) and 0 <= sx < len(grid[0])) or grid[sy][sx] not in WALKABLE_TYPES:
                continue
            shut = planner._reachableFrom(name, (sx, sy))
            paint({(name, x, y): ground})
            try:
                gained = planner._reachableFrom(name, (sx, sy)) - shut - {(x, y)}
            finally:
                paint({(name, x, y): wall})
            if gained:
                cases.append((name, (sx, sy), min(gained), (x, y)))
                break
    assert cases
    wrong = []
    for name, start, target, wall in cases:
        found = maps.blockers(planner, name, start, name, target)
        named = {(m, *tile): planner.tileData[m]["tiles"][tile[1]][tile[0]] for m, tile, _ in found}
        paint({key: grounds[key] for key in named})
        try:
            opened = planner.planToTile(name, start, name, target)["found"]
        finally:
            paint(named)
        if not opened:
            wrong.append((name, wall, start, target, found))
    assert not wrong, f"{len(wrong)} of {len(cases)} walls not named, first: {wrong[:5]}"


GUARDS = {  # where a map's load script stands a person while flags say so, found in the ROM on 2026-10-25
    ("3-3-CeruleanCity", (30, 12)), ("3-3-CeruleanCity", (26, 31)), ("3-3-CeruleanCity", (27, 31)),
    ("3-10-SaffronCity", (33, 31)), ("3-15-FourIsland", (16, 14)), ("30-0-Route25_SeaCottage", (3, 3)),
    ("33-0-TwoIsland_JoyfulGameCorner", (6, 2)),
}
VAR_GUARDS = {  # the same while a saved var says so, found in the ROM on 2026-10-25
    ("3-1-ViridianCity", (21, 11)), ("3-1-ViridianCity", (21, 8)), ("3-8-CinnabarIsland", (21, 8)),
    ("3-8-CinnabarIsland", (15, 12)), ("14-9-SaffronCity_PokemonTrainerFanClub", (3, 4)),
    ("14-9-SaffronCity_PokemonTrainerFanClub", (4, 6)), ("14-9-SaffronCity_PokemonTrainerFanClub", (10, 3)),
    ("14-9-SaffronCity_PokemonTrainerFanClub", (7, 5)), ("14-9-SaffronCity_PokemonTrainerFanClub", (9, 6)),
    ("31-0-SevenIsland_House_Room1", (3, 2)),
}


def test_everyGuardIsAWallWhileHisFlagsSaySo(planner, maps):
    """Each guard's tile is a wall with his flags as placements() read them, and ground once any one flips."""
    assert {(name, tile) for _, name, tile, _ in maps.guards} == GUARDS | VAR_GUARDS
    try:
        for when, name, (x, y), ground in maps.guards:
            if any(len(c) == 3 for c in when):
                continue
            stands = {flag for flag, isSet in when if isSet}
            maps.show(planner, stands)
            assert planner.tileData[name]["tiles"][y][x] == BLOCKED, (name, (x, y), when)
            for flag, _ in when:
                maps.show(planner, stands ^ {flag})
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), flag)
    finally:
        maps.show(planner, set())


def test_ceruleanPolicemanShutsTheBurgledHouse(planner, maps):
    """Cerulean's load script stands the policeman in the burgled house's door until FLAG_GOT_SS_TICKET. Planned as
    open ground, goto Route 5 stopped on him again and again, told to wait for him to move. blockers may name the
    Slowbro and lass in the south gap instead: they stand on the same flag, on the shorter way."""
    cer, route5, ssTicket = "3-3-CeruleanCity", ("3-23-Route5", (15, 0)), 0x234
    try:
        maps.show(planner, set())
        plan = planner.planToTile(cer, (23, 12), *route5)
        assert (cer, 30, 12) not in (plan["path"] or []), plan["path"]
        named = {tile for m, tile, _ in maps.blockers(planner, cer, (23, 12), *route5) if m == cer}
        assert named & {(30, 12), (26, 31), (27, 31)}, named
        maps.show(planner, {ssTicket})
        plan = planner.planToTile(cer, (23, 12), *route5)
        assert plan["found"] and (cer, 30, 12) in plan["path"], plan
        assert any(m == "7-1-CeruleanCity_House2" for m, *_ in plan["path"]), plan["path"]
    finally:
        maps.show(planner, set())


def test_everyStillPersonIsAWallUntilHidden(planner, maps):
    """An unnamed person who never moves is a wall, and ground once his hide flag is set. Planned through, goto
    stopped on him with "wait for them to move" and the model retried that about 8 times in Cerulean. Celadon's
    boy at (25, 10) alone shuts the nook north of him, so blockers names him."""
    assert len(maps.still) > 400, len(maps.still)
    flags = {flag for flag, *_ in maps.still if flag}
    try:
        maps.show(planner, set())
        wrong = [(n, (x, y)) for _, n, (x, y), _ in maps.still if planner.tileData[n]["tiles"][y][x] != BLOCKED]
        assert not wrong, wrong[:5]
        maps.show(planner, flags)
        wrong = [(n, (x, y)) for f, n, (x, y), g in maps.still if f and planner.tileData[n]["tiles"][y][x] != g]
        assert not wrong, wrong[:5]
        maps.show(planner, set())
        cel = "3-6-CeladonCity"
        assert not planner.planToTile(cel, (25, 9), cel, (0, 22))["found"]
        assert maps.blockers(planner, cel, (25, 9), cel, (0, 22)) == [(cel, (25, 10), "a boy")]
    finally:
        maps.show(planner, set())


def test_everyCutTreeIsCrossedOnlyWithCut(planner, maps):
    """Each of the ROM's 49 cut trees is crossed only with 'cut', and is ground once its hide flag is set (the
    game's removeobject after a cut). The flag is a temp one, cleared on the next map load, when the tree grows
    back. Vermilion's gym is behind one."""
    trees = [(name, obj["tile"], obj["flag"]) for (bank, number), name in maps.names.items()
             for obj in tiles.mapEvents(maps.rom, bank, number)["objects"] if obj["graphics"] == 95]
    assert len(trees) == 49, len(trees)
    assert all(0x11 <= flag < 0x20 for *_, flag in trees), [t for t in trees if not 0x11 <= t[2] < 0x20]
    stand, wrong = WALKABLE_TYPES - {0}, []
    for name, (x, y), flag in trees:
        grid = planner.tileData[name]["tiles"]
        assert grid[y][x] == CUTTABLE, (name, (x, y))
        sides = [(x + dx, y + dy) for dx, dy in tiles.STEP.values()
                 if 0 <= y + dy < len(grid) and 0 <= x + dx < len(grid[0]) and grid[y + dy][x + dx] in stand]
        for a, b in pairwise(sides):
            if not planner.findPath(name, a, name, b, capabilities={"cut"}):
                wrong.append((name, (x, y), a, b, "not crossed with cut"))
            if (name, x, y) in [p for p in planner.findPath(name, a, name, b) or []]:
                wrong.append((name, (x, y), a, b, "crossed without cut"))
    assert not wrong, wrong[:5]
    town, gym = "3-5-VermilionCity", "9-6-VermilionCity_Gym"
    assert not planner.findPath(town, (20, 24), gym, (5, 19))
    assert planner.findPath(town, (20, 24), gym, (5, 19), capabilities={"cut"})
    try:
        maps.show(planner, {0x12})  # Vermilion's tree, cut
        assert planner.findPath(town, (20, 24), gym, (5, 19))
    finally:
        maps.show(planner, set())


def test_everySmashableRockIsCrossedOnlyWithRockSmash(planner, maps):
    """Each of the ROM's 97 smashable rocks is enterable with 'rocksmash' from a floor tile nearby, and no plan
    without it enters one. Rocks in a row hide on a temp flag until the map loads again. The Ruby Path and Mt.
    Ember's coast are behind them."""
    rocks = [(name, obj["tile"], obj["flag"]) for (bank, number), name in maps.names.items()
             for obj in tiles.mapEvents(maps.rom, bank, number)["objects"] if obj["graphics"] == 96]
    assert len(rocks) == 97, len(rocks)
    assert all(0x11 <= flag < 0x20 for *_, flag in rocks), [r for r in rocks if not 0x11 <= r[2] < 0x20]
    stand, wrong = WALKABLE_TYPES - {0}, []
    for name, (x, y), flag in rocks:
        grid = planner.tileData[name]["tiles"]
        assert grid[y][x] == SMASHABLE_ROCK, (name, (x, y))
        near = []
        for radius in (1, 2):  # Kindle Road's middle rock stands between two others
            near = [(x + dx, y + dy) for dx in range(-radius, radius + 1) for dy in range(-radius, radius + 1)
                    if abs(dx) + abs(dy) == radius and 0 <= y + dy < len(grid) and 0 <= x + dx < len(grid[0])
                    and grid[y + dy][x + dx] in stand]
            if near:
                break
        assert near, (name, (x, y))
        if not any(planner.findPath(name, a, name, (x, y), capabilities={"rocksmash"}) for a in near):
            wrong.append((name, (x, y), "not crossed with rock smash"))
        if any((name, x, y) in set(planner.findPath(name, a, name, (x, y)) or ()) for a in near):
            wrong.append((name, (x, y), "crossed without rock smash"))
    assert not wrong, wrong[:5]
    tunnel, start, goal = "1-82-RockTunnel_B1F", (38, 26), (40, 26)
    assert (tunnel, 39, 26) not in (planner.findPath(tunnel, start, tunnel, goal) or ())
    assert (tunnel, 39, 26) in planner.findPath(tunnel, start, tunnel, goal, capabilities={"rocksmash"})
    try:
        maps.show(planner, {0x16})  # the rock at (39, 26), smashed
        assert (tunnel, 39, 26) in (planner.findPath(tunnel, start, tunnel, goal) or ())
    finally:
        maps.show(planner, set())


def test_waterIsCrossedOnlyWithSurf(planner, maps):
    """No step of any plan enters water without 'surf', on any map: every plan's steps come from
    _walkableNeighbors. With it, Pallet Town reaches Cinnabar Island, which only water leads to (Route 21). Water
    the game marks solid, a sea's border, is a wall even surfing: over 11000 such tiles were planned as open."""
    solid = [(name, (x, y)) for (bank, number), name in maps.names.items()
             for (x, y), (collision, _) in tiles.layoutNow(maps.rom, bank, number).items()
             if collision and planner.tileData[name]["tiles"][y][x] == WATER]
    assert not solid, f"{len(solid)} solid tiles planned as water, first: {solid[:5]}"
    wrong = []
    for name, info in planner.tileData.items():
        grid, rows = planner._mapGrid(name), info["tiles"]
        for y, row in enumerate(rows):
            for x, kind in enumerate(row):
                if kind != WATER and any(t == WATER for _, t in planner._walkableNeighbors(grid, (x, y), set())):
                    wrong.append((name, (x, y)))
    assert not wrong, f"{len(wrong)} tiles step onto water without surf, first: {wrong[:5]}"
    pallet, cinnabar = ("3-0-PalletTown", (12, 10)), ("3-8-CinnabarIsland", (14, 12))
    assert not planner.findPath(*pallet, *cinnabar)
    path = planner.findPath(*pallet, *cinnabar, capabilities={"surf"})
    assert path and path[-1] == (*cinnabar[:1], *cinnabar[1])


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


def test_everyMartListInTheRomIsAClerksStock(maps):
    """Every pokemart list in the ROM (opcode 0x86, then a pointer to a 0-terminated item list) is the stock of some
    clerk the map walk reaches, every Mart map has one, POTION costs 300, and no mart sells a PP item (ETHER to MAX
    ELIXIR, ids 34-37). The scan finds 23 pointers and 22 lists: Trainer Tower's and Seven Island's are the same."""
    rom, flat = maps.rom, set()
    for found in re.finditer(rb"\x86...\x08", rom, re.DOTALL):
        at = int.from_bytes(rom[found.start() + 1:found.end()], "little") - tiles.ROM_BASE
        ids = []
        while at < len(rom) - 1 and len(ids) < 40 and (item := int.from_bytes(rom[at:at + 2], "little")):
            ids.append(item)
            at += 2
        if 1 <= len(ids) < 40 and all(0 < i < 375 for i in ids) and len(set(ids)) == len(ids):
            flat.add(tuple(ids))
    reached = {ids for clerks in maps.clerks.values() for *_, lists in clerks for _, ids in lists}
    assert len(flat) == 22 and reached == flat, (len(flat), flat - reached, reached - flat)
    assert {n for n in maps.names.values() if n.endswith("_Mart")} <= set(maps.clerks)
    assert {i for ids in reached for i in ids} & {34, 35, 36, 37} == set()
    assert {w.price for ids in reached for w in map(maps.ware, ids) if w.name == "POTION"} == {300}


@pytest.mark.parametrize("name, var, value, first, count", [
    ("5-3-ViridianCity_Mart", "VAR_MAP_SCENE_VIRIDIAN_CITY_MART", 1, None, 0),  # the parcel first: no shop
    ("5-3-ViridianCity_Mart", "VAR_MAP_SCENE_VIRIDIAN_CITY_MART", 2, "POKE BALL", 4),
    ("3-13-TwoIsland", "VAR_MAP_SCENE_TWO_ISLAND", 0, "GREAT BALL", 2),
    ("3-13-TwoIsland", "VAR_MAP_SCENE_TWO_ISLAND", 4, "ULTRA BALL", 8),
    ("3-13-TwoIsland", None, 0, None, 0),  # vars unread: nothing is guessed
])
def test_aClerksStockFollowsTheSave(maps, name, var, value, first, count):
    """marts() picks the list the save's flags and vars open: Viridian's clerk sells once the parcel is handed
    over, Two Island's sells more as its scene var counts up."""
    ids = json.loads((REPO / "harness/flag_ids.json").read_text())["vars"]
    found = maps.marts(name, set(), {ids[var]: value} if var else {})
    assert [m.stock[0].name for m in found] == ([first] if first else [])
    assert sum(len(m.stock) for m in found) == count


def test_everyVarGuardIsAWallWhileTheSaveVarsSaySo(planner, maps):
    """Each guard a saved var places is a wall with the vars (and flags) as placements() read them, and ground
    with any one var the other way or the vars unread. Viridian's old man lies across the road north on var 0."""
    pick = lambda cond, value: value + {0: -1, 2: 1, 5: 1}.get(cond, 0)  # a value for which the condition holds
    guards = [g for g in maps.guards if any(len(c) == 3 for c in g[0])]
    assert {(name, tile) for _, name, tile, _ in guards} == VAR_GUARDS
    try:
        for when, name, (x, y), ground in guards:
            flags = {c[0] for c in when if len(c) == 2 and c[1]}
            conds = [c for c in when if len(c) == 3]
            vars = {var: pick(cond, value) for var, cond, value in conds}
            maps.show(planner, flags, vars)
            assert planner.tileData[name]["tiles"][y][x] == BLOCKED, (name, (x, y), when)
            maps.show(planner, flags)
            assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), "vars unread")
            for var, cond, value in conds:
                maps.show(planner, flags, {**vars, var: pick(rommaps.NEGATION[cond], value)})
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), hex(var))
    finally:
        maps.show(planner, set())


def test_everyMovedPersonIsAWallAtHomeWhileNoPlacementHolds(planner, maps):
    """A standing person a load script moves stands at his ROM tile while none of his placements holds. Left
    unpainted, Viridian's old man was open ground there once his scene var reached 2."""
    viridian, oldMan, sceneVar = "3-1-ViridianCity", (21, 6), 0x4051
    grid = planner.tileData[viridian]["tiles"]
    try:
        maps.show(planner, set(), {sceneVar: 2})
        assert grid[oldMan[1]][oldMan[0]] == BLOCKED
        maps.show(planner, set(), {sceneVar: 0})
        assert grid[oldMan[1]][oldMan[0]] != BLOCKED
        assert len(maps.homes) >= 8, maps.homes
        for whens, flag, name, (x, y), ground in maps.homes:
            for when in whens:  # this placement holds: he stands there, not at home
                vars = {c[0]: c[2] + {0: -1, 2: 1, 5: 1}.get(c[1], 0) for c in when if len(c) == 3}
                maps.show(planner, {c[0] for c in when if len(c) == 2 and c[1]}, vars)
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), when)
            flags = {c[0] for w in whens for c in w if len(c) == 2 and not c[1]}
            vars = {c[0]: 0xFFFF for w in whens for c in w if len(c) == 3}
            assert not any(rommaps.holds(w, flags, vars) for w in whens), (name, whens)
            maps.show(planner, flags, vars)
            assert planner.tileData[name]["tiles"][y][x] == BLOCKED, (name, (x, y), whens)
            if flag:
                maps.show(planner, flags | {flag}, vars)
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), "hidden")
    finally:
        maps.show(planner, set())


def test_tanobyKeyBouldersMoveWithTheirFlag(planner, maps):
    """Sevault Canyon's Tanoby Key load script puts its 7 boulders on new tiles once the puzzle is solved (flag
    0x849): each is a wall where it stands now and its other tile is ground, whichever way the flag is."""
    key, solved = "2-35-SevenIsland_SevaultCanyon_TanobyKey", 0x849
    bank, number = next(k for k, name in maps.names.items() if name == key)
    objs = {o["id"]: o["tile"] for o in tiles.mapEvents(maps.rom, bank, number)["objects"]}
    moves = [(objs[i], tile) for i, tile, when in rommaps.placements(maps.rom, bank, number) if when == ((solved, True),)]
    assert len(moves) == 7, moves
    grid = planner.tileData[key]["tiles"]
    try:
        for flags, (now, other) in ((set(), (0, 1)), ({solved}, (1, 0))):
            maps.show(planner, flags)
            for move in moves:
                (x, y), (ox, oy) = move[now], move[other]
                assert grid[y][x] == STRENGTH_BOULDER, (flags, move)
                assert grid[oy][ox] in WALKABLE_TYPES, (flags, move)
    finally:
        maps.show(planner, set())


# Step-on triggers that walk the player back while their when holds, per map (2026-10-26). Viridian's gym door
# and Oak's lab are not here: their load scripts write the trigger's var, so the save does not hold it on entry.
# Cinnabar and the Route 16 and 18 gates are, on a temp var one flag decides (turnBacks).
TURN_BACKS = {"1-87-SeafoamIslands_B4F": 3, "3-1-ViridianCity": 1, "3-2-PewterCity": 3, "3-5-VermilionCity": 2,
              "3-8-CinnabarIsland": 1, "3-42-Route23": 16, "17-1-Route5_SouthEntrance": 3,
              "18-0-Route6_NorthEntrance": 3, "19-0-Route7_EastEntrance": 3, "20-0-Route8_WestEntrance": 3,
              "25-1-Route16_NorthEntrance_1F": 5, "26-0-Route18_EastEntrance_1F": 5, "28-0-Route22_NorthEntrance": 1}


def test_everyTurnBackTriggerIsAWallWhileItsWhenHolds(planner, maps):
    """Each trigger that walks the player back is a wall while one of its whens holds, and ground with the vars
    unread or its own var moved on, or on a temp var with its flag turned. Planned across, the walk was undone and the
    same goto could be tried again. Without the Bicycle the Route 18 gate's guard shuts the way to Route 17."""
    pick = lambda cond, value: value + {0: -1, 2: 1, 5: 1}.get(cond, 0)  # a value for which the condition holds
    found = {}
    for _, name, _, _ in maps.triggers:
        found[name] = found.get(name, 0) + 1
    assert found == TURN_BACKS
    try:
        for whens, name, (x, y), ground in maps.triggers:
            for when in whens:
                flags = {c[0] for c in when if len(c) == 2 and c[1]}
                vars = {var: pick(cond, value) for var, cond, value in (c for c in when if len(c) == 3)}
                maps.show(planner, flags, vars)
                assert planner.tileData[name]["tiles"][y][x] == BLOCKED, (name, (x, y), when)
                if len(when[0]) == 2:  # a temp var's: its one flag holds with vars unread
                    maps.show(planner, flags ^ {when[0][0]})
                    assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), "flag turned")
                    continue
                maps.show(planner, flags)
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), "vars unread")
                var, _, value = when[0]  # the trigger's own var comes first
                maps.show(planner, flags, {**vars, var: value + 1})
                assert planner.tileData[name]["tiles"][y][x] == ground, (name, (x, y), "var moved on")
        toRoute17, gotBicycle = ("26-0-Route18_EastEntrance_1F", (7, 4), "3-35-Route17", (8, 159)), 0x271
        maps.show(planner, set())
        assert not planner.planToTile(*toRoute17, capabilities={"surf"})["found"]
        maps.show(planner, {gotBicycle})
        assert planner.planToTile(*toRoute17, capabilities={"surf"})["found"]
    finally:
        maps.show(planner, set())


def test_route23BadgeChecksTurnBackWithoutTheBadge(planner, maps):
    """Route 23's guards walk the player back from each check while its badge is missing. With the badge var at
    its start value no plan gets past the gate's check, and blockers names its guard; at each later check's value
    no plan crosses that check; with every badge the way to the Indigo Plateau is open."""
    gate, route23, badgeVar, badges = "28-0-Route22_NorthEntrance", "3-42-Route23", 0x405F, set(range(0x820, 0x828))
    goal = (gate, (7, 8), route23, (10, 0))
    try:
        maps.show(planner, set(), {badgeVar: 0})
        assert not planner.planToTile(*goal, capabilities={"surf"})["found"]
        assert (gate, (7, 2), "a policeman who turns you back") in maps.blockers(planner, *goal, capabilities={"surf"})
        for value in range(1, 8):
            maps.show(planner, set(), {badgeVar: value})
            shut = {(name, *tile) for whens, name, tile, _ in maps.triggers
                    if any(rommaps.holds(w, set(), {badgeVar: value}) for w in whens)}
            assert shut, value
            path = planner.planToTile(*goal, capabilities={"surf"})["path"] or []
            assert not shut & set(path), (value, shut & set(path))
        maps.show(planner, badges, {badgeVar: 0})
        assert planner.planToTile(*goal, capabilities={"surf"})["found"]
    finally:
        maps.show(planner, set())


def test_everyNeighbourExitIsOfferedByAReachableLanding(planner):
    """A neighbour map joined by a long edge has one landing per border tile. The places list aimed at the first
    one only, and where that one had no route the exit was dropped: Cerulean City never offered Route 24. From
    each map's first arrival spots, an exit _exits marks unreachable must have no reachable landing at all."""
    import contextlib
    import io
    from collections import defaultdict
    from types import SimpleNamespace
    from typing import cast

    import player_ai

    agent = SimpleNamespace(nav=SimpleNamespace(pf=planner, warpStack=[], inferCapabilities=lambda state: set()))
    arrivals = defaultdict(set)
    for conns in planner.connections.values():
        for c in conns:
            if c.get("toTile") and c.get("toMap") in planner.connections:
                arrivals[c["toMap"]].add(tuple(c["toTile"]))
    wrong = []
    with contextlib.redirect_stdout(io.StringIO()):
        for name in planner.connections:
            for start in sorted(arrivals[name])[:3]:
                fix = {"mapName": name, "tile": start}
                for e in player_ai.PlayerAI._exits(cast(player_ai.PlayerAI, agent), fix, {}, []):
                    if e["found"]:
                        continue
                    owners = {name} | {c.get("toMap") for c in planner.connections[name]}
                    lands = {tuple(c["toTile"]) for owner in owners for c in planner.connections.get(owner, [])
                             if c.get("toMap") == e["map"] and c.get("toTile")}
                    if any(planner.findPath(name, start, e["map"], t) for t in lands):
                        wrong.append((name, start, e["map"]))
    assert not wrong, f"{len(wrong)} exits dropped with a reachable landing, first: {wrong[:5]}"


def test_snorlaxIsAThingAndCrossedOnceGone(planner, maps):
    """Every obstacle the planner walls is a thing, so examine walks to it and presses A: listed as a person,
    Snorlax was only talk's. Each Snorlax is a wall until its hide flag is set after its battle."""
    assert set(rommaps.OBSTACLES) <= set(rommaps.THINGS)
    snorlax = [(flag, name, tile) for flag, name, tile, *_ in maps.flagged
               if (name, tile) in {(n, t) for n, t, _, label in maps.walls if label == "a Snorlax"}]
    assert sorted(name for _, name, _ in snorlax) == ["3-30-Route12", "3-34-Route16"]
    try:
        for flag, name, (x, y) in snorlax:
            across = (name, (x, y - 1), name, (x, y + 1))
            maps.show(planner, set())
            assert not planner.planToTile(*across)["found"], name
            maps.show(planner, {flag})
            assert (name, x, y) in planner.planToTile(*across)["path"], name
    finally:
        maps.show(planner, set())


def test_aBallIsCrossedAsAPickupOnlyWhereItsGroundIsOpen(planner, maps):
    """From every warp landing on every map, with every field move, the exits reached with each finditem ball taken
    (its tile its ground) are those reached with the balls standing: a route may pick one up and walk on. Rocket
    Hideout B2F's moon stone is the only way from the stairs to the lift. A ball on a wall or table, or a gift (a
    starter, the Power Plant's Electrodes), is never stepped onto but as the goal: its A is no plain pickup."""
    from collections import defaultdict

    from pathfinder import ITEM

    caps = {"cut", "surf", "strength", "rocksmash"}
    landings, crossed, wrong = defaultdict(set), [], []
    for name, x, y in maps.landings:
        landings[name].add((x, y))
    for (bank, number), name in maps.names.items():
        grid = planner.tileData[name]["tiles"]
        attrs = {(x, y): (collision, attr) for x, y, collision, attr in tiles.romAttrs(maps.rom, bank, number)}
        balls, others = {}, []
        for obj in tiles.mapEvents(maps.rom, bank, number)["objects"]:
            (x, y), script = obj["tile"], obj["script"]
            if obj["graphics"] != rommaps.ITEM_BALL or grid[y][x] != ITEM:
                continue
            ground = rommaps._tileType(*attrs[x, y])
            finds = script and maps.rom[script - tiles.ROM_BASE:script - tiles.ROM_BASE + 3] == rommaps.FIND_ITEM
            if finds and ground in WALKABLE_TYPES:
                balls[x, y] = ground
            else:
                others.append((x, y))
        info = planner._mapGrid(name)
        for x, y in others:
            for dx, dy in tiles.STEP.values():
                if 0 <= x - dx < len(grid[0]) and 0 <= y - dy < len(grid):
                    crossed += [(name, (x, y)) for t, _ in planner._walkableNeighbors(info, (x - dx, y - dy), caps)
                                if t == (x, y)]
        if not balls:
            continue
        exits = {tuple(c["fromTile"]) for c in planner.connections[name] if c.get("fromTile")}
        standing = {s: exits & planner._reachableFrom(name, s, caps) for s in landings[name]}
        try:
            for (x, y), ground in balls.items():
                grid[y][x] = ground
            planner._reachCache.clear()
            taken = {s: exits & planner._reachableFrom(name, s, caps) for s in landings[name]}
        finally:
            for x, y in balls:
                grid[y][x] = ITEM
            planner._reachCache.clear()
        wrong += [(name, s, sorted(taken[s] - standing[s])) for s in sorted(taken) if taken[s] != standing[s]]
    assert not wrong, f"{len(wrong)} landings reach more exits once balls are taken, first: {wrong[:5]}"
    assert not crossed, f"{len(crossed)} steps onto a ball no pickup opens, first: {crossed[:5]}"


def test_aCaveDoorLandingIsWhereTheGameWalksThePlayerOff(maps):
    """MB_CAVE_DOOR (gates, cave mouths) walks the player one tile south, whatever way the warp was pressed
    (pokefirered GetAdjustedInitialDirection). Aimed at the warp tile, `goto Route 12` stepped back into its gate (2026-10-28)."""
    ids = {name: key for key, name in maps.names.items()}
    left = []
    for name in maps.connections:
        for conn in maps.connections[name]:
            if conn["type"] == "edge":
                continue
            layout = tiles._layout(maps.rom, *ids[conn["toMap"]])
            x, y = conn["toTile"]
            if layout[x, y][1] == rommaps.CAVE_DOOR and layout.get((x, y + 1), (1, 0))[0] == 0:
                left.append((name, conn["toMap"], (x, y)))
    gate = [c["toTile"] for c in maps.connections["23-0-Route12_NorthEntrance_1F"] if c["fromTile"] == [5, 11]]
    assert gate == [[14, 22]]
    assert not left, f"{len(left)} landings on a cave door, e.g. {left[:5]}"


def test_everyTrainerFightHasTheWordsThatLeadIntoIt(maps):
    """The A-skip through a challenge needs its words. Gym leaders run famechecker before trainerbattle, and the
    Elite Four, rivals and Miguel show a box and then fight with no intro: a first-byte read missed them all."""
    for (bank, number), name in maps.names.items():
        events = tiles.mapEvents(maps.rom, bank, number)
        said = rommaps.challenges(maps.rom, bank, number)
        for script in [o["script"] for o in events["objects"] if o["script"]] + [t["script"] for t in events["triggers"]]:
            for trainer, _ in maps.trainers.battlesInScript(script):
                assert said.get(trainer), (name, trainer)
    lorelei, = (key for key, name in maps.names.items() if name.endswith("-PokemonLeague_LoreleisRoom"))
    brock, = (key for key, name in maps.names.items() if name.endswith("-PewterCity_Gym"))
    assert any(w.startswith("Welcome to the POKéMON LEAGUE. I am LORELEI") for w in
               rommaps.challenges(maps.rom, *lorelei)[410])
    assert any(w.startswith("So, you're here. I'm BROCK.") for w in rommaps.challenges(maps.rom, *brock)[414])
