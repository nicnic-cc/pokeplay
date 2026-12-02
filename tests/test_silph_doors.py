"""Silph Co's card-key doors, from a real state: the load script draws them shut, the planner and the step check
agree, and the door's flag opens them. test_changed_tiles.py checks every map offline, only Vermilion Gym live.
deploy/test-box.sh run tests/test_silph_doors.py
"""

import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import game
import player_ai
import rommaps
import tiles
from pathfinder import BLOCKED, WALKABLE_TYPES
from test_changed_tiles import load

ELEVENTH, DOOR_FLAG = (1, 57), 653  # FLAG_SILPH_11F_DOOR: Giovanni's room, south of the floor's east part
DOOR = [(x, y) for x in (5, 6) for y in (16, 17)]


@pytest.fixture(scope="module")
def ai():
    cfg = player_ai.Config()
    tmp = Path(tempfile.mkdtemp())
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
    yield player_ai.PlayerAI(cfg)
    tiles.setChanged({})


def test_the_11f_card_key_door_is_shut_until_its_flag_is_set(ai):
    """silph_11f_east was saved with flag 653 clear: the door is a wall the A press reads, and with the flag set
    (as the Card Key sets it) the planner has it open and a step through says nothing."""
    load(ai, "silph_11f_east")
    ai.observe()
    assert DOOR_FLAG not in game.flags(ai.client)
    grid, pf = ai.maps.names[ELEVENTH], ai.nav.pf
    try:
        for flags, solid in (({*()}, True), ({DOOR_FLAG}, False)):
            rommaps.need().show(pf, flags)
            kinds = {pf.tileData[grid]["tiles"][y][x] for x, y in DOOR}
            assert (kinds == {BLOCKED}) if solid else (kinds <= WALKABLE_TYPES), (flags, kinds)
            said = tiles.blockedBy((*ELEVENTH, 5, 15), "Down")
            assert (said is not None and "to check with A" in said) == solid, (flags, said)
    finally:
        rommaps.need().show(pf, set())
