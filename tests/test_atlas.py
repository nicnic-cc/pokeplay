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
    # Sorted by left edge: once a box starts past this one's right edge, the rest do too.
    boxes = sorted((m["x"], m["y"], m["x"] + m["w"], m["y"] + m["h"]) for m in data["maps"])
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if b[0] >= a[2]:
                break
            assert not (a[1] < b[3] and b[1] < a[3]), f"maps overlap: {a} and {b}"
