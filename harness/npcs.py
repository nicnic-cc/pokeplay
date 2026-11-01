"""People on screen, read live from the game's object table.

The navigator plans on static tile data, so a person in the way looked like a wall. These helpers
say where people stand now, and word what that means for a move and for the report.
"""

import json
import struct
from dataclasses import dataclass
from pathlib import Path

ADDR = 0x02036E38   # gObjectEvents, measured on LeafGreen v1.1
SLOT = 0x24
COUNT = 16
COORD_BIAS = 7      # the game stores map coordinates +7
PLAYER_ID = 255
IS_PLAYER = 0x10000
FACING = {1: "Down", 2: "Up", 3: "Left", 4: "Right"}
STEP = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}
NEAR = 5            # Manhattan tiles the report covers
# What the screen shows around the player (measured 2026-10-23): 7 tiles each side, 4 rows above, 5 below.
SEEN_X, SEEN_UP, SEEN_DOWN = 7, 4, 5
_SPRITES = json.loads((Path(__file__).with_name("sprites.json")).read_text())
PEOPLE = {int(k): v for k, v in _SPRITES["people"].items()}
THINGS = {int(k): v for k, v in _SPRITES["things"].items()}  # item balls, signs, cut trees: no one to talk to
UNKNOWN = "a person"
# gSpecialVar_LastTalked: local id of the last object the player talked to, or that walked up to battle.
# pokefirered.sym's address, measured on LeafGreen v1.1 (Oak 4, rival 8, a starter ball 5).
LAST_TALKED = 0x020370D2
REACH = 2           # Manhattan tiles to someone just talked to: 2 across a counter
NOT_YET = " (not talked to yet)"
TALKED = " (talked to)"
NOT_LOOKED = " (not looked at yet)"
LOOKED = " (looked at)"
# gSaveBlock1Ptr and gSaveBlock2Ptr, then pokefirered's offsets: temp flags 0x00-0x1F and vars 0x4000-0x400F, which
# ClearTempFieldEventData wipes on every map load, and the play time.
SAVE_BLOCKS, TEMP_FLAGS, TEMP_VARS, PLAY_TIME = 0x03005008, 0x0EE0, 0x1000, 0x0E
NOT_NAMES = ("landmark", "pc")  # index categories that never name a person


@dataclass(frozen=True)
class Person:
    localId: int
    gfx: int
    tile: tuple[int, int]    # RAM tiles, the same ones game_state()['player'] x/y use
    prev: tuple[int, int]    # where they were a moment ago; the game blocks this tile too
    spawn: tuple[int, int]
    facing: str
    movement: int | None = None  # MOVEMENT_TYPE_*, live: a script may change it (Pallet's sign lady)


def parse(raw: bytes, bank: int, number: int) -> list[Person]:
    """The active non-player slots that belong to map (bank, number)."""
    people = []
    for i in range(min(COUNT, len(raw) // SLOT)):
        s = raw[i * SLOT:(i + 1) * SLOT]
        flags = struct.unpack_from("<I", s, 0)[0]
        local = s[8]
        if not flags & 1 or flags & IS_PLAYER or local == PLAYER_ID:
            continue
        if (s[0xA], s[9]) != (bank, number):   # leftovers from the map just left
            continue
        sx, sy, x, y, px, py = struct.unpack_from("<6h", s, 0xC)
        people.append(Person(
            local, s[5], (x - COORD_BIAS, y - COORD_BIAS), (px - COORD_BIAS, py - COORD_BIAS),
            (sx - COORD_BIAS, sy - COORD_BIAS), FACING.get(s[0x18] & 0xF, "?"), s[6]))
    return people


def read(client, ram) -> list[Person]:
    """People on the player's screen; ram is (bank, number, x, y). Empty when it can't be read."""
    if ram is None:
        return []
    try:
        people = parse(client.read_range(ADDR, SLOT * COUNT), ram[0], ram[1])
    except (OSError, ValueError, RuntimeError):  # RuntimeError: MGBAError
        return []
    return [p for p in people
            if abs(p.tile[0] - ram[2]) <= SEEN_X and -SEEN_UP <= p.tile[1] - ram[3] <= SEEN_DOWN]


def isThing(person: Person) -> bool:
    return person.gfx in THINGS


def labels(people, mapName, shift, objectIndex, objectTrainers, beaten) -> dict[int, str]:
    """localId -> what to call each person: the index name at their spawn tile (or one off it, since the index
    stores the tile you talk from, a nurse's counter), with "(beaten)" for a beaten trainer; else a sprite word.
    shift is planner tile minus RAM tile, None when unknown; beaten() reads the beaten trainer ids, None if unread."""
    out = {p.localId: THINGS.get(p.gfx) or PEOPLE.get(p.gfx, UNKNOWN) for p in people}
    if shift is None or not mapName:
        return out
    entries = [(c, r, name) for category, found in objectIndex.items() if category not in NOT_NAMES
               for m, c, r, name in found if m == mapName]
    pairs = []
    for p in people:
        if isThing(p):
            continue
        sx, sy = p.spawn[0] + shift[0], p.spawn[1] + shift[1]
        pairs += [(abs(c - sx) + abs(r - sy), i, p.localId) for i, (c, r, _) in enumerate(entries)
                  if abs(c - sx) + abs(r - sy) <= 1]
    used, named, read = set(), set(), []
    for _, i, localId in sorted(pairs):  # closest first; each entry names one person
        if i in used or localId in named:
            continue
        used.add(i)
        named.add(localId)
        c, r, name = entries[i]
        ids = objectTrainers.get((mapName, c, r), [])
        if ids and not read:
            read.append(beaten())  # one flags read a turn, and only when a trainer is on screen
        won = ids and read[0] is not None and any(t in read[0] for t in ids)
        out[localId] = name + (" (beaten)" if won else "")
    return out


def names(nav, people, ram, fix) -> dict[int, str]:
    """What to call each person on screen (labels), from the planner's object index on this map."""
    shift = (fix["tile"][0] - ram[2], fix["tile"][1] - ram[3]) if fix and ram else None
    pf = nav.pf
    return labels(people, fix and fix.get("mapName"), shift, pf.objectIndex, pf.objectTrainers, nav.beatenTrainers)


def ahead(people, ram, direction: str) -> Person | None:
    """The person in the tile one step from ram (bank, number, x, y): one standing there before one leaving it."""
    dc, dr = STEP[direction]
    tile = (ram[2] + dc, ram[3] + dr)
    return (next((p for p in people if p.tile == tile), None)
            or next((p for p in people if p.prev == tile), None))


def _offset(dc: int, dr: int) -> str:
    parts = []
    if dr:
        parts.append(f"{abs(dr)} {'up' if dr < 0 else 'down'}")
    if dc:
        parts.append(f"{abs(dc)} {'left' if dc < 0 else 'right'}")
    return ", ".join(parts)


def playerFacing(client) -> str | None:
    """The way the player faces, from their own slot in the object table."""
    try:
        raw = client.read_range(ADDR, SLOT * COUNT)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: MGBAError
        return None
    for i in range(min(COUNT, len(raw) // SLOT)):
        s = raw[i * SLOT:(i + 1) * SLOT]
        flags = struct.unpack_from("<I", s, 0)[0]
        if flags & 1 and (flags & IS_PLAYER or s[8] == PLAYER_ID):
            return FACING.get(s[0x18] & 0xF)
    return None


def faced(people, ram, facing) -> Person | None:
    """The nearest person (not a thing) straight ahead within REACH: across a counter is 2."""
    sx, sy = STEP.get(facing, (0, 0))
    ahead = [p for p in people if not isThing(p) and (sx or sy)
             for n in range(1, REACH + 1) if p.tile == (ram[2] + sx * n, ram[3] + sy * n)]
    return min(ahead, key=lambda p: abs(p.tile[0] - ram[2]) + abs(p.tile[1] - ram[3]), default=None)


def lastTalked(client) -> int | None:
    try:
        return struct.unpack("<H", bytes(client.read_range(LAST_TALKED, 2)))[0]
    except (OSError, ValueError, RuntimeError, struct.error):  # RuntimeError: MGBAError
        return None


class Met:
    """Who the model has talked to, per map (bank-number) by local id: in Memory's data when there is one, so it
    survives a restart and a Load, and starts over with a new game; else for this run only."""

    def __init__(self):
        self.last, self.local = None, {}
        self.lastMap = None  # where self.last was first read or last changed: the game keeps it across a map load

    def _store(self, memory) -> dict:
        return memory.data.setdefault("talked", {}) if memory is not None else self.local

    def ids(self, memory, ram) -> set:
        return set(self._store(memory).get(f"{ram[0]}-{ram[1]}", [])) if ram else set()

    def check(self, client, memory, people, ram, boxUp: bool) -> None:
        """Mark who a box up is with: the person the player faces, or the one the game last talked to when
        that just changed, or a box is up on the map where it last changed, still within REACH. The game's
        value outlives the talk and the map, a sign's box leaves it as it was, and talking to someone with the
        same local id on another map leaves it as it was too: that is what the faced person covers. The value
        still catches someone who walked up and started the box themselves."""
        if ram is None:
            return
        now = lastTalked(client)
        changed = now != self.last and self.last is not None  # a first read is old news
        if now is not None and (changed or self.last is None):
            self.lastMap = ram[:2]
        self.last = now if now is not None else self.last
        ids = []
        if boxUp and (ahead := faced(people, ram, playerFacing(client))) is not None:
            ids.append(ahead.localId)
        if now is not None and (changed or (boxUp and self.lastMap == ram[:2])):
            who = next((p for p in people if p.localId == now and not isThing(p)), None)
            if who is not None and abs(who.tile[0] - ram[2]) + abs(who.tile[1] - ram[3]) <= REACH:
                ids.append(now)
        seen = self._store(memory).setdefault(f"{ram[0]}-{ram[1]}", []) if ids else []
        new = [i for i in dict.fromkeys(ids) if i not in seen]
        seen.extend(new)
        if new and memory is not None:
            memory.save()


class Looked:
    """The things a box opened on during this visit to a map: ("sign", RAM tile) or ("object", local id). Never in
    Memory, and cleared on leaving the map and on a Load: Vermilion Gym re-shuffles its switches on every entry, so a
    kept mark would steer the model off a can that may now hold one (decided 2026-10-26, user).

    A sign whose read stands (follow.signs) is also held in kept by map, past leaving, until the objective changes or
    a Load: Silph Co 5F's pad is reached only through 9F, and its door drew the model off it every time. An objective
    bounds it because the next one may need the sign: Silph's doors open once the Card Key is in the bag.

    A runner restart keeps them through path: nothing in RAM counts map loads, so a mark is kept only while the map,
    the temp flags and vars (VISIT, wiped and re-set on every map load: the gym's switches are there) and a play time
    not gone back still fit the last write. kept needs only the play time."""

    def __init__(self, path: Path | None = None, client=None):
        self.map, self.keys = None, set()
        self.kept, self.objective, self.restored = {}, None, False
        self.path, self.client, self.written = path, client, None

    def reset(self) -> None:
        self.map, self.keys = None, set()
        self.kept, self.objective = {}, None
        self.written = None
        if self.path is not None:
            self.path.unlink(missing_ok=True)

    def forObjective(self, objective) -> None:
        if not self.restored:
            self.restored = True
            if (saved := self._read()) is not None:
                self.objective = saved[0].get("objective")
                self.kept = {tuple(map(int, name.split("-"))): {tuple(tile) for tile in tiles}
                             for name, tiles in saved[0].get("kept", {}).items()}
        if objective != self.objective:
            self.kept, self.objective = {}, objective

    def ids(self, ram) -> set:
        if ram is None:
            return set()
        if ram[:2] != self.map:
            restored = self.map is None and self._restore(ram[:2])
            self.map, self.keys = ram[:2], restored or set()
        self._save()  # the temp vars move within a visit (the gym's last can)
        return self.keys | {("sign", tile) for tile in self.kept.get(ram[:2], ())}

    def _read(self) -> tuple | None:
        """looked.json and the visit now, unless the play time has gone back."""
        if self.path is None:
            return None
        try:
            saved = json.loads(self.path.read_text())
            visit, played = visitStamp(self.client)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, struct.error):
            return None  # RuntimeError: MGBAError
        return None if played < saved["played"] else (saved, visit)

    def _restore(self, map_) -> set | None:
        if (saved := self._read()) is None or tuple(saved[0]["map"]) != map_ or saved[0]["visit"] != saved[1]:
            return None
        return {(kind, tuple(key) if isinstance(key, list) else key) for kind, key in saved[0]["keys"]}

    def _save(self) -> None:
        if self.path is None or self.map is None:
            return
        try:
            visit, played = visitStamp(self.client)
        except (OSError, ValueError, AttributeError, RuntimeError, struct.error):
            return
        kept = {f"{bank}-{number}": sorted(tiles) for (bank, number), tiles in self.kept.items()}
        if (self.map, visit, self.keys, kept) == self.written:
            return
        self.path.write_text(json.dumps({"map": self.map, "visit": visit, "played": played, "kept": kept,
                                         "objective": self.objective, "keys": sorted(self.keys, key=str)}))
        self.written = (self.map, visit, set(self.keys), kept)

    def check(self, client, people, signs, ram) -> None:
        """Mark the thing the player faces, one step ahead, while a box is up: an object thing, else a sign read
        from that side (follow.signs)."""
        if ram is None or (facing := playerFacing(client)) not in STEP:
            return
        dc, dr = STEP[facing]
        tile = (ram[2] + dc, ram[3] + dr)
        thing = next((p for p in people if isThing(p) and p.tile == tile), None)
        self.ids(ram)  # settles the visit
        if thing is not None:
            self.keys.add(("object", thing.localId))
        else:
            read = next(((block, lasting) for _, _, faces, block, lasting in signs
                         if tile in block and (faces is None or facing in faces)), None)
            if read is None:
                return
            self.keys.update(("sign", t) for t in read[0])  # one read covers a whole door (follow.signs)
            if read[1]:
                self.kept.setdefault(ram[:2], set()).update(read[0])
        self._save()


def visitStamp(client) -> tuple[str, int]:
    """The map's temp flags and vars as hex, and the play time in frames: Looked's test of one visit."""
    block1, block2 = struct.unpack("<2I", bytes(client.read_range(SAVE_BLOCKS, 8)))
    temp = bytes(client.read_range(block1 + TEMP_FLAGS, 4)) + bytes(client.read_range(block1 + TEMP_VARS, 32))
    hours, minutes, seconds, frames = struct.unpack("<HBBB", bytes(client.read_range(block2 + PLAY_TIME, 5)))
    return temp.hex(), ((hours * 60 + minutes) * 60 + seconds) * 60 + frames


def _lookedMark(looked, key) -> str:
    return "" if looked is None else LOOKED if key in looked else NOT_LOOKED


def report(people, ram, names=None, talked=None, signs=(), looked=None, hidden=()) -> str:
    """People within NEAR tiles of the player, nearest first, each by names[localId] and marked by whether in
    talked (local ids), then things (item balls, signs) in a block of their own, since talk skips them, each marked
    by whether in looked (Looked keys), less those in hidden (Looked keys, follow.stranded); empty when there are none. A beaten trainer was talked to. The things block's only hint is its header's examine
    line: no line names a map or a fossil, or says a thing can be taken or opens a way (decided 2026-10-24, user)."""
    names = names or {}
    lines, things = [], []
    for label, tile, _, _, lasting in signs:  # follow.signs: no object there
        dc, dr = tile[0] - ram[2], tile[1] - ram[3]
        if (0 < abs(dc) + abs(dr) <= NEAR and ("sign", tile) not in hidden
                and not (lasting and looked and ("sign", tile) in looked)):
            things.append((abs(dc) + abs(dr), f"- {label}{_lookedMark(looked, ('sign', tile))}, {_offset(dc, dr)}"))
    for p in people:
        dc, dr = p.tile[0] - ram[2], p.tile[1] - ram[3]
        dist = abs(dc) + abs(dr)
        if not 0 < dist <= NEAR:
            continue
        sx, sy = STEP.get(p.facing, (0, 0))
        faces = (sx and not dr and dc * sx < 0) or (sy and not dc and dr * sy < 0)
        name = names.get(p.localId) or THINGS.get(p.gfx) or PEOPLE.get(p.gfx, UNKNOWN)
        if talked is not None and not isThing(p) and not name.endswith("(beaten)"):
            name += TALKED if p.localId in talked else NOT_YET
        if isThing(p):
            if ("object", p.localId) in hidden:
                continue
            things.append((dist, f"- {name}{_lookedMark(looked, ('object', p.localId))}, {_offset(dc, dr)}"))
        else:
            lines.append((dist, f"- {name}, {_offset(dc, dr)}, facing {'you' if faces else p.facing.lower()}"))
    blocks = []
    if lines:
        blocks.append("PEOPLE NEAR YOU  (to talk to one: talk <name>)\n"
                      + "\n".join(text for _, text in sorted(lines)))
    if things:
        blocks.append("THINGS NEAR YOU  (to look at one: examine <thing>)\n"
                      + "\n".join(text for _, text in sorted(things)))
    return "\n\n".join(blocks)
