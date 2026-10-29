"""Rocket Hideout's lift with no flag set: walking out returns to the floor you came from (pokefirered
SetDynamicWarp), so the lift has a way out. With the lift key (flag 677) it has three.

Reads only the ROM: deploy/test-box.sh run tests/test_lift_sweep.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
from pathfinder import Pathfinder

LIFT = "1-46-RocketHideout_Elevator"
B1F, B2F = (next(n for n in rommaps.need().maps if n.endswith(f"RocketHideout_{floor}")) for floor in ("B1F", "B2F"))
LIFT_KEY = 677


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    return Pathfinder()


def _show(planner, flags, standing, cameFrom):
    """show() as observe() calls it: the map the player is on, and the save's dynamic warp."""
    maps = rommaps.need()
    maps.show(planner, flags, {}, (maps.maps[standing], {}), maps.maps[cameFrom])


def test_lift_without_the_key_has_a_way_out(planner):
    _show(planner, set(), LIFT, B1F)
    assert [to for to, _ in planner._neighbors(LIFT, [])] == [B1F]


def test_stale_dynamic_warp_is_no_way_into_a_lift_without_the_key(planner):
    _show(planner, set(), B2F, B1F)
    assert planner._neighbors(LIFT, []) == []


def test_control_lift_with_the_key_has_three_ways_out(planner):
    _show(planner, {LIFT_KEY}, LIFT, B1F)
    assert len(planner._neighbors(LIFT, [])) == 3
