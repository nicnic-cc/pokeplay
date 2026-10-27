"""Tiles the game changes in play (RomMaps.show, tiles.setChanged): load scripts under flags and vars on every map,
and the live map on the map the player is on. Vermilion Gym's door, opened by its two switches, read as a wall.

The sweep reads only the ROM; the rest load Vermilion Gym states: deploy/test-box.sh run tests/test_changed_tiles.py
"""

import itertools
import shutil
import socket
import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import gametime
import player_ai
import rommaps
import tiles
from pathfinder import BLOCKED, STRENGTH_BOULDER, WALKABLE_TYPES, WARP, Pathfinder

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
GYM, BOTH_SWITCHES = (9, 6), 0x264  # FLAG_FOUND_BOTH_VERMILION_GYM_SWITCHES
DOOR = [(x, y) for x in (4, 5, 6) for y in (6, 7)]
GAME_CORNER, HIDEOUT, OPENED_HIDEOUT = (10, 14), (1, 42), 0x26D  # FLAG_OPENED_ROCKET_HIDEOUT
LORELEI, BRUNO, BEAT_LORELEI = (1, 75), (1, 76), 1208  # FLAG_DEFEATED_LORELEI
# Maps whose load scripts set tiles on something not read, each with its reason: the live map covers them there.
LEFT_TO_LIVE = {
    "RocketHideout_B4F": "counts the beaten door grunts in a temp var",
    "SeafoamIslands_B4F": "counts the boulders present in a temp var",
    "TrainerTower_Lobby": "VAR_TEMP_D",
}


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
    pf._reachCache = {}
    return pf


def _expected(maps, at, hidden, vars) -> dict:
    """tile -> block the map's load scripts leave, the last one that runs winning."""
    out = {}
    for when, where, tile, block in maps.scripted:
        if where == at and rommaps.holds(when, hidden, vars):
            out[tile] = block
    return out


def _check(maps, planner, at, hidden, vars, why):
    maps.show(planner, hidden, vars)
    name, rom, layout = maps.names[at], tiles.romBlocks(maps.rom, *at), tiles.layoutNow(maps.rom, *at)
    for tile, block in {**{t: rom[t] for _, w, t, _ in maps.scripted if w == at}, **_expected(maps, at, hidden, vars)}.items():
        x, y = tile
        assert layout[tile][0] == (block >> 10) & 3, (name, tile, why)
        if (name, x, y) in maps.warpTiles:
            assert (planner.tileData[name]["tiles"][y][x] == WARP) == (layout[tile][1] in rommaps.PRESS_ON), (name, tile, why)
        elif (name, x, y) not in maps.fixed:
            kind = maps._typeOf(*at, block)
            if kind == BLOCKED and (name, x, y) in maps.switchTiles:
                kind = STRENGTH_BOULDER  # a floor switch opens it: planned through, the walk pushes a boulder on it
            assert planner.tileData[name]["tiles"][y][x] == kind, (name, tile, why)


def _cases(when) -> dict:
    """(hidden, vars) with when held, and with it the other way."""
    pick = lambda cond, value: value + {0: -1, 2: 1, 5: 1}.get(cond, 0)  # a value for which the condition holds
    return {"held": ({c[0] for c in when if len(c) == 2 and c[1]},
                     {c[0]: pick(c[1], c[2]) for c in when if len(c) == 3}),
            "other way": ({c[0] for c in when if len(c) == 2 and not c[1]},
                          {c[0]: pick(rommaps.NEGATION[c[1]], c[2]) for c in when if len(c) == 3})}


@pytest.mark.noemu
def test_everyScriptedTileFollowsItsFlagsAndVars(maps, planner):
    """For every map with a setmetatile under a flag or var, the step check and the planner have the tiles as
    the script leaves them with its conditions held, and as they were with them the other way."""
    left = {name.split("-", 2)[2] for at, name in maps.names.items()
            if rommaps.scriptTiles(maps.rom, *at) and not any(where == at for _, where, _, _ in maps.scripted)}
    assert left == LEFT_TO_LIVE.keys(), left
    try:
        for at in dict.fromkeys(where for _, where, _, _ in maps.scripted):
            for when in dict.fromkeys(w for w, where, _, _ in maps.scripted if where == at):
                held, other = _cases(when).values()
                _check(maps, planner, at, *held, ("held", when))
                assert _expected(maps, at, *held), (maps.names[at], when)
                _check(maps, planner, at, *other, ("other way", when))
        gym = maps.names[GYM]
        maps.show(planner, {BOTH_SWITCHES})
        assert all(planner.tileData[gym]["tiles"][y][x] in WALKABLE_TYPES for x, y in DOOR)
        maps.show(planner, set())
        assert all(planner.tileData[gym]["tiles"][y][x] == BLOCKED for x, y in DOOR)
        # The Game Corner's stairs are floor until the poster's switch: a warp tile, so one _map paints itself.
        corner, hideout = maps.names[GAME_CORNER], maps.names[HIDEOUT]
        door = next(c for c in maps.connections[corner] if c["toMap"] != hideout)
        stairs = next(c for c in maps.connections[corner] if c["toMap"] == hideout)
        plan = lambda: planner.planToTile(corner, tuple(door["fromTile"]), hideout, tuple(stairs["toTile"]))["found"]
        maps.show(planner, set())
        assert not plan()
        maps.show(planner, {OPENED_HIDEOUT})
        assert plan()
    finally:
        maps.show(planner, set())
        tiles.setChanged({})


def _crossed(planner, name, tile, toMap, landing) -> bool:
    """A plan from the warp's tile or beside it steps through it onto its landing."""
    x, y = tile
    near = {(x, y), (x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}
    for start in near:
        plan = planner.planToTile(name, start, toMap, landing)
        steps = [tuple(p) for p in plan["path"]] if plan["found"] else []
        if any(a[0] == name and a[1:] in near and b == (toMap, *landing) for a, b in itertools.pairwise(steps)):
            return True
    return False


@pytest.mark.noemu
def test_aScriptedWarpIsCrossedExactlyWhileItsBlockIsAWarp(maps, planner):
    """Every warp event whose tile a load script changes, with each of its whens held and the other way, is crossed
    exactly while the tile's shown block has a warp behaviour: the Elite Four's doors after each member, the
    Game Corner's stairs after the poster. From Lorelei's room, Bruno's is reached only once she is beaten."""
    seen = 0
    try:
        for when, at, tile, _ in maps.scripted:
            warps = tiles.mapEvents(maps.rom, *at)["warps"]
            if not (warp := next((w for w in warps if w["tile"] == tile), None)):
                continue
            seen += 1
            name, toMap = maps.names[at], maps.names[warp["toMap"]]
            landing = maps._landing(*warp["toMap"], warp["warpId"])
            # the people a script removes with the warp's opening (Mt Ember's grunts) are gone in both cases
            gone = {flag for flag, where, *_ in maps.flagged if where == name} - {c[0] for c in when}
            for why, (hidden, vars) in _cases(when).items():
                maps.show(planner, hidden | gone, vars)
                block = _expected(maps, at, hidden, vars).get(tile, tiles.romBlocks(maps.rom, *at)[tile])
                behaviour = tiles.attrOf(maps.rom, *at, block & 0x3FF) & 0x1FF
                open_ = behaviour == rommaps.DOOR or behaviour in rommaps.PRESS_ON or behaviour in rommaps.STEP_ON
                assert _crossed(planner, name, tile, toMap, landing) == open_, (name, tile, why, when)
        assert seen, "no warp tile a load script changes"
        lorelei, bruno = maps.names[LORELEI], maps.names[BRUNO]
        door = next(w for w in tiles.mapEvents(maps.rom, *LORELEI)["warps"] if w["toMap"] == BRUNO)
        landing = maps._landing(*BRUNO, door["warpId"])
        maps.show(planner, set())
        assert not planner.planToTile(lorelei, (6, 8), bruno, landing)["found"]
        maps.show(planner, {BEAT_LORELEI})
        assert planner.planToTile(lorelei, (6, 8), bruno, landing)["found"]
    finally:
        maps.show(planner, set())
        tiles.setChanged({})


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


def load(ai, name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    gametime.sleep(ai.client, 0.5)


@pytest.fixture(scope="module")
def ai(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("harness")
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
    yield player_ai.PlayerAI(cfg)
    tiles.setChanged({})


def _surge(ai) -> dict:
    """Lt. Surge's line in PLACES YOU CAN WALK TO. Both states were saved under a text box, which hides the list."""
    obs = ai.observe()
    return next(e for e in ai.nav.nearby(fix=obs.fix) if "surge" in e["name"].lower())


def _fromCity(ai, surge) -> dict:
    """A plan to Lt. Surge from the city tile the gym's door leads to."""
    pf, gym = ai.nav.pf, ai.maps.names[GYM]
    out = next(c for c in pf.connections[gym] if "VermilionCity" in c["toMap"] and c["toMap"] != gym)
    pf._reachCache.clear()
    return pf.planToTile(out["toMap"], tuple(out["toTile"]), gym, tuple(surge["tile"]))


def test_theOpenedDoorIsOpen(ai):
    """After both switches (flag 0x264, set in this state), Lt. Surge is a place to walk to, goto plans to him
    from the gym and from the city, the screen is drawn on the door, and the beam beside the gap is still solid."""
    load(ai, "vermilion_gym_open")
    assert ai.client.flags(BOTH_SWITCHES, BOTH_SWITCHES)["set"] == [hex(BOTH_SWITCHES)]
    surge = _surge(ai)
    assert surge["found"], surge
    assert _fromCity(ai, surge)["found"]
    assert tiles.screenMap((*GYM, 5, 6)).startswith("THE SCREEN AS TEXT")
    assert tiles.blockedBy((*GYM, 5, 7), "Up") is None
    assert tiles.blockedBy((*GYM, 4, 7), "Left") == "hit something solid"


def test_theShutDoorIsShut(ai):
    """Before the switches (flag 0x264 clear in this state) the beam is a wall from the gym and from the city."""
    load(ai, "vermilion_city_gym")
    assert ai.client.flags(BOTH_SWITCHES, BOTH_SWITCHES)["set"] == []
    surge = _surge(ai)
    assert not surge["found"]
    assert not _fromCity(ai, surge)["found"]
    assert tiles.blockedBy((*GYM, 5, 8), "Up") == "hit something solid"
    assert tiles.screenMap((*GYM, 5, 6)) == ""


def test_theLiveMapWinsOnTheCurrentMap(ai):
    """A tile changed in RAM on the player's map, with no flag behind it, reaches the screen and the planner next turn."""
    load(ai, "vermilion_city_gym")
    ai.observe()
    pos = ai.client.position()
    ram = (*GYM, pos["x"], pos["y"])
    way = next(w for w in ("Up", "Down", "Left", "Right") if tiles.blockedBy(ram, w) is None)
    x, y = pos["x"] + tiles.STEP[way][0], pos["y"] + tiles.STEP[way][1]
    width, _, at = struct.unpack("<iiI", ai.client.peek(tiles.LIVE_MAP, 12))
    cell = at + 2 * ((y + 7) * width + x + 7)
    block = int.from_bytes(ai.client.peek(cell, 2), "little") | 0xC00
    ai.client.send(f"POKE|{cell:08X}|{block.to_bytes(2, 'little').hex()}")
    obs = ai.observe()
    assert tiles.blockedBy(ram, way) == "hit something solid"
    marks = [row.split(" ") for row in obs.screenMap.split("\n")[1:-1]]
    r, c = next((r, row.index("@")) for r, row in enumerate(marks) if "@" in row)
    assert marks[r + tiles.STEP[way][1]][c + tiles.STEP[way][0]] == "#"
    assert ai.nav.pf.tileData[ai.maps.names[GYM]]["tiles"][y][x] == BLOCKED
