"""The game's own tiles, read from the map layouts in the ROM (LeafGreen U v1.1): what stops a step, and the screen as text.

Positions are the player's RAM ones, never planner tiles or the +7 live map.
"""

import functools
import os
import struct

from npcs import SEEN_DOWN, SEEN_UP, SEEN_X  # what the screen shows

MAP_GROUPS = 0x083526F8  # gMapGroups in LeafGreen U v1.1
ROM_BASE = 0x08000000
PRIMARY_METATILES = 640
LEDGES = {0x38: "Right", 0x39: "Left", 0x3A: "Up", 0x3B: "Down"}  # behaviour: the way it is jumped

# Every tile type the game's maps use, in plain words, and what it does to walking.
PLAIN, WATER, WATERFALL, LEDGE, BARRIER, WARP, MOVES, CHECK = (
    "plain", "water: needs Surf", "waterfall: needs Waterfall", "ledge", "barrier on one side",
    "door, stairs or warp", "moves you by itself", "something to check with A")
KINDS = {
    0x00: ("ground or wall", PLAIN), 0x02: ("tall grass", PLAIN), 0x08: ("cave floor", PLAIN),
    0x0C: ("stony ground", PLAIN), 0x16: ("puddle", PLAIN), 0x17: ("shoreline", PLAIN),
    0x20: ("boulder switch", PLAIN), 0x21: ("sand", PLAIN), 0x26: ("thin ice", PLAIN),
    0x28: ("hot spring", PLAIN), 0x2A: ("stairs", PLAIN), 0x2B: ("sandy cave floor", PLAIN),
    0x58: ("stop tile", PLAIN), 0xD1: ("tall grass", PLAIN),
    0x10: ("pond", WATER), 0x11: ("fast water", WATER), 0x15: ("water", WATER), 0x1B: ("water", WATER),
    0x13: ("waterfall", WATERFALL),
    0x38: ("ledge", LEDGE), 0x39: ("ledge", LEDGE), 0x3B: ("ledge", LEDGE),
    0x30: ("barrier", BARRIER), 0x31: ("barrier", BARRIER), 0x32: ("barrier", BARRIER), 0x33: ("barrier", BARRIER),
    0x60: ("cave entrance or door", WARP), 0x61: ("ladder", WARP), 0x62: ("exit", WARP), 0x63: ("exit", WARP),
    0x64: ("exit", WARP), 0x65: ("exit", WARP), 0x66: ("hole", WARP), 0x67: ("warp tile", WARP),
    0x69: ("door", WARP), 0x6A: ("escalator", WARP), 0x6B: ("escalator", WARP), 0x6C: ("stairs", WARP),
    0x6D: ("stairs", WARP), 0x6E: ("stairs", WARP), 0x6F: ("stairs", WARP), 0x71: ("warp", WARP),
    0x23: ("ice", MOVES), 0x50: ("current", MOVES), 0x52: ("current", MOVES), 0x53: ("current", MOVES),
    0x54: ("spin arrow", MOVES), 0x55: ("spin arrow", MOVES), 0x56: ("spin arrow", MOVES),
    0x57: ("spin arrow", MOVES), 0xD0: ("downhill slope", MOVES),
    0x80: ("counter", CHECK), 0x81: ("bookshelf", CHECK), 0x82: ("shop shelf", CHECK), 0x83: ("PC", CHECK),
    0x84: ("sign", CHECK), 0x85: ("town map", CHECK), 0x86: ("TV", CHECK), 0x87: ("sign", CHECK),
    0x88: ("sign", CHECK), 0x89: ("cabinet", CHECK), 0x8A: ("kitchen", CHECK), 0x8B: ("dresser", CHECK),
    0x8D: ("monitor", CHECK), 0x8E: ("battle records", CHECK), 0x8F: ("questionnaire", CHECK),
    0x90: ("food", CHECK), 0x91: ("sign", CHECK), 0x92: ("sign", CHECK), 0x93: ("blueprints", CHECK),
    0x94: ("painting", CHECK), 0x95: ("machine", CHECK), 0x96: ("telephone", CHECK), 0x97: ("computer", CHECK),
    0x98: ("poster", CHECK), 0x99: ("food", CHECK), 0x9A: ("trash bin", CHECK), 0x9B: ("cup", CHECK),
    0x9C: ("window", CHECK), 0x9D: ("window", CHECK), 0x9E: ("blinking lights", CHECK), 0x9F: ("tools", CHECK),
    0xA2: ("burglary", CHECK), 0xA3: ("monitor", CHECK),
}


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


STEP = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}
# A barrier type blocks one side of its tile: leaving through it, or entering from the other side.
BARRIER_SIDE = {0x30: "Right", 0x31: "Left", 0x32: "Up", 0x33: "Down"}
OPPOSITE = {"Up": "Down", "Down": "Up", "Left": "Right", "Right": "Left"}


def _trusted(ram: tuple, rom: bytes | None) -> dict | None:
    """The layout of ram's map, or None if there is no ROM or ram stands on a wall in it."""
    rom = _rom() if rom is None else rom
    bank, number, x, y = ram
    if not rom:
        return None
    try:
        layout = _layout(rom, bank, number)
    except struct.error:
        return None  # not this ROM's map table
    here = layout.get((x, y))
    if here is None or here[0]:
        # Standing on a wall means position and layout disagree (another ROM, a warp mid-frame).
        if here is not None:
            print(f"tiles: RAM {ram} is a wall in the ROM layout; not naming tiles around it")
        return None
    return layout


def blockedBy(ram: tuple, direction: str, rom: bytes | None = None) -> str | None:
    """What stops a step from the RAM position: "hit ..." words, or None if the position can't be trusted
    or the tile ahead looks open. The side checks follow IsMetatileDirectionallyImpassable (pokefirered)."""
    layout = _trusted(ram, rom)
    _, _, x, y = ram
    dx, dy = STEP[direction]
    ahead = layout and layout.get((x + dx, y + dy))
    if not layout or ahead is None:
        return None  # off the edge is the next map
    here = layout[(x, y)]
    collision, behaviour = ahead
    name, kind = KINDS.get(behaviour, ("", PLAIN))
    if (jump := LEDGES.get(behaviour)) and jump != direction:
        return (f"hit a one-way ledge: it can only be jumped going {jump}, never climbed going {direction}. "
                f"Walk along it to where it ends")
    if BARRIER_SIDE.get(here[1]) == direction or BARRIER_SIDE.get(behaviour) == OPPOSITE[direction]:
        return f"hit a barrier: this edge can't be crossed going {direction}"
    if kind == WATER:
        return "hit water: you can't cross it without Surf"
    if kind == WATERFALL:
        return "hit a waterfall: you can't climb it without Waterfall"
    if collision and kind == CHECK:
        return f"hit something to check with A ({name}): it is solid, but A while facing it reads it"
    return "hit something solid" if collision else None


GRASS = {0x02, 0xD1}
MARKS = {"@": "you", "P": "person", ".": "open", "#": "solid", "v ^ < >": "ledge, jumped only that way",
         "~": "water", "=": "barrier on one side", "D": "door, stairs or warp", "?": "something to check with A",
         '"': "tall grass"}
JUMP_MARK = {"Down": "v", "Up": "^", "Left": "<", "Right": ">"}


def _mark(collision: int, behaviour: int) -> str:
    kind = KINDS.get(behaviour, ("", PLAIN))[1]
    if behaviour in LEDGES:
        return JUMP_MARK[LEDGES[behaviour]]
    for mark, group in (("~", WATER), ("~", WATERFALL), ("D", WARP), ("?", CHECK)):
        if kind == group:
            return mark
    if collision:
        return "#"
    return "=" if behaviour in BARRIER_SIDE else '"' if behaviour in GRASS else "."


def screenMap(ram: tuple, people=(), rom: bytes | None = None) -> str:
    """The tiles the screen shows around the player as characters, with a legend of the marks used;
    empty if the position can't be trusted. people are RAM (x, y) tiles. Off this map's layout is blank."""
    layout = _trusted(ram, rom)
    if not layout:
        return ""
    _, _, px, py = ram
    rows = []
    for y in range(py - SEEN_UP, py + SEEN_DOWN + 1):
        row = []
        for x in range(px - SEEN_X, px + SEEN_X + 1):
            tile = layout.get((x, y))
            row.append("@" if (x, y) == (px, py) else "P" if (x, y) in people else
                       " " if tile is None else _mark(*tile))
        rows.append(" ".join(row).rstrip())
    used = set("".join(rows))
    legend = "  ".join(f"{m} {what}" for m, what in MARKS.items() if used & set(m.split()))
    return ("THE SCREEN AS TEXT  (one mark per tile, you are @, up is north)\n"
            + "\n".join(rows) + "\n" + legend)
