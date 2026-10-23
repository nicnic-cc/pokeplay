"""Painted grids against the ROM: a tile painted walkable must not be a wall or a one-way ledge in the game.

Reads only the ROM and the tileData JSONs, so it leaves the live game alone: docker exec -w /repo pp pytest tests/test_tiles.py
"""

import json
import struct
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
TRACKING = REPO / "vendor/aiPlaysPokemon/locationTracking"
MAP_GROUPS = 0x083526F8  # gMapGroups in LeafGreen U v1.1
ROM_BASE = 0x08000000
PRIMARY_METATILES = 640
LEDGES = {0x38: "east", 0x39: "west", 0x3A: "north", 0x3B: "south"}
OPEN = {1: "walkable", 3: "tall grass"}  # other painted types follow their own conventions (doors, objects)


def romTiles(rom: bytes, bank: int, number: int):
    """Yield (x, y, collision, behaviour) for every tile of the map's layout."""
    u32 = lambda ptr: struct.unpack_from("<I", rom, ptr - ROM_BASE)[0]
    header = u32(u32(MAP_GROUPS + 4 * bank) + 4 * number)
    width, height, _, blocks, primary, secondary = struct.unpack_from("<iiIIII", rom, u32(header) - ROM_BASE)
    attrs = (u32(primary + 20), u32(secondary + 20))
    for y in range(height):
        for x in range(width):
            block = struct.unpack_from("<H", rom, blocks - ROM_BASE + 2 * (y * width + x))[0]
            metatile = block & 0x3FF
            if metatile < PRIMARY_METATILES:
                attr = u32(attrs[0] + 4 * metatile)
            else:
                attr = u32(attrs[1] + 4 * (metatile - PRIMARY_METATILES))
            yield x, y, (block >> 10) & 3, attr & 0x1FF


def test_paintedOpenTilesAreOpenInTheGame():
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    rom = roms[0].read_bytes()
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
                game = f"{LEDGES[behaviour]} ledge" if behaviour in LEDGES else f"solid (behaviour {behaviour:#x})"
                wrong.append(f"{name} ({col}, {row}): painted {OPEN[painted]}, game {game}")
    assert not wrong, f"{len(wrong)} painted tiles the game blocks:\n" + "\n".join(wrong)
