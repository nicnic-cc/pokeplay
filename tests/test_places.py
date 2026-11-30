"""PLACES YOU CAN WALK TO: a map keeps every one of its own exits on the list, however far and however many.
And talk, examine and goto to someone on screen pick the one named by its offset when several share a name.
And collect with no item's name takes the nearest item on the list.

Reads only the ROM: deploy/test-box.sh run tests/test_places.py
"""

import contextlib
import io
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import player_ai
import rommaps
from pathfinder import RETURN_TARGET, WALK_THROUGH_OBJECT_CATEGORIES, Pathfinder

REFUSAL = [{**e, "refused": (e["refused"][0], tuple(e["refused"][1]), e["refused"][2])}
           if "refused" in e else e
           for e in json.loads((Path(__file__).parent / "refusal.json").read_text())]


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    maps = rommaps.RomMaps(str(roms[0]))
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    # Pathfinder() built its graph from rommaps.need(), whose lifts show() marks shut in an earlier test's process
    pf.mapGraph.clear()
    pf._buildMapGraph()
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
            if any(b.get("toMap") == fromMap and abs(b["fromTile"][0] - land[0]) + abs(b["fromTile"][1] - land[1]) <= 1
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
    assert maps is not None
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
    return _gotoOn(obs, walked, asked)


def _actionsOn(obs, nav):
    ai = player_ai.Actions.__new__(player_ai.Actions)
    vars(ai).update(observation=obs, nav=nav, lastTarget=None, lastStatus=None, cfg=player_ai.Config(moveBudget=1),
                    _requireNoDialog=lambda: None, _onScreen=lambda: (None, []), _describeRun=lambda r: r,
                    _blockedBy=lambda entry: "")
    return ai


@pytest.mark.parametrize("asked, picked", [
    ("item ball", "full restore"),  # walked to a POKE BALL 20 steps off, past this one (run turn 16022)
    ("an item ball", "full restore"),
    ("<item>", "full restore"),
    ("", "full restore"),
    ("poke ball", "poke ball"),
])
def test_collectWithoutAnItemsNameTakesTheNearestOnTheList(asked, picked):
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": "Here", "tile": (0, 0)})
    obs.destinations = [
        {"kind": "exit", "name": "Route 1", "found": True, "steps": 1},
        {"kind": "item", "name": "tm18", "found": False, "steps": None},
        {"kind": "item", "name": "full restore", "found": True, "steps": 4},
        {"kind": "item", "name": "leaf stone", "found": True, "steps": 6}]
    pf = SimpleNamespace(itemIndex={"full restore": [], "leaf stone": [], "tm18": [], "poke ball": []})
    assert _actionsOn(obs, SimpleNamespace(pf=pf, collect=lambda name, **k: name)).collect(asked.split()) == picked


def test_collectSaysSoWhenNoItemIsInReach():
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": "Here", "tile": (0, 0)})
    obs.destinations = [{"kind": "item", "name": "tm18", "found": False, "steps": None}]
    with pytest.raises(player_ai.ActionError, match="no item ball"):
        _actionsOn(obs, SimpleNamespace(pf=SimpleNamespace(itemIndex={"tm18": []}))).collect(["item", "ball"])


def _gotoOn(obs, nav, asked):
    """Actions.goto against this observation and nav: what nav's walk returned, or the refusal's words."""
    try:
        return _actionsOn(obs, nav).goto(asked.split())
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


def _farLines(pf):
    """(start map, its tile, the map 3 hops off, a line on it) for each start and each such map with an object on it:
    no exit line reaches these, as Rock Tunnel B1F's none reached Route 10's Center (run turn 16771)."""
    starts = {}
    for conns in pf.connections.values():
        for c in conns:
            if c.get("toMap") in pf.connections and c.get("toTile"):
                starts.setdefault(c["toMap"], tuple(c["toTile"]))
    onMap = {}
    for category, entries in pf.objectIndex.items():
        for m, col, row, name in entries:
            onMap.setdefault(m, (category, name, (col, row), category not in WALK_THROUGH_OBJECT_CATEGORIES))

    def hop(ms):
        return {c["toMap"] for m in ms for c in pf.connections.get(m, []) if c.get("toMap") in pf.connections}

    for start, tile in starts.items():
        one, two = hop({start}), hop(hop({start}))
        for m in sorted(hop(two) - two - one - {start}):
            if m in onMap:
                category, name, at, interact = onMap[m]
                if pf.planToTile(start, tile, m, at, interact=interact)["found"]:
                    yield start, tile, m, {"category": category, "name": name, "map": m, "tile": at, "found": True,
                                           "steps": 1, "interact": interact}


def test_aPrintedLineOpensItsMapAtItsFirstTile(indexed):
    """Every map with no exit line: a printed line lets goto name the map, and the walk stops on arriving, pressing A
    on nobody. Past the printed list, or with the position lost, the survey's line opens nothing."""
    nav = SimpleNamespace(pf=indexed, inferCapabilities=lambda state: None, warpStack=None,
                          goToTile=lambda m, tile, interact, **k: (m, tuple(tile), interact))
    filler = {"category": "item", "name": "x", "tile": (0, 0), "found": True, "steps": 1, "interact": True}
    wrong, checked = {}, 0
    for start, tile, m, line in _farLines(indexed):
        checked += 1
        name = player_ai.friendlyMapName(m)
        obs = player_ai.Observation(turn=1, state={}, fix={"mapName": start, "tile": tile})
        obs.destinations = [line]
        walked = _gotoOn(obs, nav, name)
        if not (isinstance(walked, tuple) and walked[0] == m and walked[2] is False
                and indexed.planToTile(start, tile, *walked[:2])["found"]):
            wrong[start, m] = walked
        obs.lostOnMap = True
        lost = _gotoOn(obs, nav, name)
        obs.lostOnMap, obs.destinations = False, [{**filler, "map": start}] * 10 + [line]
        cut = _gotoOn(obs, nav, name)
        if "out of goto's range" not in f"{lost} {cut}" or isinstance(lost, tuple) or isinstance(cut, tuple):
            wrong[start, m, "refused"] = (lost, cut)
    assert checked > 500 and not wrong, list(wrong.items())[:5]


def test_anObjectivesHideHoldsAgainstAPrintedLine(indexed):
    """The Rival's line on Oak's Lab stays on the list during find-oak, which hides the lab."""
    lab = next(m for m in indexed.connections if m.endswith("PalletTown_ProfessorOaksLab"))
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": "3-0-PalletTown", "tile": (0, 0)})
    obs.destinations = [{"category": "npc", "name": "Rival", "map": lab, "tile": (5, 5), "found": True, "steps": 1,
                         "interact": True}]
    obs.hiddenPlaces, obs.hiddenReason = ["Oaks Lab"], "the lab is shut for now"
    assert _gotoOn(obs, SimpleNamespace(pf=indexed), player_ai.friendlyMapName(lab)) == "the lab is shut for now"


def test_aHintMarksExactlyTheGotosGotoWouldRefuse(indexed):
    """Every hinted name, from a map with nothing on its list: it is marked if and only if goto refuses it as out of
    range. Marking a person's name would call a working hint unreachable. The line goes right under the Hint."""
    names = sorted(set(re.findall(r"`goto ([^`]+)`", (REPO / "harness/objectives.json").read_text())))
    hint = ", ".join(f"`goto {n}`" for n in names)
    here = "3-0-PalletTown"
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": here, "tile": (0, 0)})
    nav = SimpleNamespace(pf=indexed, goTo=lambda name, **k: f"go to {name}", beatenTrainers=lambda: set())
    ai = _actionsOn(obs, nav)
    marked = set(ai.hintedBeyond(obs, hint))
    refused = {player_ai.friendlyMapName(m) for m in indexed.connections for n in names
               if player_ai._tokens(player_ai.friendlyMapName(m)) == player_ai._tokens(n)
               and "out of goto's range" in str(_gotoOn(obs, nav, n))}
    assert marked == refused and len(marked) >= 30
    assert "Pallet Town" not in marked

    obs.objectiveText = f"  Hint: {hint}\n  This is done when: x"
    objective = SimpleNamespace(hint=hint)
    player_ai.PlayerAI._markHint(cast(player_ai.PlayerAI, SimpleNamespace(actions=ai)), obs, objective)
    assert obs.objectiveText.split("\n")[1].startswith("  Out of goto's range from here: ")

    line = {"category": player_ai.EXIT_CATEGORY, "name": "x", "tile": (0, 0), "found": True, "steps": 1, "interact": False}
    obs.destinations = [{**line, "map": m} for m in indexed.connections]
    assert ai.hintedBeyond(obs, hint) == []


def _walkHistory():
    """Six alternating walks, the alert's own window (Berry Forest, run turn 49074)."""
    return [{"action": f"move {'north' if i % 2 == 0 else 'down'} 4",
             "result": f"walked 4 tile(s) {'Up' if i % 2 == 0 else 'Down'}",
             "inBattle": False} for i in range(6)]


def _groundFound(planner, history):
    """PLACES from (43,41) with only the three north tiles left unwalked."""
    name, tile = "1-109-ThreeIsland_BerryForest", (43, 41)
    caps = set()
    reachable = set(planner._reachableFrom(name, tile, caps) or ())
    walked = defaultdict(set)
    walked[(1, 109)] = reachable - {(43, 37), (43, 38), (43, 39)} - {tile}
    ai = cast(player_ai.PlayerAI, SimpleNamespace(
        nav=SimpleNamespace(pf=planner, walked=walked, inferCapabilities=lambda _s: caps, warpStack=[]),
        maps=SimpleNamespace(maps={name: (1, 109)}, warpTiles=set()),
        cfg=player_ai.Config(), history=history))
    ai._oscillationAlert = lambda: player_ai.PlayerAI._oscillationAlert(ai)
    found = [{"kind": "exit", "category": player_ai.EXIT_CATEGORY, "name": "Three Island Bond Bridge",
              "map": "3-48-ThreeIsland_BondBridge", "tile": (0, 0), "found": True, "steps": 5, "interact": False}]
    player_ai.PlayerAI._addOpenGround(ai, found, {"mapName": name, "tile": tile}, {})
    return found


def test_openGroundLineIsWithheldWhileTwoWalksUndoEachOther(planner):
    """North 4 and down 4 swapped for 610 turns while PLACES kept offering the ground (2026-11-29)."""
    alerted = _groundFound(planner, _walkHistory())
    assert [e["name"] for e in alerted] == ["Three Island Bond Bridge"]
    varied = _groundFound(planner, [{**e, "action": "examine sign"} if i == 3 else e
                                    for i, e in enumerate(_walkHistory())])
    assert any(e["category"] == "ground" for e in varied)


def _refusedToward(direction: str) -> list:
    """The saved refusal history, retold as bumps in one direction."""
    return [{**e, "refused": (e["refused"][0], tuple(e["refused"][1]), direction)}
            if "refused" in e else e for e in REFUSAL]


def test_openGroundLineIsWithheldWhileOneStepIsRefused(planner):
    """Berry Forest turn 49320: the refused step led to the only fresh ground on the screen."""
    alerted = _groundFound(planner, _refusedToward("up"))
    assert [e["name"] for e in alerted] == ["Three Island Bond Bridge"]
    varied = _groundFound(planner, [{**e, "action": f"examine sign {i}"} for i, e in enumerate(_walkHistory())])
    assert any(e["category"] == "ground" for e in varied)


def test_openGroundLineReturnsWhenTheLoopPointsElsewhere(planner):
    """Berry Forest turn 49626: a right step was refused while fresh ground lay north."""
    restored = _groundFound(planner, REFUSAL)
    assert any(e["category"] == "ground" and e["name"] == "open ground north, not walked yet" for e in restored)


def test_farOpenGroundLineOffersGroundBeyondTheScreen(planner):
    """Berry Forest turns 50429-50445: no fresh patch on screen left only exits to choose from."""
    name, tile = "1-109-ThreeIsland_BerryForest", (43, 41)
    caps = set()
    reachable = set(planner._reachableFrom(name, tile, caps) or ())
    far = {(3, 5), (3, 6), (3, 7), (3, 8)}
    walked = defaultdict(set)
    walked[(1, 109)] = reachable - far - {tile}
    ai = cast(player_ai.PlayerAI, SimpleNamespace(
        nav=SimpleNamespace(pf=planner, walked=walked, inferCapabilities=lambda _s: caps, warpStack=[]),
        maps=SimpleNamespace(maps={name: (1, 109)}, warpTiles=set()),
        cfg=player_ai.Config(), history=_walkHistory()))
    ai._oscillationAlert = lambda: player_ai.PlayerAI._oscillationAlert(ai)
    found = [{"kind": "exit", "category": player_ai.EXIT_CATEGORY, "name": "Three Island Bond Bridge",
              "map": "3-48-ThreeIsland_BondBridge", "tile": (0, 0), "found": True, "steps": 5, "interact": False}]
    player_ai.PlayerAI._addOpenGround(ai, found, {"mapName": name, "tile": tile}, {})
    assert found[0]["category"] == "ground"
    assert found[0]["name"] == "open ground northwest, not walked yet"


@pytest.mark.parametrize("asked, walks", [
    ("southeast 11", True),  # the step count copied from the left column, run turns 21135-21136
    ("11 southeast", True),
    ("southeast", True),
    ("southeast 12", False),  # a number that is not that line's own count
    ("northwest 11", False),  # a heading no line has
])
def test_gotoNamesTheGroundLineByHeadingAndItsStepCount(asked, walks):
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": "Here", "tile": (0, 0)})
    line = {"tile": (0, 0), "found": True, "interact": False, "map": "Here"}
    obs.destinations = [{**line, "category": "ground", "name": "open ground southeast, not walked yet", "steps": 11},
                        {**line, "category": player_ai.EXIT_CATEGORY, "name": "Elevator", "steps": 4}]
    pf = SimpleNamespace(connections={}, objectIndex={}, getAvailableLandmarks=list)
    walked = SimpleNamespace(goToTile=lambda *a, **k: k["label"], goTo=lambda name, **k: f"go to {name}", pf=pf)
    reply = _gotoOn(obs, walked, asked)
    assert reply.startswith("go to") == walks, reply
    if walks:
        assert "open ground southeast" in reply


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
    choice = player_ai._pickNear(asked, [(label, o, o) for label, o in GYM])
    assert choice is not None
    assert choice[1] == picked


def test_anOffsetPicksAmongPeopleThatShareAName():
    near = [("a youngster", (3, 0), "east"), ("a nurse", (0, -4), "nurse"), ("a youngster", (-1, 3), "south")]
    assert player_ai._pickNear("youngster 3 down 1 left", near) == ("a youngster (3 down, 1 left)", "south")
    assert player_ai._pickNear("nurse", near) == ("a nurse", "nurse")


def _gotoAmong(pf, destinations, asked):
    """Actions.goto from Pallet Town, or from Route 1 when asked names Pallet Town, with destinations as the list."""
    curMap = "3-19-Route1" if player_ai._tokens(asked) == player_ai._tokens("Pallet Town") else "3-0-PalletTown"
    obs = player_ai.Observation(turn=1, state={}, fix={"mapName": curMap, "tile": (0, 0)})
    obs.destinations = destinations
    walked = SimpleNamespace(goToTile=lambda *a, **k: k["label"], goTo=lambda name, **k: f"go to {name}", pf=pf)
    return _gotoOn(obs, walked, asked)


def _exitEntry(m, tile, found, steps):
    return {"kind": "exit", "category": player_ai.EXIT_CATEGORY, "name": player_ai.friendlyMapName(m), "map": m,
            "tile": tile, "interact": False, "found": found, "steps": steps if found else None, "reason": "no path"}


def _splitAndContainers(pf, m, containersFound):
    """m in two parts named as _nameParts names them, 5 steps away, and every map whose name holds m's name
    as whole words (a gate, a house), 1 step away: the nearer and shorter name loses to the map's own."""
    _, width, height, *_ = pf._mapGrid(m)
    parts = [_exitEntry(m, (0, 0), True, 5), _exitEntry(m, (width - 1, height - 1), True, 5)]
    player_ai._nameParts(pf, parts)
    name = player_ai._tokens(player_ai.friendlyMapName(m))
    holders = [_exitEntry(c, (0, 0), containersFound, 1) for c in pf.connections
               if player_ai._tokens(player_ai.friendlyMapName(c)) != name
               and player_ai._spans(player_ai._tokens(player_ai.friendlyMapName(c)), name)]
    return parts, holders


@pytest.mark.parametrize("containersFound", [True, False])
def test_aMapsNameGoesToThatMapNotOneNamedAfterIt(planner, containersFound):
    """Route 12's gate refused `goto Route 12` 12 times as "Route 12 Fishing House is known but not reachable"
    (2026-10-28): the house's name has fewer extra words than "Route 12, second north part"."""
    wrong, checked = {}, set()
    for m in planner.connections:
        if planner._mapGrid(m) is None:
            continue
        parts, holders = _splitAndContainers(planner, m, containersFound)
        checked |= {(player_ai.friendlyMapName(m), h["name"]) for h in holders}
        asked = player_ai.friendlyMapName(m)
        reply = _gotoAmong(planner, holders + parts, asked)
        if reply not in {f"go to {p['name']}" for p in parts}:
            wrong[asked] = reply
    assert ("Route 12", "Route 12 Fishing House") in checked
    assert not wrong, f"{len(wrong)} maps, e.g. {list(wrong.items())[:5]}"


def test_aMapNotListedIsNeverWalkedToByAMapNamedAfterIt(planner):
    planner.objectIndex = {}
    wrong, checked = {}, 0
    for m in planner.connections:
        if planner._mapGrid(m) is None:
            continue
        _, holders = _splitAndContainers(planner, m, True)
        if not holders:
            continue
        checked += 1
        asked = player_ai.friendlyMapName(m)
        reply = _gotoAmong(planner, holders, asked)
        if reply.startswith("go to"):
            wrong[asked] = reply
    assert checked
    assert not wrong, f"{len(wrong)} maps, e.g. {list(wrong.items())[:5]}"


def test_onlyTheMapYouCameFromIsMarkedAsTheWayYouCameIn(planner):
    """After arriving by any warp in the ROM, only lines to the map the player came from carry the mark. On Rocket
    Hideout B1F, the lines to B3F and the Elevator got it too, as their walks pass back through the entry."""
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=planner, inferCapabilities=lambda _s: set(), warpStack=[], cameIn=None)))
    arrivals = {}
    for fromMap, conns in planner.connections.items():
        for c in conns:
            curMap, land = c.get("toMap"), tuple(c.get("toTile") or ())
            if c.get("type") == "edge" or curMap not in planner.connections or not land or curMap == fromMap:
                continue
            arrivals[(curMap, land, fromMap)] = tuple(c["fromTile"])
    wrong = []
    with contextlib.redirect_stdout(io.StringIO()):
        for (curMap, land, fromMap), left in sorted(arrivals.items()):
            grid = planner.tileData[curMap]["tiles"]
            beside = [(land[0] + dx, land[1] + dy) for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0))]
            start = next(((x, y) for x, y in [land, *beside]
                          if 0 <= y < len(grid) and 0 <= x < len(grid[0]) and grid[y][x] != player_ai.BLOCKED), land)
            ai.nav.cameIn = {"map": curMap, "tile": land, "from": fromMap, "left": left}
            found = player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": start}, {}, [])
            player_ai.PlayerAI._markWayBack(ai, found, curMap, set())
            far = sorted(e["name"] for e in found if e.get("back") and e["map"] != fromMap)
            if far:
                wrong.append((curMap, land, fromMap, far))
    print(f"{len(arrivals)} warps")
    assert not wrong, f"{len(wrong)} of {len(arrivals)} warps mark a far map, e.g.\n" + "\n".join(map(str, wrong[:5]))


def test_aPartOfTheMapYouCameFromThatTheEntryDoesNotLandInIsNotMarked(planner):
    """On Silph Co 5F, down from 6F's northeast part, the line to 6F's northwest part must not be marked: its walk
    leaves by the entry, then crosses 6F."""
    curMap, fromMap = "1-51-SilphCo_5F", "1-52-SilphCo_6F"
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=planner, inferCapabilities=lambda _s: set(), warpStack=[],
        cameIn={"map": curMap, "tile": (30, 2), "from": fromMap, "left": (26, 2)})))
    with contextlib.redirect_stdout(io.StringIO()):
        found = player_ai.PlayerAI._exits(ai, {"mapName": curMap, "tile": (30, 2)}, {}, [])
    player_ai.PlayerAI._markWayBack(ai, found, curMap, set())
    assert {e["name"] for e in found if e.get("back")} == {"Silph Co 6F, northeast part"}


@pytest.mark.parametrize("curMap, expect", [
    ("3-5-VermilionCity", "map 4 of 15 on it"),
    ("3-29-Route11", "map 5 of 15 on it"),
    ("1-38-DiglettsCave_SouthEntrance", "map 6 of 15 on it"),
    ("1-37-DiglettsCave_B1F", "map 7 of 15 on it"),
    ("3-8-CinnabarIsland", "the end of it"),
    ("3-7-FuchsiaCity", "which is not on it. The nearest map on it is"),
])
def test_theRouteBlockPlacesTheMapOnTheObjectivesRoute(planner, curMap, expect):
    """The model took Vermilion City and Route 11 over 370 times from the cave entrance, its way in the text only
    (run turns 24087-25551). The block is built from reach-cinnabar's route in objectives.json."""
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(pf=planner, warpStack=[])))
    objective = next(o for o in player_ai.ObjectiveBook.load().objectives if o.id == "reach-cinnabar")
    block = player_ai.PlayerAI._routeBlock(ai, curMap, objective)
    assert block.startswith("YOUR ROUTE") and expect in block and "goto" not in block
