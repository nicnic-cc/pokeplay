"""The atlas layout (harness/atlas.py): every edge-connected map lands once, with no overlap.

Reads only the ROM, so it leaves the live game alone: deploy/test-box.sh run tests/test_atlas.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import atlas


def test_layout():
    data = atlas.build()
    assert len(data["groups"]) == 8
    assert len(data["maps"]) == 60
    # The legend names only these marks: NPC, mart, center and PC dots stay off the atlas.
    assert {p["kind"] for m in data["maps"] for p in m["dots"]} == {"trainer", "item"}
    assert sorted(g["label"] for g in data["groups"]) == ["Five Island", "Indigo Plateau", "Kanto", "One Island",
                                                          "Seven Island", "Six Island", "Three Island", "Two Island"]
    seen = set()
    for m in data["maps"]:
        key = (m["bank"], m["number"])
        assert key not in seen
        seen.add(key)
        assert m["w"] > 0 and m["h"] > 0
        assert len(m["tiles"]) == m["w"] * m["h"]
        assert m["x"] + m["w"] <= data["width"] and m["y"] + m["h"] <= data["height"]
        assert m["border"] == f"/atlas/border/{m['bank']}/{m['number']}.png"
        assert m["img"] == f"/atlas/map/{m['bank']}/{m['number']}.webp"
    # Sorted by left edge: once a box starts past this one's right edge, the rest do too.
    boxes = sorted((m["x"], m["y"], m["x"] + m["w"], m["y"] + m["h"]) for m in data["maps"])
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if b[0] >= a[2]:
                break
            assert not (a[1] < b[3] and b[1] < a[3]), f"maps overlap: {a} and {b}"


def test_border_is_served_for_atlas_maps_only():
    data = atlas.build()
    assert data["ext"] == atlas.EXTEND
    assert atlas.border(3, 0) is not None
    assert atlas.border(99, 99) is None
    art = atlas.image(3, 0)
    assert art is not None and art[:4] == b"RIFF" and art[8:12] == b"WEBP"  # WebP, not a PNG
