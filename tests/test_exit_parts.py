"""An arrival counts for an exit line when it is in the part of the map the line lands in (_markTaken), on every map.
A landing on the map you stand on that reaches ground no walk from your tile does has a line of its own (_exits).

The line's tile is a warp landing, which can be a wall in the planner's grid (a cave mouth, a ladder): no walk from
the tile the player stands on after the game walks them off it reaches it, so a test that needs both ways found them
apart. Reads only the ROM: deploy/test-box.sh run tests/test_exit_parts.py
"""

import contextlib
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import matching
import player_ai
import tiles
from pathfinder import DIRECTIONS, LEDGE_HOP_DIRECTION, RETURN_TARGET, WALKABLE_TYPES, Pathfinder

SAME = player_ai.PlayerAI._inPart
CAPS = (frozenset(), frozenset({"cut", "surf", "strength", "rocksmash"}))
ROUTE_10, ROCKET_B1F, SILPH_5F = "3-28-Route10", "1-42-RocketHideout_B1F", "1-51-SilphCo_5F"


@pytest.fixture(scope="module")
def pf() -> Pathfinder:
    if not sorted((REPO / "rom").glob("*.gba")):
        pytest.skip("no ROM in rom/")
    return Pathfinder()


def _landings(pf) -> dict:
    """{map: [tile, ...]} every warp landing in the ROM, which is where an exit line's tile is."""
    found = {}
    for conns in pf.connections.values():
        for c in conns:
            if c.get("toTile") and c.get("toMap") not in (None, RETURN_TARGET):
                found.setdefault(c["toMap"], set()).add(tuple(c["toTile"]))
    return {name: sorted(tiles) for name, tiles in found.items() if pf.tileData.get(name)}


def _beside(pf, name, tile, caps) -> list:
    """The tiles next to `tile` that a walk from it reaches and a player can stand on: not a ledge's."""
    reach = pf._reachableFrom(name, tile, caps) or ()
    grid = pf.tileData[name]["tiles"]
    return [n for n in ((tile[0] + dx, tile[1] + dy) for dx, dy in DIRECTIONS.values())
            if n in reach and grid[n[1]][n[0]] not in LEDGE_HOP_DIRECTION]


def _stand(pf, name, tile, caps) -> list:
    return [tile, *_beside(pf, name, tile, caps)]


def _joined(pf, name, a, b, caps) -> bool:
    """Whether the tiles a player stands on at `a` and at `b` walk to each other both ways."""
    return any(y in (pf._reachableFrom(name, x, caps) or ()) and x in (pf._reachableFrom(name, y, caps) or ())
               for x in _stand(pf, name, a, caps) for y in _stand(pf, name, b, caps))


def _twoSided(pf, name, tile, caps) -> bool:
    """A pad or ladder between two grounds no walk joins: the player stays on it, so neither ground is its part."""
    beside = _beside(pf, name, tile, caps)
    return any(b not in (pf._reachableFrom(name, a, caps) or ()) for a in beside for b in beside)


def test_the_landing_and_the_tiles_beside_it_are_its_part(pf):
    wrong = [(name, tile, near, bool(caps))
             for caps in CAPS for name, landings in _landings(pf).items() for tile in landings
             if not _twoSided(pf, name, tile, caps)
             for near in _stand(pf, name, tile, caps) if not SAME(pf, name, near, tile, caps)]
    assert not wrong, f"{len(wrong)} arrivals beside a landing left out of its part: {wrong[:8]}"


def test_landings_no_walk_joins_never_share_an_arrival(pf):
    wrong, apart = [], 0
    for caps in CAPS:
        for name, landings in _landings(pf).items():
            for i, a in enumerate(landings):
                for b in landings[i + 1:]:
                    if _joined(pf, name, a, b, caps):
                        continue
                    apart += 1
                    wrong += [(name, a, b, bool(caps), near)
                              for near in _stand(pf, name, a, caps) if SAME(pf, name, near, b, caps)]
                    wrong += [(name, b, a, bool(caps), near)
                              for near in _stand(pf, name, b, caps) if SAME(pf, name, near, a, caps)]
    assert apart > 100  # the check is not vacuous
    assert not wrong, f"{len(wrong)} arrivals counted in a part no walk joins: {wrong[:8]}"


def test_an_arrival_below_a_ledge_is_not_in_the_part_above_it(pf):
    """A ledge is a one-way edge: the tile above reaches the one below and not back."""
    wrong, hops = [], 0
    for caps in CAPS:
        for name, info in pf.tileData.items():
            grid, width, height = info["tiles"], info["widthTiles"], info["heightTiles"]
            for y in range(height):
                for x in range(width):
                    way = LEDGE_HOP_DIRECTION.get(grid[y][x])
                    if way is None:
                        continue
                    dx, dy = DIRECTIONS[way]
                    above, below = (x - dx, y - dy), (x + dx, y + dy)
                    if not all(0 <= tx < width and 0 <= ty < height and grid[ty][tx] in WALKABLE_TYPES
                               for tx, ty in (above, below)):
                        continue  # a player stands on both ends
                    if below in (pf._reachableFrom(name, above, caps) or ()) and above not in (
                            pf._reachableFrom(name, below, caps) or ()):
                        hops += 1
                        if SAME(pf, name, below, above, caps):
                            wrong.append((name, above, below, bool(caps)))
    assert hops > 100
    assert not wrong, f"{len(wrong)} arrivals below a ledge counted above it: {wrong[:8]}"


def test_route_10_and_rocket_hideout_b1f_keep_their_parts_apart(pf):
    """Route 10's cave mouth (8, 19) is a wall tile: the line to it counts the arrival beside it, and not the south."""
    landings, none = _landings(pf), frozenset()
    for name in (ROUTE_10, ROCKET_B1F):
        tiles = landings[name]
        apart = [(a, b) for a in tiles for b in tiles if a < b and not _joined(pf, name, a, b, none)]
        assert apart, name
        for t in tiles:
            assert all(SAME(pf, name, near, t, none) for near in _stand(pf, name, t, none)), (name, t)
        for a, b in apart:
            assert not any(SAME(pf, name, near, b, none) for near in _stand(pf, name, a, none)), (name, a, b)
            assert not any(SAME(pf, name, near, a, none) for near in _stand(pf, name, b, none)), (name, a, b)


def _ownLines(pf, name, tile) -> list:
    """The lines _exits gives for parts of the map the player stands on."""
    ai = cast(player_ai.PlayerAI, SimpleNamespace(nav=SimpleNamespace(
        pf=pf, inferCapabilities=lambda _s: set(), warpStack=[], cameIn=None)))
    with contextlib.redirect_stdout(io.StringIO()):
        return [e for e in player_ai.PlayerAI._exits(ai, {"mapName": name, "tile": tile}, {}, []) if e["map"] == name]


def test_every_landing_past_the_players_walk_has_a_line(pf):
    """Silph Co 5F's corridor to the Card Key is entered only by landing on the pad at (10, 20): every map, from where
    a landing leaves the player, and a pad the walk has on both sides gets no line."""
    none, checked, wrong = frozenset(), 0, []
    for name, landings in _landings(pf).items():
        grid = pf.tileData[name]["tiles"]
        start = next((t for t in landings if grid[t[1]][t[0]] in WALKABLE_TYPES), None)
        if start is None:
            continue
        lines = _ownLines(pf, name, start)
        mine = pf._reachableFrom(name, start, none)
        for tile in landings:
            past = pf._reachableFrom(name, tile, none) - mine - {tile}
            listed = any(tile == e["tile"] or player_ai._parts(pf, name, [tile, e["tile"]], none)[0] == [tile, e["tile"]]
                         for e in lines)
            with contextlib.redirect_stdout(io.StringIO()):
                routed = pf.planToTiles(name, start, name, [tile], capabilities=none, warpStack=[])["found"]
            if past and routed:
                checked += 1
                if not listed:
                    wrong.append((name, start, tile))
    assert checked > 100
    assert not wrong, f"{len(wrong)} of {checked} landings past the walk have no line: {wrong[:8]}"
    lines = _ownLines(pf, SILPH_5F, (29, 2))
    assert all(e["part"] for e in lines)
    assert (10, 20) in [e["tile"] for e in lines]
    assert not {(15, 7), (33, 5)} & {e["tile"] for e in lines}  # pads with the walk's ground on every side


def test_a_pad_between_two_grounds_is_not_their_part(pf):
    """Silph Co 5F's pad line read "taken 1 time" with no arrival on it: its tile borrowed the corridor beside it."""
    none, pad = frozenset(), (10, 20)
    assert not SAME(pf, SILPH_5F, (29, 2), pad, none)
    assert not SAME(pf, SILPH_5F, (10, 19), pad, none)
    assert SAME(pf, SILPH_5F, pad, pad, none)


def test_open_ground_is_the_largest_patch_on_screen_not_walked():
    """Silph Co 5F's pad: with the way north walked, the line runs east along the corridor below it."""
    pf = Pathfinder()
    none, pad = frozenset(), (10, 20)
    reach = pf._reachableFrom(SILPH_5F, pad, none) or frozenset()
    north = {t for t in reach if t[1] <= 19}
    end = matching._openGround(pf, SILPH_5F, pad, none, north)
    assert end is not None and end[0] > pad[0] and end[1] >= 20, end
    assert matching._heading(pad, end).endswith("east")
    assert matching._openGround(pf, SILPH_5F, pad, none, set(reach)) is None
    wrong = []
    for name, landings in _landings(pf).items():
        for tile in landings:
            found = matching._openGround(pf, name, tile, none, set())
            near = found and abs(found[0] - tile[0]) <= tiles.SEEN_X and -tiles.SEEN_UP <= found[1] - tile[1] <= tiles.SEEN_DOWN
            if found and (not near or found not in (pf._reachableFrom(name, tile, none) or ()) or not matching._heading(tile, found)):
                wrong.append((name, tile, found))
    assert not wrong, f"{len(wrong)} lines off screen or out of reach: {wrong[:6]}"
