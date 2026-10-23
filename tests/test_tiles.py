"""harness/tiles.py: painted grids against the ROM's walls and ledges and the ROM fit of their offsets, map edges from the
ROM, what a refused step ran into, the screen as text.

Reads only the ROM and the tileData JSONs, so it leaves the live game alone: docker exec -w /repo pp pytest tests/test_tiles.py
"""

import inspect
import json
import struct
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "vendor/aiPlaysPokemon/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
from tiles import (
    KINDS,
    LEDGES,
    MAP_GROUPS,
    ROM_BASE,
    blockedBy,
    mapEvents,
    paintedOffset,
    romTiles,
    screenMap,
)

GROUPS = 43  # map groups in FireRed/LeafGreen; together they hold 425 maps
OPEN = {1: "walkable", 3: "tall grass"}  # other painted types follow their own conventions (doors, objects)


@pytest.fixture(scope="module")
def rom() -> bytes:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return roms[0].read_bytes()


def test_paintedOpenTilesAreOpenInTheGame(rom):
    offsets = json.loads((TRACKING / "connectionData/mapOffsets.json").read_text())
    wrong = []
    for name, (ox, oy) in offsets.items():
        bank, number = map(int, name.split("-")[:2])
        tiles = json.loads((TRACKING / f"tileData/{name}.json").read_text())["tiles"]
        for x, y, collision, behaviour in romTiles(rom, bank, number):
            col, row = x + ox, y + oy
            if not (0 <= row < len(tiles) and 0 <= col < len(tiles[row])):
                continue
            painted = tiles[row][col]
            if painted in OPEN and (collision or behaviour in LEDGES):
                game = f"ledge jumped {LEDGES[behaviour]}" if behaviour in LEDGES else f"solid (behaviour {behaviour:#x})"
                wrong.append(f"{name} ({col}, {row}): painted {OPEN[painted]}, game {game}")
    assert not wrong, f"{len(wrong)} painted tiles the game blocks:\n" + "\n".join(wrong)


def test_ledgeNorthOfRoute1Start(rom):
    """Route 1 (14, 32), RAM position of a real run: the row above is a ledge jumped only southward."""
    assert "only be jumped going Down" in (blockedBy((3, 19, 14, 32), "Up", rom) or "")
    assert blockedBy((3, 19, 14, 32), "Left", rom) is None


@pytest.mark.parametrize("ram, direction, said", [
    ((3, 0, 8, 16), "Down", "hit water"),                    # Pallet Town's pond
    ((3, 19, 9, 32), "Up", "hit something to check with A (sign)"),  # Route 1's sign by the ledge
    ((3, 0, 5, 8), "Up", "hit something solid"),            # Pallet Town, a house wall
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


def allMaps(rom):
    """(bank, number) of every map: each group's table runs up to the next one, the last up to the group list."""
    tables = [struct.unpack_from("<I", rom, MAP_GROUPS - ROM_BASE + 4 * b)[0] for b in range(GROUPS)]
    ends = sorted(tables)[1:] + [MAP_GROUPS]
    def inRom(ptr):
        return ROM_BASE <= ptr < ROM_BASE + len(rom)

    out = []
    for b, start in enumerate(tables):
        end = min(e for e in ends if e > start)
        for n in range((end - start) // 4):
            header = struct.unpack_from("<I", rom, start - ROM_BASE + 4 * n)[0]
            if not inRom(header) or not inRom(struct.unpack_from("<I", rom, header - ROM_BASE)[0]):
                break
            out.append((b, n))
    return out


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


def test_romFitAgreesWithRecordedOffsets(rom):
    """Most recorded maps fit clearly; the ones that don't (small rooms, gatehouses) are left to upstream."""
    offsets = json.loads((TRACKING / "connectionData/mapOffsets.json").read_text())
    fits = {}
    for name, recorded in offsets.items():
        bank, number = map(int, name.split("-")[:2])
        tiles = json.loads((TRACKING / f"tileData/{name}.json").read_text())["tiles"]
        fits[name] = (paintedOffset(bank, number, tiles, rom), tuple(recorded))
    assert all(fit in (None, recorded) for fit, recorded in fits.values()), fits
    assert sum(fit is not None for fit, _ in fits.values()) >= 10, fits


def test_route3OffsetAfterThePewterSeam(rom):
    """A real run, turn 688: left Pewter at (47, 20), landed on Route 3 at RAM (0, 10); the paint matches RAM there."""
    sys.path[:0] = [str(TRACKING.parent), str(TRACKING)]
    import hooks
    import player_ai
    hooks.install(player_ai)
    nav = player_ai.Navigator(connect=False)
    nav._lastMap, nav._lastTile = "3-2-PewterCity", (47, 20)
    nav._calibrateOffset("3-21-Route3", {"map_bank": 3, "map_number": 21, "x": 0, "y": 10})
    assert nav.tracker.offsetFor("3-21-Route3") == (0, 0)


def test_seamsFollowTheRom(rom):
    """Pewter's east edge meets Route 3 ten rows up (ROM connection offset 10); the hand-made seam said nine."""
    sys.path[:0] = [str(TRACKING.parent), str(TRACKING)]
    import hooks
    import player_ai
    hooks.install(player_ai)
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


def test_paintedTrainersAreRomObjects(rom):
    """Every trainer the Route 3 paint names is on one of the map's object events, with sight to spot the player."""
    painted = json.loads((TRACKING / "tileData/3-21-Route3.json").read_text())["objectTrainers"]
    trainers = {o["trainer"]: o for o in mapEvents(rom, 3, 21)["objects"] if o["trainer"] is not None}
    ids = {i for found in painted.values() for i in found}
    assert len(ids) == 8 and ids <= trainers.keys(), (ids, trainers.keys())
    assert all(trainers[i]["sight"] > 0 for i in ids)
