"""Every jump a plan makes inside one map is a warp pad the walk can fire (Pathfinder.hopFrom), on every map in the ROM.
_pathToDirections leaves such a jump out, so a walk that does not recognise it presses the directions after the
landing from beside the pad (Saffron Gym, 192 walks that gave up at 300 steps, 2026-11-04).

Plans from each pad's approach tile to tiles only its landing reaches, on each map with a warp onto itself. Reads only
the ROM: deploy/test-box.sh run tests/test_same_map_hops.py
"""

import itertools
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
from pathfinder import Pathfinder

CAPS = frozenset({"cut", "surf", "strength", "rocksmash"})
GOALS = 4  # per pad: enough to cross a second pad on the way, few enough to stay quick


def test_every_jump_in_a_plan_is_a_warp_the_walk_fires():
    if not sorted((REPO / "rom").glob("*.gba")):
        pytest.skip("no ROM in rom/")
    pf = Pathfinder()
    pads = [(name, c) for name, conns in pf.connections.items() for c in conns if c.get("toMap") == name]
    assert pads, "the ROM has maps whose warps land on the same map"
    hops = 0
    for name, c in pads:
        here, there = tuple(c["fromTile"]), tuple(c["toTile"])
        assert pf.hopFrom([(name, *here), (name, *there)]) is c
        goals = sorted((pf._reachableFrom(name, there, CAPS) or set()) - (pf._reachableFrom(name, here, CAPS) or set()))
        for goal in goals[:GOALS]:
            path = pf.planToTile(name, here, name, goal, capabilities=CAPS)["path"] or []
            for a, b in itertools.pairwise(path):
                if a[0] == b[0] and abs(a[1] - b[1]) + abs(a[2] - b[2]) > 1:
                    hops += 1
                    assert pf.hopFrom([a, b]), f"{name}: a plan jumps {a[1:]} to {b[1:]} and no warp does"
    assert hops, "no plan crossed a pad: the test checks nothing"
