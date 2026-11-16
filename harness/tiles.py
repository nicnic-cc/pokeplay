"""The game's own tiles, read from the map layouts in the ROM (LeafGreen U v1.1): what stops a step, and the screen as text.

Positions are the player's RAM ones, never planner tiles or the +7 live map. Tiles the game
changes in play (setChanged, readLive) are laid over the ROM's.
"""

import functools
import json
import os
import struct
from pathlib import Path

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
    # WATER is every behaviour in pokefirered's sBehaviorSurfable but the waterfall, currents included
    0x10: ("pond", WATER), 0x11: ("fast water", WATER), 0x12: ("water", WATER), 0x15: ("water", WATER),
    0x1A: ("water", WATER), 0x1B: ("water", WATER),
    0x50: ("current", WATER), 0x51: ("current", WATER), 0x52: ("current", WATER), 0x53: ("current", WATER),
    0x13: ("waterfall", WATERFALL),
    0x38: ("ledge", LEDGE), 0x39: ("ledge", LEDGE), 0x3B: ("ledge", LEDGE),
    0x30: ("barrier", BARRIER), 0x31: ("barrier", BARRIER), 0x32: ("barrier", BARRIER), 0x33: ("barrier", BARRIER),
    0x60: ("cave entrance or door", WARP), 0x61: ("ladder", WARP), 0x62: ("exit", WARP), 0x63: ("exit", WARP),
    0x64: ("exit", WARP), 0x65: ("exit", WARP), 0x66: ("hole", WARP), 0x67: ("warp tile", WARP),
    0x69: ("door", WARP), 0x6A: ("escalator", WARP), 0x6B: ("escalator", WARP), 0x6C: ("stairs", WARP),
    0x6D: ("stairs", WARP), 0x6E: ("stairs", WARP), 0x6F: ("stairs", WARP), 0x71: ("warp", WARP),
    0x23: ("ice", MOVES),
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
    for x, y, block, attr in _romBlocks(rom, bank, number):
        yield x, y, (block >> 10) & 3, attr


def _romBlocks(rom: bytes, bank: int, number: int) -> list:
    """(x, y, block, attributes) for each tile: the block holds metatile (bits 0-9), collision (10-11), elevation (12-15)."""
    return _blockList(rom, bank, number)


def attrOf(rom: bytes, bank: int, number: int, metatile: int) -> int:
    """A metatile's attributes, from the map's two tilesets: the primary holds the first PRIMARY_METATILES."""
    primary, secondary = _attrTables(rom, bank, number)
    if metatile < PRIMARY_METATILES:
        return _u32(rom, primary + 4 * metatile)
    return _u32(rom, secondary + 4 * (metatile - PRIMARY_METATILES))


@functools.cache
def _rom() -> bytes:
    path = os.environ.get("ROM")
    return open(path, "rb").read() if path else b""


def _romCache(f):
    """functools.cache, keyed on the ROM's hash instead of its bytes. A caller holding its own copy of the ROM
    (a second RomMaps reads the file again) has equal bytes in another object, and a cache keyed on bytes
    compares all 16 MB on every hit. Python keeps a bytes object's hash once computed, so this costs nothing."""
    cache = {}

    @functools.wraps(f)
    def cached(rom: bytes, *args):
        key = (hash(rom), len(rom), *args)
        if key not in cache:
            cache[key] = f(rom, *args)
        return cache[key]
    return cached


@_romCache
def _blockList(rom: bytes, bank: int, number: int) -> list:
    width, height, _, blocks = struct.unpack_from("<iiII", rom, _u32(rom, _header(rom, bank, number)) - ROM_BASE)
    out = []
    for y in range(height):
        for x in range(width):
            block = struct.unpack_from("<H", rom, blocks - ROM_BASE + 2 * (y * width + x))[0]
            out.append((x, y, block, attrOf(rom, bank, number, block & 0x3FF)))
    return out


def _tilesets(rom: bytes, bank: int, number: int) -> tuple:
    """The map layout's primary and secondary Tileset addresses."""
    return struct.unpack_from("<II", rom, _u32(rom, _header(rom, bank, number)) - ROM_BASE + 16)


@_romCache
def _attrTables(rom: bytes, bank: int, number: int) -> tuple:
    primary, secondary = _tilesets(rom, bank, number)
    return _u32(rom, primary + 20), _u32(rom, secondary + 20)


@_romCache
def _layout(rom: bytes, bank: int, number: int) -> dict:
    return {(x, y): (collision, behaviour) for x, y, collision, behaviour in romTiles(rom, bank, number)}


@_romCache
def romBlocks(rom: bytes, bank: int, number: int) -> dict:
    """(x, y) -> the ROM layout's block, as _romBlocks yields it."""
    return {(x, y): block for x, y, block, _ in _romBlocks(rom, bank, number)}


@_romCache
def _heights(rom: bytes, bank: int, number: int) -> dict:
    return {(x, y): block >> 12 for x, y, block, _ in _romBlocks(rom, bank, number)}


# A word for each solid metatile the game draws over open ground (load scripts, switches), from its label in
# pokefirered's metatile_labels.h, by the address of the tileset that holds it. Their behaviour is plain ground, so
# without this a step says only "something solid". Never "barrier": here that is a one-way edge (BARRIER_SIDE).
CLOSED_GATE, SHUT_DOOR = "a closed gate", "a shut door"
DRAWN: dict[int, dict[int, str]] = {
    0x082D4C1C: {0x2BF: "a counter"},  # gTileset_Mart: Mart_CounterMid_Top
    0x082D4C4C: {0x307: "raised rocks", 0x317: "raised rocks"},  # gTileset_Cave: Cave_RockBarrier_*
    0x082D4F1C: {  # gTileset_SilphCo: HideoutBarrier_*, then the card-key doors, HorizontalBarrier_* and VerticalBarrier_*
        **dict.fromkeys((0x2C6, 0x2C7, 0x2CE, 0x2CF, 0x2D6, 0x2D7), CLOSED_GATE),
        **dict.fromkeys((0x3B0, 0x3B1, 0x3B8, 0x3B9, *range(0x3C0, 0x3C6)), SHUT_DOOR)},
    0x082D4F7C: dict.fromkeys(  # gTileset_PokemonMansion: Barrier_Horizontal_* and Barrier_Vertical_*
        (0x2F8, 0x2F9, 0x2FA, 0x300, 0x301, 0x302, 0x350, 0x354, 0x355, 0x356, 0x358, 0x360, 0x362, 0x368, 0x36A,
         0x370, 0x372), CLOSED_GATE),
    0x082D5114: dict.fromkeys((0x29D, 0x29E, 0x29F, 0x2A5, 0x2A6, 0x2A7), SHUT_DOOR),  # gTileset_PokemonLeague: Entry_*_Closed
}


def drawnWord(rom: bytes, bank: int, number: int, block: int) -> str | None:
    """DRAWN's word for the block's metatile on this map, or None."""
    metatile = block & 0x3FF
    tileset = _tilesets(rom, bank, number)[metatile >= PRIMARY_METATILES]
    return DRAWN.get(tileset, {}).get(metatile)


# The tiles the game has changed from the ROM's, per map: {(bank, number): frozenset of ((x, y), block)}. Set each
# turn by rommaps.RomMaps.show, from the flags the load scripts test and from the live map.
_changed: dict = {}


def setChanged(changed: dict):
    global _changed
    _changed = {m: frozenset(tiles.items()) for m, tiles in changed.items() if tiles}


def changed(bank: int, number: int) -> frozenset:
    return _changed.get((bank, number), frozenset())


def blockNow(rom: bytes, bank: int, number: int, tile: tuple) -> int:
    """The tile's block as the game has it now: changed, else the ROM's."""
    return dict(changed(bank, number)).get(tuple(tile), romBlocks(rom, bank, number)[tuple(tile)])


def layoutNow(rom: bytes, bank: int, number: int) -> dict:
    """_layout with the tiles the game has changed: what the step check and the screen use."""
    return _layoutWith(rom, bank, number, changed(bank, number))


@_romCache
def _layoutWith(rom: bytes, bank: int, number: int, changes: frozenset) -> dict:
    layout = _layout(rom, bank, number)
    return {**layout, **{tile: ((block >> 10) & 3, attrOf(rom, bank, number, block & 0x3FF) & 0x1FF)
                         for tile, block in changes if tile in layout}}


@_romCache
def _heightsWith(rom: bytes, bank: int, number: int, changes: frozenset) -> dict:
    heights = _heights(rom, bank, number)
    return {**heights, **{tile: block >> 12 for tile, block in changes if tile in heights}}


LIVE_MAP = 0x03005040  # gBackupMapLayout in LeafGreen U v1.1: width, height, pointer to the blocks (EWRAM)
SAVE_LOCATION = 4  # SaveBlock1.location: map group and number, one byte each


def readLive(client, saveBlock: int, rom: bytes | None = None):
    """((bank, number), {(x, y): block} where the live map differs from the ROM's), or None when the live map
    is not the size of the save's map (mid-warp, off the map). The live map is padded by MAP_OFFSET (7)."""
    rom = _rom() if rom is None else rom
    bank, number = client.peek(saveBlock + SAVE_LOCATION, 2)
    width, height, at = struct.unpack("<iiI", client.peek(LIVE_MAP, 12))
    try:
        ours = romBlocks(rom, bank, number)
    except struct.error:
        return None  # not this ROM's map table
    w, h = max(x for x, _ in ours) + 1, max(y for _, y in ours) + 1
    if (width, height) != (w + 15, h + 14):
        return None
    live = struct.unpack(f"<{width * height}H", client.read_range(at, 2 * width * height))
    return (bank, number), {(x, y): live[(y + 7) * width + x + 7] for (x, y), block in ours.items()
                            if live[(y + 7) * width + x + 7] != block}


SEAM_SIDES = {1: "south", 2: "north", 3: "west", 4: "east"}  # MapConnection.direction; 5 and 6 are dive/emerge


def romSeams(rom: bytes, bank: int, number: int) -> list:
    """The map's edge connections from its ROM header, in RAM tiles: one crossing per open stretch of the
    seam, at its first tile, as (direction, (toBank, toNumber), fromTile, toTile, width)."""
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


TRAINER_BATTLE = 0x5C  # script command: trainerbattle type, trainer id, ...
CLONE = 255  # ObjectEventTemplate.kind of a copy of a neighbouring map's object, shown across the seam
HIDDEN_ITEM = 7  # BgEvent.kind; 1-4 can only be read facing north, south, east, west; 0 from any side
FACING = {0: None, 1: "Up", 2: "Down", 3: "Right", 4: "Left"}


@_romCache
def mapEvents(rom: bytes, bank: int, number: int) -> dict:
    """The map's events from its ROM header, in RAM tiles: warps (doors, stairs), objects (people, trainers,
    item balls), signs, hidden items and step-on triggers (a script that runs on stepping onto the tile while var
    holds value). Struct layouts: MapEvents and friends in pokefirered's global.fieldmap.h."""
    objCount, warpCount, coordCount, bgCount, objs, warps, coords, bgs = struct.unpack_from(
        "<BBBBIIII", rom, _u32(rom, _header(rom, bank, number) + 4) - ROM_BASE)
    out = {"warps": [], "objects": [], "signs": [], "hidden": [], "triggers": []}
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
    for i in range(coordCount):
        x, y, _, var, value, script = struct.unpack_from("<hhBxHHxxI", rom, coords - ROM_BASE + 16 * i)
        if script:  # weather coord events have none
            out["triggers"].append({"tile": (x, y), "var": var, "value": value, "script": script})
    for i in range(bgCount):
        x, y, _, kind, data = struct.unpack_from("<HHBBxxI", rom, bgs - ROM_BASE + 12 * i)
        if kind == HIDDEN_ITEM:
            out["hidden"].append({"tile": (x, y), "item": data & 0xFFFF})
        else:
            out["signs"].append({"tile": (x, y), "facing": FACING.get(kind), "script": data})
    return out


@_romCache
def trainerIntros(rom: bytes, bank: int, number: int) -> dict:
    """Trainer id -> the words of its challenge, for each trainer object on the map: trainerbattle's first text
    pointer, at script + 6 for every battle type (pokefirered asm/macros/event.inc). Words as the box shows them:
    whitespace runs made one space."""
    from mgba_client import gen3_decode_text  # mGBA/ is on the path only where a client is: tests import tiles alone
    out = {}
    for obj in mapEvents(rom, bank, number)["objects"]:
        if obj["trainer"] is None:
            continue
        text = _u32(rom, obj["script"] + 6) - ROM_BASE
        out[obj["trainer"]] = " ".join(gen3_decode_text(rom[text:text + 1024]).split())
    return out


_MAP_NAMES = json.loads(Path(__file__).with_name("mapnames.json").read_text())
_SIGN_WORDS = json.loads(Path(__file__).with_name("sign_words.json").read_text())  # built by sign_words.py


@_romCache
def signWords(rom: bytes, bank: int, number: int) -> dict:
    """RAM tile -> a word for each of the map's sign events: sign_words.json's, else a CHECK metatile's word,
    else "something to check". The table wins, since metatiles mislead: Vermilion Gym's trash cans sit on plain
    ground, and gym statues on a sign metatile."""
    layout = _layout(rom, bank, number)
    mapName = _MAP_NAMES[bank][number] if bank < len(_MAP_NAMES) and number < len(_MAP_NAMES[bank]) else ""
    table, out = _SIGN_WORDS.get(mapName, {}), {}
    for sign in mapEvents(rom, bank, number)["signs"]:
        x, y = sign["tile"]
        name, kind = KINDS.get(layout.get((x, y), (0, 0))[1], ("", PLAIN))
        out[x, y] = table.get(f"{x},{y}") or (name if kind == CHECK else "something to check")
    return out


# A CHECK behaviour with no script of its own: a counter only carries a talk across, and a signpost needs a sign event.
NO_SCRIPT = {0x80, 0x84}
NORTH_ONLY = {0x86, 0x87, 0x88, 0x8D, 0x8E}  # TV, Center and mart signs, link monitor, battle records
USED = {0x83, 0x8D, 0x8E, 0x8F}  # the PC, the link monitor, battle records, the questionnaire: not just read


@_romCache
def checkTiles(rom: bytes, bank: int, number: int) -> dict:
    """RAM tile -> (word, faces, lasting) for each ? no sign event covers, a metatile A reads on its own by its
    behaviour (GetInteractedMetatileScript): Silph Co's computers and phones. lasting as rommaps.lastingSigns."""
    signs, out = signWords(rom, bank, number), {}
    for tile, (_, behaviour) in _layout(rom, bank, number).items():
        word, kind = KINDS.get(behaviour, ("", PLAIN))
        if kind == CHECK and behaviour not in NO_SCRIPT and tile not in signs:
            out[tile] = (word, ("Up",) if behaviour in NORTH_ONLY else None, behaviour not in USED)
    return out


STEP = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}
# A barrier type blocks one side of its tile: leaving through it, or entering from the other side.
BARRIER_SIDE = {0x30: "Right", 0x31: "Left", 0x32: "Up", 0x33: "Down"}
OPPOSITE = {"Up": "Down", "Down": "Up", "Left": "Right", "Right": "Left"}


def refusedSteps(rom: bytes, bank: int, number: int) -> dict:
    """(x, y, direction) -> "barrier" or "height" for each step between two tiles the game refuses for that; walls,
    ledges and water are their own rules. Follows IsMetatileDirectionallyImpassable and IsElevationMismatchAt
    (pokefirered). Per map and its changed tiles, not per step."""
    return _refused(rom, bank, number, changed(bank, number))


@_romCache
def _refused(rom: bytes, bank: int, number: int, changes: frozenset) -> dict:
    layout, heights, out = _layoutWith(rom, bank, number, changes), _heightsWith(rom, bank, number, changes), {}
    for (x, y), here in layout.items():
        for direction, (dx, dy) in STEP.items():
            ahead = layout.get((x + dx, y + dy))
            if ahead is None:
                continue  # off the edge is the next map
            if BARRIER_SIDE.get(here[1]) == direction or BARRIER_SIDE.get(ahead[1]) == OPPOSITE[direction]:
                out[x, y, direction] = "barrier"
            elif ahead[1] in LEDGES or {KINDS.get(b, ("", PLAIN))[1] for b in (here[1], ahead[1])} & {WATER, WATERFALL}:
                continue
            # 0 goes anywhere; 15 keeps the height you had, and no open tile in the ROM has it
            elif (a := heights[x, y]) != 0 and (b := heights[x + dx, y + dy]) not in (0, 15) and a != b:
                out[x, y, direction] = "height"
    return out


CARRIES = {0x50: "Right", 0x51: "Left", 0x52: "Up", 0x53: "Down"}  # a current's behaviour: the way it pushes a surfer


def currentSteps(rom: bytes, bank: int, number: int) -> frozenset:
    """(x, y, direction) for each way a surfer on a current cannot steer: the push takes them on its way until a solid
    tile stops it, and only there do they steer (pokefirered DoForcedMovement). Per map and its changed tiles."""
    return _currents(rom, bank, number, changed(bank, number))


@_romCache
def _currents(rom: bytes, bank: int, number: int, changes: frozenset) -> frozenset:
    layout, out = _layoutWith(rom, bank, number, changes), set()
    for (x, y), (collision, behaviour) in layout.items():
        way = CARRIES.get(behaviour)
        ahead = way and layout.get((x + STEP[way][0], y + STEP[way][1]))
        if way and not collision and not (ahead and ahead[0]):
            out |= {(x, y, d) for d in STEP if d != way}
    return frozenset(out)


FAST_WATER = 0x11


def fastWaterSteps(rom: bytes, bank: int, number: int) -> frozenset:
    """(x, y, direction) for each step from land onto fast water: A there says the current is much too fast and Surf
    never starts (pokefirered GetInteractedWaterScript). A surfer already on the water may go onto it."""
    return _fastWater(rom, bank, number, changed(bank, number))


@_romCache
def _fastWater(rom: bytes, bank: int, number: int, changes: frozenset) -> frozenset:
    layout, out = _layoutWith(rom, bank, number, changes), set()
    for (x, y), (_, behaviour) in layout.items():
        if behaviour != FAST_WATER:
            continue
        for way, (dx, dy) in STEP.items():
            land = layout.get((x - dx, y - dy))
            if land and KINDS.get(land[1], ("", PLAIN))[1] != WATER:
                out.add((x - dx, y - dy, way))
    return frozenset(out)


SPINS = {0x54: "Right", 0x55: "Left", 0x56: "Up", 0x57: "Down"}  # a spin arrow's behaviour: the way it spins
ICE, STOP_SPIN = 0x23, 0x58


def forcedTiles(rom: bytes, bank: int, number: int) -> dict:
    """(x, y) -> a spin arrow's way, "ice" or "stop" for each open tile that moves the player by itself or ends that
    (pokefirered sForcedMovementFuncs, TryUpdatePlayerSpinDirection). Per map and its changed tiles."""
    return _forced(rom, bank, number, changed(bank, number))


@_romCache
def _forced(rom: bytes, bank: int, number: int, changes: frozenset) -> dict:
    words = {**SPINS, ICE: "ice", STOP_SPIN: "stop"}
    return {tile: words[behaviour] for tile, (collision, behaviour) in _layoutWith(rom, bank, number, changes).items()
            if behaviour in words and not collision}


def _trusted(ram: tuple, rom: bytes | None) -> dict | None:
    """The layout of ram's map as the game has it now, or None if there is no ROM or ram stands on a wall in it."""
    rom = _rom() if rom is None else rom
    bank, number, x, y = ram
    if not rom:
        return None
    try:
        layout = layoutNow(rom, bank, number)
    except struct.error:
        return None  # not this ROM's map table
    here = layout.get((x, y))
    if here is None or here[0]:
        # Standing on a wall means position and layout disagree (another ROM, a warp mid-frame).
        if here is not None:
            print(f"tiles: RAM {ram} is a wall in the layout; not naming tiles around it")
        return None
    return layout


# The step that takes an arrow or stair warp (pokefirered metatile_behaviors.h): MB_*_ARROW_WARP, MB_*_STAIR_WARP.
WARP_STEP = {0x62: "Right", 0x63: "Left", 0x64: "Up", 0x65: "Down", 0x6C: "Right", 0x6D: "Left", 0x6E: "Right",
             0x6F: "Left"}
DYNAMIC_WARP = (0x7F, 0x7F)  # MAP_DYNAMIC: a lift's doors, which lead where its panel last set


def warpAt(rom: bytes, bank: int, number: int, tile: tuple, layout: dict | None = None) -> dict | None:
    """The warp on tile, where the screen draws D: {"word", "toMap": a mapnames.json name or None for a dynamic
    warp, "step": the direction that takes it or None}. None on a tile with no warp event or no warp behaviour."""
    here = (layout or layoutNow(rom, bank, number)).get(tuple(tile))
    warp = next((w for w in mapEvents(rom, bank, number)["warps"] if w["tile"] == tuple(tile)), None)
    if here is None or warp is None:
        return None
    word, kind = KINDS.get(here[1], ("", PLAIN))
    if kind != WARP:
        return None
    toBank, toNumber = warp["toMap"]
    known = toBank < len(_MAP_NAMES) and toNumber < len(_MAP_NAMES[toBank])
    toMap = _MAP_NAMES[toBank][toNumber] if known and warp["toMap"] != DYNAMIC_WARP else None
    return {"word": word, "toMap": toMap, "step": WARP_STEP.get(here[1])}


def warpUnder(ram: tuple, rom: bytes | None = None) -> dict | None:
    """warpAt the RAM position: @ hides the D under the player, who arrives on stairs and can't see them."""
    layout = _trusted(ram, rom)
    return layout and warpAt(_rom() if rom is None else rom, ram[0], ram[1], ram[2:], layout)


def kindAhead(ram: tuple, direction: str, rom: bytes | None = None) -> str | None:
    """What walking does to the tile one step from the RAM position (WATER, LEDGE, ...), or None if the position
    can't be trusted or the step leaves the map."""
    layout = _trusted(ram, rom)
    dx, dy = STEP[direction]
    ahead = layout.get((ram[2] + dx, ram[3] + dy)) if layout else None
    return KINDS.get(ahead[1], ("", PLAIN))[1] if ahead else None


def blockedBy(ram: tuple, direction: str, rom: bytes | None = None) -> str | None:
    """What stops a step from the RAM position: "hit ..." words, or None if the position can't be trusted
    or the tile ahead looks open. The side checks follow IsMetatileDirectionallyImpassable (pokefirered)."""
    layout = _trusted(ram, rom)
    _, _, x, y = ram
    dx, dy = STEP[direction]
    ahead = layout and layout.get((x + dx, y + dy))
    if not layout or ahead is None:
        return None  # off the edge is the next map
    rom = _rom() if rom is None else rom
    collision, behaviour = ahead
    name, kind = KINDS.get(behaviour, ("", PLAIN))
    refused = refusedSteps(rom, ram[0], ram[1]).get((x, y, direction))
    if (jump := LEDGES.get(behaviour)) and jump != direction:
        return (f"hit a one-way ledge: it can only be jumped going {jump}, never climbed going {direction}. "
                f"Walk along it to where it ends")
    if refused == "barrier":
        return f"hit a barrier: this edge can't be crossed going {direction}"
    if kind == WATER:
        return "hit water"
    if kind == WATERFALL:
        return "hit a waterfall"
    # A sign event never stops a step by itself: Silph Co's doors are open in the ROM, drawn shut by a load
    # script (setChanged), and walked through once opened.
    sign = signWords(rom, ram[0], ram[1]).get((x + dx, y + dy))
    if collision and (sign or kind == CHECK):
        return f"hit something to check with A ({sign or name}): it is solid, but A while facing it reads it"
    if collision and (word := drawnWord(rom, ram[0], ram[1], blockNow(rom, ram[0], ram[1], (x + dx, y + dy)))):
        return f"hit {word}"
    if collision:
        return "hit something solid"
    if refused == "height":
        return f"hit a change in height: the ground ahead is on another level, so this edge can't be crossed going {direction}"
    return None


GRASS = {0x02, 0xD1}
MARKS = {"@": "you", "P": "person", "O": "thing to check with A, not a person", ".": "open", "#": "solid", "v ^ < >": "ledge, jumped only that way",
         "~": "water", "=": "barrier on one side", "D": "door, stairs or warp", "?": "something to check with A",
         '"': "tall grass"}
JUMP_MARK = {"Down": "v", "Up": "^", "Left": "<", "Right": ">"}


def _mark(collision: int, behaviour: int, sign: bool = False) -> str:
    """sign: a sign event is on the tile. A door one stays D: Viridian's locked gym door is a door too."""
    kind = KINDS.get(behaviour, ("", PLAIN))[1]
    if behaviour in LEDGES:
        return JUMP_MARK[LEDGES[behaviour]]
    for mark, group in (("~", WATER), ("~", WATERFALL), ("D", WARP), ("?", CHECK)):
        if kind == group:
            return mark
    if sign:
        return "?"
    if collision:
        return "#"
    return "=" if behaviour in BARRIER_SIDE else '"' if behaviour in GRASS else "."


def openRuns(ram: tuple, people=(), rom: bytes | None = None) -> dict:
    """How many open tiles (. and " on the screen map) run straight from the player each way, within what the
    screen shows; empty if the position can't be trusted. A person ends a run. A model that can't read a route
    off the screen map still reads "left 5" (decided 2026-10-28, user)."""
    layout = _trusted(ram, rom)
    if not layout:
        return {}
    bank, number, px, py = ram
    signs = signWords(_rom() if rom is None else rom, bank, number)
    reach = {"Up": SEEN_UP, "Down": SEEN_DOWN, "Left": SEEN_X, "Right": SEEN_X}
    runs = {}
    for direction, (dx, dy) in STEP.items():
        n = 0
        while n < reach[direction]:
            x, y = px + dx * (n + 1), py + dy * (n + 1)
            tile = layout.get((x, y))
            if tile is None or (x, y) in people or _mark(tile[0], tile[1], (x, y) in signs) not in ('.', '"'):
                break
            n += 1
        runs[direction] = n
    return runs


def screenMap(ram: tuple, people=(), rom: bytes | None = None, read=(), things=()) -> str:
    """The tiles the screen shows around the player as characters, with a legend of the marks used;
    empty if the position can't be trusted. people and things are RAM (x, y) tiles: a thing is not someone to talk
    to, and the model took a boulder for a person. Off this map's layout is blank.
    read are the signs looked at (npcs.Looked): a ? is "something to check", and the model re-read one 7 times in 20 turns."""
    layout = _trusted(ram, rom)
    if not layout:
        return ""
    bank, number, px, py = ram
    signs = signWords(_rom() if rom is None else rom, bank, number)
    rows = []
    for y in range(py - SEEN_UP, py + SEEN_DOWN + 1):
        row = []
        for x in range(px - SEEN_X, px + SEEN_X + 1):
            tile = layout.get((x, y))
            mark = "" if tile is None else _mark(tile[0], tile[1], (x, y) in signs)
            row.append("@" if (x, y) == (px, py) else "P" if (x, y) in people else "O" if (x, y) in things else
                       " " if tile is None else "#" if mark == "?" and (x, y) in read else mark)
        rows.append(" ".join(row).rstrip())
    used = set("".join(rows))
    legend = "  ".join(f"{m} {what}" for m, what in MARKS.items() if used & set(m.split()))
    return ("THE SCREEN AS TEXT  (one mark per tile, you are @, up is north)\n"
            + "\n".join(rows) + "\n" + legend)
