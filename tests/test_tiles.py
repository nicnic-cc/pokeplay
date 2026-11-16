"""tiles.py: what a refused step ran into, the screen as text, known spots and map events, map edges and seams
from the ROM.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_tiles.py
"""

import inspect
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "harness/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
from tiles import (
    KINDS,
    _layout,
    _mark,
    allMaps,
    blockedBy,
    mapEvents,
    romTiles,
    screenMap,
    signWords,
)


@pytest.fixture(scope="module")
def rom() -> bytes:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return roms[0].read_bytes()


def test_ledgeNorthOfRoute1Start(rom):
    """Route 1 (14, 32), RAM position of a real run: the row above is a ledge jumped only southward."""
    assert "only be jumped going Down" in (blockedBy((3, 19, 14, 32), "Up", rom) or "")
    assert blockedBy((3, 19, 14, 32), "Left", rom) is None


@pytest.mark.parametrize("ram, direction, said", [
    ((3, 0, 8, 16), "Down", "hit water"),                    # Pallet Town's pond
    ((3, 19, 9, 32), "Up", "hit something to check with A (sign)"),  # Route 1's sign by the ledge
    ((3, 0, 5, 8), "Up", "hit something solid"),            # Pallet Town, a house wall
    ((5, 4, 1, 5), "Down", "hit a change in height"),       # Viridian Pokemon Center 1F, onto the escalator
])
def test_whatStoppedTheStep(rom, ram, direction, said):
    assert (blockedBy(ram, direction, rom) or "").startswith(said)


def test_untrustedPositionNamesNothing(rom):
    """Standing on the sign at (9, 31) can't happen, so the tile ahead isn't named; nor is one off the map."""
    assert blockedBy((3, 19, 9, 31), "Right", rom) is None
    assert blockedBy((3, 19, 14, 0), "Up", rom) is None


def test_screenMapShowsTheLedgeAbove(rom):
    """Route 1 (14, 32): the row above @ is the ledge, and walking it west reaches open ground."""
    _, *rows, legend = screenMap((3, 19, 14, 32), {(16, 33)}, rom).split("\n")
    marks = [row.split(" ") for row in rows]
    me = next((r, c) for r, row in enumerate(marks) for c, m in enumerate(row) if m == "@")
    above = marks[me[0] - 1]
    assert above[me[1]] == "v"
    west = "".join(above[:me[1]]).rstrip("v")
    assert west.endswith("?") and "." in west     # the sign ends the ledge, open ground past it
    assert marks[me[0] + 1][me[1] + 2] == "P" and "v ^ < > ledge" in legend
    assert screenMap((3, 19, 9, 31), (), rom) == ""  # standing on the sign: not trusted
    _, *rows, _ = screenMap((3, 19, 9, 32), (), rom).split("\n")
    _, *after, _ = screenMap((3, 19, 9, 32), (), rom, read={(9, 31)}).split("\n")
    assert rows[3].split(" ")[7] == "?" and after[3].split(" ")[7] == "#"  # a sign read on this visit is no longer one to check


def test_everyTypeTheGameUsesIsNamed(rom):
    maps = allMaps(rom)
    used = {behaviour for b, n in maps for *_, behaviour in romTiles(rom, b, n)}
    assert len(maps) == 425
    assert not used - KINDS.keys(), f"unnamed tile types: {sorted(map(hex, used - KINDS.keys()))}"


@pytest.mark.parametrize("bank, number, x, y, name", [
    (3, 0, 6, 7, "door"),               # Pallet Town, the player's house
    (3, 0, 8, 17, "water"),             # Pallet Town's pond
    (3, 0, 4, 7, "sign"),               # Pallet Town, a mailbox reads like a sign
    (3, 19, 9, 31, "sign"),             # Route 1's sign by the ledge
    (3, 19, 14, 31, "ledge"),
    (4, 3, 9, 1, "bookshelf"),          # Oak's lab
    (4, 3, 6, 12, "exit"),              # Oak's lab, the mat at the door
])
def test_knownSpots(rom, bank, number, x, y, name):
    behaviour = next(k for tx, ty, _, k in romTiles(rom, bank, number) if (tx, ty) == (x, y))
    assert KINDS[behaviour][0] == name


def test_route3PositionAfterThePewterSeam(rom):
    """A real run, turn 688: left Pewter at (47, 20), landed on Route 3 at RAM (0, 10); the planner tile is the RAM one."""
    sys.path[:0] = [str(TRACKING.parent), str(TRACKING)]
    import player_ai
    nav = player_ai.Navigator(connect=False)
    nav._lastMap, nav._lastTile = "3-2-PewterCity", (47, 20)
    nav._positionState = lambda: {"map_bank": 3, "map_number": 21, "x": 0, "y": 10}
    fix, _ = nav.observe()
    assert (fix["mapName"], tuple(fix["tile"])) == ("3-21-Route3", (0, 10))


def test_aBoulderIsAThingNotAPersonOnTheMapAndInAStuckWalk(rom):
    """Victory Road 3F: a boulder on the heal route was drawn P and reported "people are in the way", so the model
    tried to talk to it. Every sprite in npcs.THINGS gets O and the thing wording, people keep theirs."""
    sys.path[:0] = [str(TRACKING.parent), str(TRACKING)]
    import npcs
    import player_ai
    boulder = next(g for g, word in npcs.THINGS.items() if word == "a boulder")
    thing = npcs.Person(1, boulder, (7, 7), (7, 7), (7, 7), "Down", 0)
    guy = npcs.Person(2, 1, (8, 7), (8, 7), (8, 7), "Down", 0)
    assert npcs.isThing(thing) and not npcs.isThing(guy)
    ram = (1, 41, 5, 7)
    _, *rows, legend = screenMap(ram, {guy.tile}, rom, things={thing.tile}).split("\n")
    marks = [row.split(" ") for row in rows]
    me = next((r, c) for r, row in enumerate(marks) for c, m in enumerate(row) if m == "@")
    assert marks[me[0]][me[1] + 2] == "O" and marks[me[0]][me[1] + 3] == "P" and "O thing" in legend
    nav = player_ai.Navigator(connect=False)
    both = nav._crowdedText([thing, guy], {(7, 7), (8, 7)}, (0, 0))
    assert both.startswith("people are in the way at (8, 7)") and "A boulder in the way at (7, 7)" in both
    only = nav._crowdedText([thing], {(7, 7)}, (0, 0))
    assert only == "A boulder in the way at (7, 7): check with A or go around"


def test_seamsFollowTheRom(rom):
    """Pewter's east edge meets Route 3 ten rows up (ROM connection offset 10); the hand-made seam said nine."""
    sys.path[:0] = [str(TRACKING.parent), str(TRACKING)]
    import player_ai
    pf = inspect.getmodule(player_ai.Navigator).Pathfinder()
    edges = [c for c in pf.connections["3-2-PewterCity"] if c["toMap"] == "3-21-Route3"]
    back = [c for c in pf.connections["3-21-Route3"] if c["toMap"] == "3-2-PewterCity"]
    assert edges and back
    assert all(c["fromTile"][0] == 47 and c["toTile"] == [0, c["fromTile"][1] - 10] for c in edges), edges
    assert all(c["toTile"] == [47, c["fromTile"][1] + 10] for c in back), back


PROF_OAK = 71  # OBJ_EVENT_GFX_PROF_OAK in pokefirered's event_objects.h


def test_mapEventsAtKnownSpots(rom):
    """Pallet's house door leads into 4-0 (the player's house 1F); Oak stands in his lab; Route 1's sign by the ledge."""
    assert {"tile": (6, 7), "toMap": (4, 0), "warpId": 1} in mapEvents(rom, 3, 0)["warps"]
    assert any(o["graphics"] == PROF_OAK for o in mapEvents(rom, 4, 3)["objects"])
    assert [s["tile"] for s in mapEvents(rom, 3, 19)["signs"]] == [(9, 31)]


# Signs left without a word of their own, each with its reason. None: pokefirered labels every one.
NO_WORD = {}
# Signs not marked ?, each with its reason.
NOT_MARKED = {
    (3, 1, 36, 10): "Viridian's gym door: a door the player walks through once it opens, so it stays D",
    (7, 1, 4, 1): "Cerulean's robbed house: the hole in the wall is a way out, so it stays D",
}


def test_everySignHasAWordAndIsMarked(rom):
    """Every sign event in the ROM gets a word from sign_words.json and the screen's ?, as the walk into it says."""
    unnamed, unmarked = {}, {}
    for bank, number in allMaps(rom):
        layout = _layout(rom, bank, number)
        for (x, y), word in signWords(rom, bank, number).items():
            if word == "something to check":
                unnamed[bank, number, x, y] = word
            collision, behaviour = layout.get((x, y), (1, 0))
            if (mark := _mark(collision, behaviour, True)) != "?":
                unmarked[bank, number, x, y] = mark
    assert unnamed.keys() == NO_WORD.keys(), unnamed
    assert unmarked.keys() == NOT_MARKED.keys(), unmarked


def test_vermilionGymCansAndStatues(rom):
    """The cans sit on plain ground and the statues on a sign metatile: the table names both, the screen marks
    them ?, and a walk into a can names it."""
    words = signWords(rom, 9, 6)
    assert words[1, 10] == "trash can" and words[3, 17] == "statue"
    _, *rows, _ = screenMap((9, 6, 5, 16), (), rom).split("\n")
    marks = [row.split(" ") for row in rows]
    me = next((r, c) for r, row in enumerate(marks) for c, m in enumerate(row) if m == "@")
    assert marks[me[0] + 1][me[1] - 2] == "?" and marks[me[0] - 2][me[1] - 2] == "?"  # (3, 17) and (3, 14)
    assert (blockedBy((9, 6, 1, 11), "Up", rom) or "").startswith("hit something to check with A (trash can)")


def test_openRunsCountWhatTheScreenShows(rom):
    """Route 12 at (14, 27), on the bank below its gate (run turn 13645): water south, the bank runs 5 each way,
    and the path north leaves the screen after 4. A person two tiles left ends that run at 1."""
    from tiles import openRuns
    assert openRuns((3, 30, 14, 27), (), rom) == {"Up": 4, "Down": 0, "Left": 5, "Right": 5}
    assert openRuns((3, 30, 14, 27), {(12, 27)}, rom)["Left"] == 1
