"""harness/tiles.py: painted grids against the ROM's walls and ledges, and the ledge a refused step ran into.

Reads only the ROM and the tileData JSONs, so it leaves the live game alone: docker exec -w /repo pp pytest tests/test_tiles.py
"""

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "vendor/aiPlaysPokemon/locationTracking"
sys.path.insert(0, str(REPO / "harness"))
from tiles import LEDGES, ledgeAhead, romTiles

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
    assert ledgeAhead((3, 19, 14, 32), "Up", rom) == "Down"
    assert ledgeAhead((3, 19, 14, 32), "Left", rom) is None


def test_untrustedPositionNamesNothing(rom):
    """Standing on the sign at (9, 31) can't happen, so the tile ahead isn't named; nor is one off the map."""
    assert ledgeAhead((3, 19, 9, 31), "Right", rom) is None
    assert ledgeAhead((3, 19, 14, 0), "Up", rom) is None
