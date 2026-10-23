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


def _u32(rom: bytes, ptr: int) -> int:
    return struct.unpack_from("<I", rom, ptr - ROM_BASE)[0]


def _header(rom: bytes, bank: int, number: int) -> int:
    """The map's MapHeader (pokefirered's global.fieldmap.h): layout, events, scripts, connections."""
    return _u32(rom, _u32(rom, MAP_GROUPS + 4 * bank) + 4 * number)


GROUPS = 43  # map groups in FireRed/LeafGreen; together they hold 425 maps


def allMaps(rom: bytes) -> list:
    """(bank, number) of every map: each group's table runs up to the next one, the last up to the group list."""
    tables = [_u32(rom, MAP_GROUPS + 4 * b) for b in range(GROUPS)]
    ends = sorted(tables)[1:] + [MAP_GROUPS]

    def inRom(ptr):
        return ROM_BASE <= ptr < ROM_BASE + len(rom)

    out = []
    for b, start in enumerate(tables):
        end = min(e for e in ends if e > start)
        for n in range((end - start) // 4):
            header = _u32(rom, start + 4 * n)
            if not inRom(header) or not inRom(_u32(rom, header)):
                break
            out.append((b, n))
    return out


def romTiles(rom: bytes, bank: int, number: int):
    """Yield (x, y, collision, behaviour) for every tile of the map's layout."""
    for x, y, collision, attr in romAttrs(rom, bank, number):
        yield x, y, collision, attr & 0x1FF


def romAttrs(rom: bytes, bank: int, number: int):
    """Yield (x, y, collision, attributes): behaviour in bits 0-8, encounter type in 24-26 (1 land, 2 water)."""
    u32 = functools.partial(_u32, rom)
    header = _header(rom, bank, number)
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
            yield x, y, (block >> 10) & 3, attr


@functools.cache
def _rom() -> bytes:
    path = os.environ.get("ROM")
    return open(path, "rb").read() if path else b""


@functools.cache
def _layout(rom: bytes, bank: int, number: int) -> dict:
    return {(x, y): (collision, behaviour) for x, y, collision, behaviour in romTiles(rom, bank, number)}


PAINTED_OPEN, PAINTED_BLOCKED = {1, 3}, {2, 4}  # walkable, tall grass; solid, water
SURE_FIT, SURE_RATIO = 0.90, 2.0  # a fit is trusted only this good, and this far ahead of the next shift
SHIFT_SLACK = 3  # tiles past the size difference a painted map is searched


def paintedOffset(bank: int, number: int, painted: list, rom: bytes | None = None) -> tuple | None:
    """Where RAM tile (0, 0) sits in a painted grid: the shift that best lines its open and blocked tiles
    up with the ROM's (water counts as blocked). None without a ROM or when no shift clearly wins."""
    rom = _rom() if rom is None else rom
    if not rom or not painted:
        return None
    try:
        layout = _layout(rom, bank, number)
    except struct.error:
        return None
    w, h = max(x for x, _ in layout) + 1, max(y for _, y in layout) + 1
    H, W = len(painted), len(painted[0])
    blocked = {xy for xy, (collision, behaviour) in layout.items() if collision or KINDS.get(behaviour, ("", ""))[1] == WATER}
    scores = []
    for oy in range(-SHIFT_SLACK, H - h + SHIFT_SLACK + 1):
        for ox in range(-SHIFT_SLACK, W - w + SHIFT_SLACK + 1):
            agree = n = 0
            for y in range(max(0, -oy), min(h, H - oy)):
                row = painted[y + oy]
                for x in range(max(0, -ox), min(w, W - ox)):
                    p = row[x + ox]
                    if p in PAINTED_OPEN or p in PAINTED_BLOCKED:
                        n += 1
                        agree += (p in PAINTED_BLOCKED) == ((x, y) in blocked)
            if n >= 20:
                scores.append((agree / n, ox, oy))
    if len(scores) < 2:
        return None
    (best, ox, oy), (nxt, *_) = sorted(scores, reverse=True)[:2]
    if best < SURE_FIT or (1 - nxt) <= SURE_RATIO * (1 - best):  # <=: two perfect fits tie
        return None
    return ox, oy


_fits: dict = {}


def mapOffset(mapName: str, tileData: dict) -> tuple | None:
    """paintedOffset for a planner map name like "3-21-Route3", worked out once per map."""
    if mapName not in _fits:
        bank, number = map(int, mapName.split("-")[:2])
        _fits[mapName] = paintedOffset(bank, number, (tileData.get(mapName) or {}).get("tiles") or [])
    return _fits[mapName]


SEAM_SIDES = {1: "south", 2: "north", 3: "west", 4: "east"}  # MapConnection.direction; 5 and 6 are dive/emerge


def romSeams(rom: bytes, bank: int, number: int) -> list:
    """The map's edge connections from its ROM header, in RAM tiles: one crossing per open stretch of the
    seam, at its first tile (as connections.json has it), as (direction, (toBank, toNumber), fromTile, toTile, width)."""
    table = _u32(rom, _header(rom, bank, number) + 12)
    if not table:
        return []
    count, entries = struct.unpack_from("<iI", rom, table - ROM_BASE)
    here = _layout(rom, bank, number)
    w, h = max(x for x, _ in here) + 1, max(y for _, y in here) + 1
    seams = []
    for i in range(count):
        side, shift, toBank, toNumber = struct.unpack_from("<BxxxiBB", rom, entries - ROM_BASE + 12 * i)
        if side not in SEAM_SIDES:
            continue
        there = _layout(rom, toBank, toNumber)
        tw, th = max(x for x, _ in there) + 1, max(y for _, y in there) + 1
        if side in (1, 2):  # along x: their column c meets our column c + shift
            pairs = [((c + shift, h - 1 if side == 1 else 0), (c, 0 if side == 1 else th - 1))
                     for c in range(max(0, -shift), min(tw, w - shift))]
        else:  # along y: their row r meets our row r + shift
            pairs = [((w - 1 if side == 4 else 0, r + shift), (0 if side == 4 else tw - 1, r))
                     for r in range(max(0, -shift), min(th, h - shift))]
        run: list = []
        for pair in pairs + [None]:
            if pair is not None and not here[pair[0]][0] and not there[pair[1]][0]:
                run.append(pair)
                continue
            if run:
                ours, theirs = run[0]
                seams.append((SEAM_SIDES[side], (toBank, toNumber), ours, theirs, len(run)))
            run = []
    return seams


def romEdges(tileData: dict, connections: dict, rom: bytes | None = None) -> int:
    """Swap the hand-made edge connections for the ROM's wherever both maps' paint fits the ROM clearly;
    doors, stairs and seams to maps without a clear fit stay. Returns how many maps changed."""
    rom = _rom() if rom is None else rom
    if not rom:
        return 0
    names = {tuple(map(int, name.split("-")[:2])): name for name in tileData}
    changed = 0
    for (bank, number), name in names.items():
        fit = mapOffset(name, tileData)
        if fit is None:
            continue
        edges, covered = [], set()
        for direction, to, ours, theirs, width in romSeams(rom, bank, number):
            toName = names.get(to)
            toFit = toName and mapOffset(toName, tileData)
            if not toFit:
                continue
            covered.add(toName)
            edges.append({"type": "edge", "direction": direction, "toMap": toName, "width": width,
                          "fromTile": [ours[0] + fit[0], ours[1] + fit[1]],
                          "toTile": [theirs[0] + toFit[0], theirs[1] + toFit[1]]})
        if edges:
            kept = [c for c in connections.get(name, []) if c.get("type") != "edge" or c.get("toMap") not in covered]
            connections[name] = kept + edges
            changed += 1
    return changed


TRAINER_BATTLE = 0x5C  # script command: trainerbattle type, trainer id, ...
CLONE = 255  # ObjectEventTemplate.kind of a copy of a neighbouring map's object, shown across the seam
HIDDEN_ITEM = 7  # BgEvent.kind; 1-4 can only be read facing north, south, east, west; 0 from any side
FACING = {0: None, 1: "Up", 2: "Down", 3: "Right", 4: "Left"}


@functools.cache
def mapEvents(rom: bytes, bank: int, number: int) -> dict:
    """The map's events from its ROM header, in RAM tiles: warps (doors, stairs), objects (people, trainers,
    item balls), signs and hidden items. Struct layouts: MapEvents and friends in pokefirered's global.fieldmap.h."""
    objCount, warpCount, _, bgCount, objs, warps, _, bgs = struct.unpack_from(
        "<BBBBIIII", rom, _u32(rom, _header(rom, bank, number) + 4) - ROM_BASE)
    out = {"warps": [], "objects": [], "signs": [], "hidden": []}
    for i in range(warpCount):
        x, y, _, warpId, toNumber, toBank = struct.unpack_from("<hhBBBB", rom, warps - ROM_BASE + 8 * i)
        out["warps"].append({"tile": (x, y), "toMap": (toBank, toNumber), "warpId": warpId})
    for i in range(objCount):
        localId, graphics, kind, x, y, _, movement, _, trainerType, sight, script, flag = struct.unpack_from(
            "<BBBxhhBBHHHIH", rom, objs - ROM_BASE + 24 * i)
        if kind == CLONE:
            continue
        code = rom[script - ROM_BASE:script - ROM_BASE + 4] if script else b""
        trainer = struct.unpack_from("<H", code, 2)[0] if code[:1] == bytes([TRAINER_BATTLE]) else None
        out["objects"].append({"id": localId, "tile": (x, y), "graphics": graphics, "movement": movement,
                               "trainer": trainer, "sight": sight if trainerType else 0, "script": script,
                               "flag": flag})
    for i in range(bgCount):
        x, y, _, kind, data = struct.unpack_from("<HHBBxxI", rom, bgs - ROM_BASE + 12 * i)
        if kind == HIDDEN_ITEM:
            out["hidden"].append({"tile": (x, y), "item": data & 0xFFFF})
        else:
            out["signs"].append({"tile": (x, y), "facing": FACING.get(kind), "script": data})
    return out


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
