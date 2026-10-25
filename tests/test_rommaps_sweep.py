"""Sweep repros for rommaps.py: an object whose hide flag is set must not block a warp tile.

Reads only the ROM: run with the repo's conftest as a plugin (see the sweep brief).
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path("/repo")
sys.path[:0] = [str(REPO / "vendor/aiPlaysPokemon"), str(REPO / "vendor/aiPlaysPokemon/locationTracking")]
import rommaps
from pathfinder import PERSISTENT_OBJECT

CORRIDOR = "1-6-SSAnne_2F_Corridor"  # the Rival (hide flag 61) stands on the Captain's Office warp at (30, 2)


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


def test_a_flagged_object_is_not_painted_on_a_warp_tile(maps):
    """The Rival's hide flag (61) is ignored: a person who may be gone must not block the Captain's Office warp."""
    assert maps.tileData[CORRIDOR]["tiles"][2][30] != PERSISTENT_OBJECT


def test_the_captains_office_warp_has_a_connection(maps):
    """Painting the Rival on the warp tile leaves the warp out of the connections."""
    assert "1-11-SSAnne_CaptainsOffice" in {c["toMap"] for c in maps.connections[CORRIDOR]}


def test_control_another_corridor_door_has_its_connection(maps):
    assert "1-18-SSAnne_2F_Room1" in {c["toMap"] for c in maps.connections[CORRIDOR]}
