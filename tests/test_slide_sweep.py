"""Pathfinder._pathToDirections on every spin-arrow and ice map: a slide edge from a stand tile is the press whose
step starts that slide, even when the landing is one tile off on an axis. A plain one-tile step is its direction.

Reads only the ROM: deploy/test-box.sh run tests/test_slide_sweep.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
from pathfinder import DIRECTIONS, Pathfinder


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    maps = rommaps.need()
    pf = Pathfinder()
    maps.show(pf, set(), {})
    return pf


def _slideEdges(pf, name):
    """(start, press, landing) for every stand tile and press whose step lands on a slide tile, unless another press
    ends on the same tile too: then either is the right press and the planner keeps the first (a plain step)."""
    grid = pf._mapGrid(name)
    tiles, width, height, forced = grid[0], grid[1], grid[2], grid[5]
    found, slides = {}, set()
    for row in range(height):
        for col in range(width):
            if (col, row) in forced or not pf._isWalkable(tiles[row][col], set()):
                continue
            for dName in DIRECTIONS:
                step = pf._stepTo(grid, (col, row), dName, set())
                if not step:
                    continue
                landing = step[0]
                if landing in forced:
                    landing = pf._slide(grid, landing, dName, set())
                    slides.add(((col, row), dName))
                if landing is not None and landing != (col, row):
                    found.setdefault(((col, row), landing), []).append(dName)
    return [(start, ways[0], landing) for (start, landing), ways in found.items()
            if len(ways) == 1 and (start, ways[0]) in slides]


def test_every_slide_edge_is_the_press_that_starts_it(planner):
    wrong, seen = [], 0
    for name in planner.tileData:
        if not planner._mapGrid(name)[5]:
            continue
        for start, press, landing in _slideEdges(planner, name):
            seen += 1
            got = planner._pathToDirections([(name, *start), (name, *landing)], set())
            if got != [press]:
                wrong.append((name, start, landing, press, got))
    assert seen
    assert not wrong, f"{len(wrong)} of {seen} slide edges got the wrong press, first: {wrong[:5]}"


def test_known_case_rocket_hideout_b2f(planner):
    name = "1-43-RocketHideout_B2F"
    assert planner._pathToDirections([(name, 9, 11), (name, 13, 10)], set()) == ["Down"]


def test_control_plain_step_is_its_direction(planner):
    name = "1-43-RocketHideout_B2F"
    assert planner._pathToDirections([(name, 5, 5), (name, 6, 5)], set()) == ["Right"]
