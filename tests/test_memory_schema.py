"""Memory.SCHEMA names every memories.json key with one load lifetime, and DEFAULTS holds every one of them.

Pure table check, no emulator: deploy/test-box.sh run tests/test_memory_schema.py
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking"):
    sys.path.insert(0, str(p))
from objectives import Memory

pytestmark = pytest.mark.noemu

LIFETIMES = {"identity", "rebuild", "keep", "reset", "cut", "set"}


def test_every_memory_key_has_one_lifetime_and_the_lifetime_set_is_known():
    missing = set(Memory.DEFAULTS) - set(Memory.SCHEMA)
    assert not missing, f"DEFAULTS keys with no SCHEMA lifetime: {sorted(missing)}"
    extra = set(Memory.SCHEMA) - set(Memory.DEFAULTS)
    assert not extra, f"SCHEMA keys with no DEFAULTS entry: {sorted(extra)}"
    assert set(Memory.SCHEMA.values()) <= LIFETIMES
