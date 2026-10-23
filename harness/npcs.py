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
NOT_NAMES = ("landmark", "pc")  # index categories that never name a person


@dataclass(frozen=True)
class Person:
    localId: int
    gfx: int
    tile: tuple[int, int]    # RAM tiles, the same ones game_state()['player'] x/y use
    prev: tuple[int, int]    # where they were a moment ago; the game blocks this tile too
    spawn: tuple[int, int]
    facing: str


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
            (sx - COORD_BIAS, sy - COORD_BIAS), FACING.get(s[0x18] & 0xF, "?")))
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


def report(people, ram, names=None) -> str:
    """People within NEAR tiles of the player, nearest first, each by names[localId]; empty when there are none."""
    names = names or {}
    lines = []
    for p in people:
        dc, dr = p.tile[0] - ram[2], p.tile[1] - ram[3]
        dist = abs(dc) + abs(dr)
        if not 0 < dist <= NEAR:
            continue
        sx, sy = STEP.get(p.facing, (0, 0))
        faces = (sx and not dr and dc * sx < 0) or (sy and not dc and dr * sy < 0)
        name = names.get(p.localId) or THINGS.get(p.gfx) or PEOPLE.get(p.gfx, UNKNOWN)
        facing = "" if isThing(p) else f", facing {'you' if faces else p.facing.lower()}"
        lines.append((dist, f"- {name}, {_offset(dc, dr)}{facing}"))
    if not lines:
        return ""
    return ("PEOPLE NEAR YOU  (to talk: stand next to them, face them, press A)\n"
            + "\n".join(text for _, text in sorted(lines)))
