"""PLACES YOU CAN WALK TO: a map keeps every one of its own exits on the list, however far and however many.
And talk, examine and goto to someone on screen pick the one named by its offset when several share a name.

Reads only the ROM: deploy/test-box.sh run tests/test_places.py
"""

import contextlib
import io
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import player_ai
import rommaps
from pathfinder import RETURN_TARGET, Pathfinder


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    maps = rommaps.RomMaps(str(roms[0]))
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    return pf


def _exits(pf, curMap):
    return [c for c in pf.connections.get(curMap, [])
            if c.get("toTile") and c.get("toMap") not in (None, curMap, RETURN_TARGET)]


def _shown(pf, curMap):
    """The names _places lists when ten dead-end doors stand nearer than every exit of curMap."""
    limit = player_ai.Config().destinationLimit
    near = [{"kind": "npc", "category": "npc", "name": f"Shopkeeper {i}", "map": curMap, "tile": (0, 0),
             "found": True, "steps": i} for i in range(1, limit + 1)]
    far = [{"kind": "exit", "category": player_ai.EXIT_CATEGORY, "name": player_ai.friendlyMapName(m), "map": m,
            "tile": (0, 0), "found": True, "steps": 100 + i}
           for i, m in enumerate(sorted({c["toMap"] for c in _exits(pf, curMap)}))]
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(pf=pf), cfg=SimpleNamespace(destinationLimit=limit)))
    obs = player_ai.Observation(turn=1, state={}, fix=None)
    obs.destinations = player_ai.PlayerAI._keepOwnExits(ai, near + far, curMap)
    return obs._places(limit)


def test_everyMapListsAllItsExits(planner):
    missing = {}
    for curMap in planner.connections:
        shown = _shown(planner, curMap)
        lost = [m for m in {c["toMap"] for c in _exits(planner, curMap)}
                if f"  {player_ai.friendlyMapName(m)}  " not in shown]
        if lost:
            missing[curMap] = lost
    assert not missing


def test_shipCorridorListsTheCaptainsOffice(planner):
    assert "  SS Anne Captains Office  " in _shown(planner, "1-6-SSAnne_2F_Corridor")


def _offered(pf, curMap, tile):
    """The exits _exits offers from tile on curMap, with no field move, as {name: found}."""
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=pf, inferCapabilities=lambda _s: set(), warpStack=[])))
    return {e["name"]: e["found"] for e in player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": tile}, {}, [])}


def test_rockTunnelOffersTheWayOnNotOnlyTheWayBack(planner):
    """At the ladder down from 1F's north part, B1F offered one 1F ladder and one Route 10, both the way back,
    for 680 turns (run turn 11609)."""
    offered = _offered(planner, "1-82-RockTunnel_B1F", (41, 28))
    assert offered.get("Route 10, south part")
    assert sum(name.startswith("Rock Tunnel 1F, ") for name in offered) == 4


def test_aSplitExitListsEveryPartPastTheLimit(planner):
    """B1F listed Route 10's near north part and cut its south part, 211 steps off, at destinationLimit: the
    model took the one Route 10 it saw, out the way it came in (run turn 11662)."""
    curMap = "1-82-RockTunnel_B1F"
    ai = cast(player_ai.PlayerAI, SimpleNamespace(
        nav=SimpleNamespace(pf=planner, inferCapabilities=lambda _s: set(), warpStack=[]),
        cfg=SimpleNamespace(destinationLimit=player_ai.Config().destinationLimit)))
    near = [{"kind": "npc", "category": "npc", "name": f"Hiker {i}", "map": curMap, "tile": (0, 0),
             "found": True, "steps": i} for i in range(1, ai.cfg.destinationLimit + 1)]
    found = near + player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": (41, 28)}, {}, near)
    obs = player_ai.Observation(turn=1, state={}, fix=None)
    obs.destinations = player_ai.PlayerAI._keepOwnExits(ai, found, curMap)
    shown = obs._places(ai.cfg.destinationLimit)
    assert "  Route 10, north part  " in shown and "  Route 10, south part  " in shown


def test_theLadderYouCameDownIsMarkedAsTheWayYouCameIn(planner):
    """Down the ladder from 1F's north part, B1F listed that ladder first, 2 steps off, as just another way on:
    the model took it back up (run turn 11821)."""
    curMap = "1-82-RockTunnel_B1F"
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=planner, inferCapabilities=lambda _s: set(), warpStack=[],
        cameIn={"map": curMap, "tile": (38, 28), "from": "1-81-RockTunnel_1F", "left": (45, 3)})))
    found = player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": (38, 30)}, {}, [])
    player_ai.PlayerAI._markWayBack(ai, found, curMap, set())
    back = {e["name"] for e in found if e.get("back")}
    assert "Rock Tunnel 1F, northeast part" in back and "Route 10, south part" not in back
    obs = player_ai.Observation(turn=1, state={}, fix=None)
    obs.destinations = found
    assert "  Rock Tunnel 1F, northeast part  [exit, the way you came in]" in obs._places(len(found))


def test_everyWarpWithAWayBackBesideItsLandingMarksIt(planner):
    """On every map, two arrivals by warp whose landing has a warp back beside it (a door's mat, a ladder):
    an exit back is marked. From the landing, or a step off it where the landing is a wall
    in the grid (a ladder) or the warp back itself (a cave's edge), which the planner never steps off and onto."""
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=planner, inferCapabilities=lambda _s: set(), warpStack=[], cameIn=None)))
    arrivals = {}
    for fromMap, conns in planner.connections.items():
        for c in conns:
            curMap, land = c.get("toMap"), tuple(c.get("toTile") or ())
            if c.get("type") not in ("door", "stairs") or curMap not in planner.connections or not land or curMap == fromMap:
                continue
            # a way back that lands on a wall in the grid (Silph Co's pads) is never planned: _goalReachable takes a wall
            # goal as reached from beside it, so the route search keeps the first door it lists
            if any(b.get("toMap") == fromMap and abs(b["fromTile"][0] - land[0]) + abs(b["fromTile"][1] - land[1]) <= 1
                   and planner.tileData[fromMap]["tiles"][b["toTile"][1]][b["toTile"][0]] != player_ai.BLOCKED
                   for b in planner.connections[curMap]):
                arrivals.setdefault(curMap, {})[land] = (fromMap, tuple(c["fromTile"]))
    unmarked = []
    with contextlib.redirect_stdout(io.StringIO()):
        for curMap, lands in arrivals.items():
            for land, (fromMap, left) in sorted(lands.items())[:2]:
                grid = planner.tileData[curMap]["tiles"]
                warps = {tuple(c["fromTile"]) for c in planner.connections[curMap]}
                beside = [(land[0] + dx, land[1] + dy) for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0))]
                start = next(((x, y) for x, y in ([] if land in warps else [land]) + beside
                              if 0 <= y < len(grid) and 0 <= x < len(grid[0]) and grid[y][x] != player_ai.BLOCKED),
                             land)
                ai.nav.cameIn = {"map": curMap, "tile": land, "from": fromMap, "left": left}
                found = player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": start}, {}, [])
                player_ai.PlayerAI._markWayBack(ai, found, curMap, set())
                if not any(e.get("back") for e in found):
                    unmarked.append((curMap, land, fromMap))
    assert not unmarked, "\n".join(map(str, unmarked))


def test_noWarpLandingReadsAsLost(planner):
    """Down a ladder onto Rock Tunnel B1F, a tile the grid paints as wall so routes never cross it, the report
    said it had lost track and listed no places (124 of 1869 arrivals in a run). Every warp in the ROM, lifts too."""
    maps = rommaps.load(str(min((REPO / "rom").glob("*.gba"))))
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(pf=planner), maps=maps))
    landings = {(c["toMap"], tuple(c["toTile"])) for conns in planner.connections.values() for c in conns
                if c["type"] != "edge" and c.get("toTile") and c.get("toMap") in planner.tileData}
    landings |= {(name, maps._landing(*at, i)) for name, at in maps.maps.items()
                 for i in range(len(rommaps.tiles.mapEvents(maps.rom, *at)["warps"]))}
    lost = sorted((name, tile) for name, tile in landings
                  if player_ai.PlayerAI._lostOnMap(ai, {"mapName": name, "tile": tile}))
    assert not lost, f"{len(lost)} landings read as lost, e.g. {lost[:5]}"


def test_everyPartOfAMapAnExitLandsInHasANameGotoPicks(planner):
    """Each map's exits to one map, in the parts _parts splits them into, named as if every part were reachable:
    goto's _bestMatch gives each name back, so each part can be walked to."""
    wrong = {}
    for curMap in planner.connections:
        landings = {}
        for c in _exits(planner, curMap):
            landings.setdefault(c["toMap"], []).append(tuple(c["toTile"]))
        for toMap, tiles in landings.items():
            entries = [{"map": toMap, "tile": part[0], "name": player_ai.friendlyMapName(toMap)}
                       for part in player_ai._parts(planner, toMap, tiles, set())]
            if len(entries) > 1:
                player_ai._nameParts(planner, entries)
            pool = [(e["name"], e["name"]) for e in entries]
            lost = [n for n, _ in pool if player_ai._bestMatch(n, pool) != (n, n)]
            if lost:
                wrong[(curMap, toMap)] = lost
    assert not wrong


def test_mapNamesSplitGluedCapitals(planner):
    glued = [n for n in map(player_ai.friendlyMapName, planner.connections) if re.search(r"[A-Z]{2}[a-z]", n)]
    assert not glued


@pytest.mark.parametrize("asked", ["S.S. Anne", "ss anne", "SS Anne"])
def test_gotoNamesTheShip(planner, asked):
    names = sorted({player_ai.friendlyMapName(c["toMap"]) for c in _exits(planner, "3-5-VermilionCity")})
    assert player_ai._bestMatch(asked, [(n, n) for n in names]) == ("SS Anne Exterior", "SS Anne Exterior")


def test_aNumberStillHasToMatch():
    assert player_ai._bestMatch("Route 2", [("Route 22", "Route 22")]) is None


def _goto(pf, curMap, asked):
    """Actions.goto on curMap whose list holds only curMap's exits: the reply it refuses with, or "go to <place>"."""
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": curMap, "tile": (0, 0)})
    obs.destinations = [{"category": player_ai.EXIT_CATEGORY, "name": player_ai.friendlyMapName(m), "map": m,
                         "tile": (0, 0), "found": True, "steps": 1, "interact": False}
                        for m in sorted({c["toMap"] for c in _exits(pf, curMap)})]
    walked = SimpleNamespace(goToTile=lambda *a, **k: k["label"], goTo=lambda name, **k: f"go to {name}", pf=pf)
    ai = cast(player_ai.Actions, SimpleNamespace(
        observation=obs, nav=walked, cfg=SimpleNamespace(moveBudget=1), lastTarget=None,
        _requireNoDialog=lambda: None, _onScreen=lambda: (None, []), _describeRun=lambda r: r))
    try:
        return player_ai.Actions.goto(ai, asked.split())
    except player_ai.ActionError as e:
        return str(e)


def test_gotoAMapNameNeverWalksElsewhere(planner):
    planner.objectIndex = {}
    wrong = {}
    for curMap in planner.connections:
        here = player_ai.friendlyMapName(curMap)
        if not _goto(planner, curMap, here).startswith("you are already on"):
            wrong[curMap] = here
        listed = {c["toMap"] for c in _exits(planner, curMap)}
        far = {c["toMap"] for m in listed for c in _exits(planner, m)} - listed - {curMap}
        for m in far:
            name = player_ai.friendlyMapName(m)
            reply = _goto(planner, curMap, name)
            went = player_ai._tokens(reply.removeprefix("go to "))
            asked = player_ai._tokens(name)
            if reply.startswith("go to ") and not (player_ai._spans(went, asked) or player_ai._spans(asked, went)):
                wrong[curMap] = f"{name} -> {reply}"
    assert not wrong


@pytest.fixture(scope="module")
def indexed(planner) -> Pathfinder:
    """planner with its object index, on its own: test_gotoAMapNameNeverWalksElsewhere empties planner's."""
    pf = Pathfinder()
    pf.tileData, pf.connections = planner.tileData, planner.connections
    pf._buildSemanticIndexes()
    return pf


@pytest.mark.parametrize("asked", ["trash can", "gym entrance"])  # walked to RARE CANDY, GENTLEMAN TUCKER (2026-10-26)
def test_gotoNeverGuessesANameThatSharesNoWord(indexed, asked):
    assert _goto(indexed, "9-6-VermilionCity_Gym", asked).startswith("I don't know a place called")


def test_gotoStillFindsEveryHintedPlaceTheIndexHolds(indexed):
    """A hint's `goto <name>` names its place exactly, on this turn's list or in the index; the list is stood in
    for by every map name. A name neither holds (a starter ball) is listed only in the game."""
    names = {e[3] for entries in indexed.objectIndex.values() for e in entries}
    names |= {player_ai.friendlyMapName(m) for m in indexed.connections}
    hints = set(re.findall(r"`goto ([^`]+)`", (REPO / "harness/objectives.json").read_text()))
    held = {h for h in hints if any(player_ai._tokens(n) == player_ai._tokens(h) for n in names)}
    assert len(held) >= 7
    pool = [(n, n) for n in names]
    lost = {h for h in held if player_ai._tokens((player_ai._bestMatch(h, player_ai._sharingAWord(h, pool)) or ("",))[0])
            != player_ai._tokens(h)}
    assert not lost


# THINGS NEAR YOU in Vermilion Gym from tests/states/vermilion_city_gym.ss0, nearest first, as (label, (dc, dr)).
GYM = [("something to check", o) for o in ((0, 1), (0, -1), (-2, 1), (2, 1), (-2, -1), (2, -1), (0, -3))] + [
    ("a sign", (0, 4))] + [("something to check", o) for o in ((4, 1), (4, -1), (-2, -3), (2, -3))]


@pytest.mark.parametrize("asked, picked", [
    ("something check 1 down 2 right", (2, 1)),   # the model's own words, turn 9206
    ("something to check, 1 up, 2 left", (-2, -1)),
    ("something to check", (0, 1)),                 # no place: the nearest
    ("sign", (0, 4)),
    ("1 up 4 right", (4, -1)),
])
def test_anOffsetPicksAmongThingsThatShareAName(asked, picked):
    assert player_ai._pickNear(asked, [(label, o, o) for label, o in GYM])[1] == picked


def test_anOffsetPicksAmongPeopleThatShareAName():
    near = [("a youngster", (3, 0), "east"), ("a nurse", (0, -4), "nurse"), ("a youngster", (-1, 3), "south")]
    assert player_ai._pickNear("youngster 3 down 1 left", near) == ("a youngster (3 down, 1 left)", "south")
    assert player_ai._pickNear("nurse", near) == ("a nurse", "nurse")
