"""Sweep repro for harness/dialog.py: a batch of A presses must stop at a YES/NO menu it did not answer.

Runs in the box against the live emulator, through the repo's conftest pause/restore.
"""

import sys
import time

import pytest

sys.path[:0] = ["/app", "/repo/harness", "/repo/tests"]
import hooks
import player_ai
from test_screens import load

hooks.install(player_ai)  # as harness/run.py does


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def press(ai, count: int) -> str:
    load("nurse_welcome")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["a", str(count)])
    time.sleep(1)  # the menu draws a moment after the text; read it only once it has
    return result


def test_control_one_press_does_not_answer_the_nurse(ai):
    assert "take your POK" not in press(ai, 1)


def test_control_four_presses_stop_at_the_menu_and_say_so(ai):
    result = press(ai, 4)
    assert "YES/NO" in result and ai.actions._readChoice()["open"], result


def test_press_a_five_times_stops_at_the_nurses_yes_no(ai):
    """The batch ends when the YES/NO opens; the question stays unanswered (not answered by a later A)."""
    result = press(ai, 5)
    assert "take your POK" not in result and ai.actions._readChoice()["open"], result
