"""The game's own walls and ledges, read from the map layouts in the ROM (LeafGreen U v1.1).

Positions are the player's RAM ones, never planner tiles or the +7 live map.
"""

import functools
import os
import struct

MAP_GROUPS = 0x083526F8  # gMapGroups in LeafGreen U v1.1
ROM_BASE = 0x08000000
PRIMARY_METATILES = 640
LEDGES = {0x38: "Right", 0x39: "Left", 0x3A: "Up", 0x3B: "Down"}  # behaviour: the way it is jumped


def romTiles(rom: bytes, bank: int, number: int):
    """Yield (x, y, collision, behaviour) for every tile of the map's layout."""
    def u32(ptr):
        return struct.unpack_from("<I", rom, ptr - ROM_BASE)[0]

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


@functools.cache
def _rom() -> bytes:
    path = os.environ.get("ROM")
    return open(path, "rb").read() if path else b""


@functools.cache
def _layout(rom: bytes, bank: int, number: int) -> dict:
    return {(x, y): (collision, behaviour) for x, y, collision, behaviour in romTiles(rom, bank, number)}


def ledgeAhead(ram: tuple, direction: str, rom: bytes | None = None) -> str | None:
    """The way the ledge in front can be jumped, or None if it is no ledge or the position can't be trusted."""
    rom = _rom() if rom is None else rom
    bank, number, x, y = ram
    if not rom:
        return None
    try:
        layout = _layout(rom, bank, number)
    except struct.error:
        return None  # not this ROM's map table
    dx, dy = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}[direction]
    here, ahead = layout.get((x, y)), layout.get((x + dx, y + dy))
    if here is None or here[0] or ahead is None:
        # Standing on a wall means position and layout disagree; off the edge is the next map.
        if here is not None and here[0]:
            print(f"tiles: RAM {ram} is a wall in the ROM layout; not naming the tile ahead")
        return None
    return LEDGES.get(ahead[1])
