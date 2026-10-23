"""People on the map, read live from the game's object table.

The navigator plans on static tile data, so a person in the way looked like a wall. These helpers
say where people stand now, and word what that means for a walk and for the report.
"""

import struct
from dataclasses import dataclass

ADDR = 0x02036E38   # gObjectEvents, measured on LeafGreen v1.1
SLOT = 0x24
COUNT = 16
COORD_BIAS = 7      # the game stores map coordinates +7
PLAYER_ID = 255
IS_PLAYER = 0x10000
FACING = {1: "Down", 2: "Up", 3: "Left", 4: "Right"}
STEP = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}
NEAR = 5            # Manhattan tiles the report covers

WAIT_ADVICE = "wait for them to move, talk to them with A, or go another way"
BOX_STOP = ("an event or a person stopped you and a text box is up: read it with A, "
            "it may say what to do next")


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
    """People now on the player's map; ram is (bank, number, x, y). Empty when it can't be read."""
    if ram is None:
        return []
    try:
        return parse(client.read_range(ADDR, SLOT * COUNT), ram[0], ram[1])
    except (OSError, ValueError, RuntimeError):  # RuntimeError: MGBAError
        return []


def delta(ram, tile) -> tuple[int, int]:
    """Planner tile minus RAM tile, from the fix and the state of the same moment."""
    return (tile[0] - ram[2], tile[1] - ram[3])


def blocked(people, shift) -> set[tuple[int, int]]:
    """Planner tiles people occupy: where they stand and where they came from."""
    return {(t[0] + shift[0], t[1] + shift[1]) for p in people for t in (p.tile, p.prev)}


def ahead(people, ram, direction) -> Person | None:
    """The person on the RAM tile one step from ram (bank, number, x, y) toward direction."""
    dc, dr = STEP[direction]
    tile = (ram[2] + dc, ram[3] + dr)
    return next((p for p in people if tile in (p.tile, p.prev)), None)


def standing(tile) -> str:
    return (f"someone is standing at {tuple(tile)}: talk to them with A or go around "
            f"(they may move on)")


def stuckAt(tiles) -> str:
    where = ", ".join(str(tuple(t)) for t in sorted(tiles))
    return f"people are in the way at {where}: {WAIT_ADVICE}"


def _offset(dc: int, dr: int) -> str:
    parts = []
    if dr:
        parts.append(f"{abs(dr)} {'up' if dr < 0 else 'down'}")
    if dc:
        parts.append(f"{abs(dc)} {'left' if dc < 0 else 'right'}")
    return ", ".join(parts)


def report(people, ram) -> str:
    """People within NEAR tiles of the player, nearest first; empty when there are none."""
    lines = []
    for p in people:
        dc, dr = p.tile[0] - ram[2], p.tile[1] - ram[3]
        dist = abs(dc) + abs(dr)
        if not 0 < dist <= NEAR:
            continue
        sx, sy = STEP.get(p.facing, (0, 0))
        faces = (sx and not dr and dc * sx < 0) or (sy and not dc and dr * sy < 0)
        lines.append((dist, f"- {_offset(dc, dr)}, facing {'you' if faces else p.facing.lower()}"))
    if not lines:
        return ""
    return ("PEOPLE NEAR YOU  (to talk: stand next to them, face them, press A)\n"
            + "\n".join(text for _, text in sorted(lines)))
