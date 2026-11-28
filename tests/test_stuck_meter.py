"""Runner.status carries the stuck-loop counts the dashboard shows.

No emulator: deploy/test-box.sh run tests/test_stuck_meter.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

HARNESS = Path(__file__).parent.parent / "harness"
sys.path[:0] = [str(HARNESS), str(HARNESS / "locationTracking")]
import run


def statusStuck(history, tmp_path, repeatAlert):
    player = SimpleNamespace(run=lambda: None, turn=0, history=history,
                             cfg=SimpleNamespace(logPath=tmp_path / "run.jsonl", repeatAlert=repeatAlert))
    return run.Runner(player).status()["stuck"]


@pytest.mark.parametrize("history, repeatAlert, expected", [
    ([], 3, {"repeat": 0, "oscillation": 0, "alert": 3}),
    ([{"action": "press a", "result": "nothing responded"}] * 4, 3,
     {"repeat": 4, "oscillation": 0, "alert": 3}),
    ([{"action": action, "result": "walked"} for _ in range(3) for action in ("goto route 2", "goto route 22")],
     3, {"repeat": 1, "oscillation": 6, "alert": 3}),
])
def test_status_carries_the_stuck_counts(history, repeatAlert, expected, tmp_path):
    assert statusStuck(history, tmp_path, repeatAlert) == expected
