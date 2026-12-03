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
import dialog
import run


def statusStuck(history, tmp_path, repeatAlert, inBattle=False):
    player = SimpleNamespace(run=lambda: None, turn=0, history=history, inBattle=inBattle,
                             cfg=SimpleNamespace(logPath=tmp_path / "run.jsonl", repeatAlert=repeatAlert,
                                                 answerWindow=20, answerRepeats=4))
    return run.Runner(player).status()["stuck"]


@pytest.mark.parametrize("history, repeatAlert, expected", [
    ([], 3, {"repeat": 0, "oscillation": 0, "alert": 3, "answer": "", "refusal": ""}),
    ([{"action": "press a", "result": "nothing responded"}] * 4, 3,
     {"repeat": 4, "oscillation": 0, "alert": 3, "answer": "", "refusal": ""}),
    ([{"action": action, "result": "walked"} for _ in range(3) for action in ("goto route 2", "goto route 22")],
     3, {"repeat": 1, "oscillation": 6, "alert": 3, "answer": "", "refusal": ""}),
])
def test_status_carries_the_stuck_counts(history, repeatAlert, expected, tmp_path):
    assert statusStuck(history, tmp_path, repeatAlert) == expected


def test_battle_zeroes_the_meter_without_consuming_the_loop(tmp_path):
    history = [{"action": action, "result": "walked"} for _ in range(3)
               for action in ("goto route 2", "goto route 22")]
    assert statusStuck(history, tmp_path, 3, True) == {"repeat": 0, "oscillation": 0, "alert": 3,
                                                       "answer": "", "refusal": ""}
    assert statusStuck(history, tmp_path, 3, False)["oscillation"] == 6


def test_status_carries_the_same_words_fact_and_the_same_step_fact(tmp_path):
    answer = [{"action": a, "result": f'{dialog.SAYS}"Nope!"'}
              for a in ("press a", "move right 1", "move left 1", "press b")]
    refusal = [{"action": f"move right {n}", "result": "walked 0 of 1 tile(s) right.",
                "refused": ("Route 3", (4, 5), "right")} for n in range(1, 5)]

    said, stuck = statusStuck(answer, tmp_path, 3), statusStuck(refusal, tmp_path, 3)
    assert 'has answered "Nope!" 4 times' in said["answer"] and not said["refusal"]
    assert "has been refused 4 times" in stuck["refusal"] and not stuck["answer"]
