"""What goto's refusal names as blocking the way: only what the screen shows, no tile (decided 2026-11-04, user).

Reads only the ROM: deploy/test-box.sh run tests/test_blocked_words.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import actions
import rommaps
from pathfinder import Pathfinder

B2F, ROUTE4 = "1-3-MtMoon_B2F", ("3-22-Route4", (32, 5))


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


def test_a_blocker_is_named_only_while_it_is_on_screen_and_without_its_tile(maps, monkeypatch):
    """Mt Moon B2F's fossil at (13, 7) shuts the way to Route 4: told only "no route found" the model gave up,
    but a fossil off the screen's top edge would name where the way runs. The objective's
    trainer line keeps tiles and other maps (blockedWords)."""
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf._buildMapGraph()
    pf._buildSemanticIndexes()
    monkeypatch.setattr(rommaps, "need", lambda: maps)
    nav = SimpleNamespace(pf=pf, warpStack=[], inferCapabilities=lambda _state: set())
    entry = {"map": ROUTE4[0], "tile": ROUTE4[1], "interact": False}
    def fix(tile):  # a position fix as the report holds it
        return {"mapName": B2F, "tile": tile}

    assert actions.blockedOnScreen(nav, fix((13, 9)), None, entry) == "the way is blocked by a fossil"  # 2 up
    assert actions.blockedOnScreen(nav, fix((13, 12)), None, entry) == ""  # 5 up: past the 4 rows shown
    assert actions.blockedWords(nav, fix((13, 12)), None, entry) == "the way is blocked by a fossil at (13, 7)"
