"""RomMaps warp connections onto a cave door (0x60): the game always walks the player south off it
(pokefirered GetAdjustedInitialDirection), so toTile is the tile south of it when that tile is walkable.

Reads only the ROM: deploy/test-box.sh run tests/test_cave_door_sweep.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "harness"))
import rommaps
import tiles


def _caveDoorArrivals(maps):
    """(source map, warp tile, destination map, expected toTile) for each warp onto a cave door with open ground south."""
    found = []
    for (bank, number), source in maps.names.items():
        for warp in tiles.mapEvents(maps.rom, bank, number)["warps"]:
            to = warp["toMap"]
            if to not in maps.names or to[1] == rommaps.DYNAMIC:
                continue
            landing = maps._landing(*to, warp["warpId"])
            if landing is None:
                continue
            layout = tiles._layout(maps.rom, *to)
            x, y = landing
            if layout[x, y][1] == rommaps.CAVE_DOOR and layout.get((x, y + 1), (1, 0))[0] == 0:
                found.append((source, tuple(warp["tile"]), maps.names[to], (x, y + 1), (x, y)))
    return found


def _arrival(maps, source, warpTile, dest, landing):
    """The connections of that warp: from the tile at or beside it, into dest, landing on the door or a step from it."""
    near = [c for c in maps.connections[source]
            if c["type"] != "edge" and c["toMap"] == dest
            and abs(c["fromTile"][0] - warpTile[0]) + abs(c["fromTile"][1] - warpTile[1]) <= 1
            and abs(c["toTile"][0] - landing[0]) + abs(c["toTile"][1] - landing[1]) <= 1]
    return near


def test_every_cave_door_arrival_walks_south():
    maps = rommaps.need()
    arrivals = _caveDoorArrivals(maps)
    assert arrivals
    wrong, checked = [], 0
    for source, warpTile, dest, expected, landing in arrivals:
        for c in _arrival(maps, source, warpTile, dest, landing):
            checked += 1
            if tuple(c["toTile"]) != expected:
                wrong.append((source, c["fromTile"], c["press"], dest, tuple(c["toTile"]), expected))
    assert checked
    assert not wrong, f"{len(wrong)} of {checked} cave-door arrivals do not walk south, first: {wrong[:6]}"


@pytest.mark.parametrize("source, fromTile, dest, expected", [
    ("1-2-MtMoon_B1F", (45, 4), "-Route4", (32, 6)),
    ("1-81-RockTunnel_1F", (17, 2), "-Route10", (8, 20)),
])
def test_known_ladders(source, fromTile, dest, expected):
    maps = rommaps.need()
    conns = [c for c in maps.connections[source] if c["toMap"].endswith(dest) and c["type"] != "edge"
             and abs(c["fromTile"][0] - fromTile[0]) + abs(c["fromTile"][1] - fromTile[1]) <= 1]
    assert conns, (source, fromTile)
    assert {tuple(c["toTile"]) for c in conns} == {expected}
