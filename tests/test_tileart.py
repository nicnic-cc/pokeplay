"""The atlas's map art (harness/tileart.py): the ROM's LZ77, its 13 palettes and every atlas map.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_tileart.py
"""

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import atlas
import tileart
import tiles

ROUTE1 = (3, 19)  # 24x40 tiles: 384x640 pixels


@pytest.fixture(scope="module")
def rom():
    return tiles._rom()


def test_lz77_gives_the_header_length(rom):
    primary, _ = tiles._tilesets(rom, *ROUTE1)
    data = rom[tiles._u32(rom, primary + 4) - tiles.ROM_BASE:]
    assert len(tileart.lz77(data)) == data[1] | data[2] << 8 | data[3] << 16


def test_palettes_are_thirteen(rom):
    palettes = tileart.palettes(rom, *ROUTE1)
    assert palettes.shape == (13, 16, 3)
    assert tuple(palettes[0, 0]) == (0, 0, 0)  # the game forces palette 0's colour 0 black


def test_webp_is_the_maps_native_size(rom):
    art = tileart.webp(*ROUTE1)
    assert art[:4] == b"RIFF" and art[8:12] == b"WEBP"
    image = cv2.imdecode(np.frombuffer(art, np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    assert image.shape[:2] == (640, 384)
    assert len(np.unique(image.reshape(-1, 3), axis=0)) > 1


def test_border_sprite_is_two_by_two_blocks():
    """Pallet Town's border is trees, so its sprite is a 32x32 picture of four metatiles."""
    image = cv2.imdecode(np.frombuffer(tileart.border(3, 0), np.uint8), cv2.IMREAD_COLOR)
    assert image is not None and image.shape[:2] == (32, 32)
    assert len(np.unique(image.reshape(-1, 3), axis=0)) > 1


def test_no_map_shows_a_palette_placeholder(rom):
    """Secondary palettes keep magenta and blue in colour 0. Those pixels are transparent, so a map that
    shows them read a tile or a palette from the wrong place: see the tile-index and backdrop rules."""
    for m in atlas.build()["maps"]:
        pixels = {tuple(int(c) for c in p) for p in tileart.render(rom, m["bank"], m["number"]).reshape(-1, 3)}
        assert (255, 0, 255) not in pixels, m["name"]
        assert (0, 0, 255) not in pixels, m["name"]
