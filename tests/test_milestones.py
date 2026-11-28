"""Milestone events from real saved states, and the load cut on the event file.

Runs in a test box: deploy/test-box.sh run tests/test_milestones.py
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / "harness", ROOT / "tests"):
    sys.path.insert(0, str(p))
import player_ai
from milestones import MilestoneLog
from test_screens import load


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def test_saved_states_write_badge_catch_and_blackout_once(ai, tmp_path):
    path = tmp_path / "milestones.jsonl"
    log = MilestoneLog(path)

    load("pewter")
    assert log.observe(ai.observe(), ai.client) == []  # the first turn is a baseline

    load("cerulean_two_badges")
    gained = log.observe(ai.observe(), ai.client)
    assert [e["kind"] for e in gained] == ["badge", "catch", "catch"]
    assert "VENUSAUR" not in " ".join(e["text"] for e in gained)  # Ivysaur's evolution is not a catch
    assert isinstance(gained[0]["turn"], int) and gained[0]["map"]

    load("party_wiped")
    wiped = log.observe(ai.observe(), ai.client)
    assert [e["kind"] for e in wiped] == ["blackout"]

    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["kind"] for e in lines] == ["badge", "catch", "catch", "blackout"]
    assert all(e["time"] and isinstance(e["turn"], int) for e in lines)


@pytest.mark.noemu
def test_load_drops_events_after_the_save(tmp_path):
    saved = datetime(2026, 3, 14, 9, 30, 0)
    path = tmp_path / "milestones.jsonl"
    before = {"time": (saved - timedelta(seconds=1)).isoformat(), "turn": 7, "kind": "badge", "text": "A badge"}
    after = {"time": (saved + timedelta(seconds=1)).isoformat(), "turn": 9, "kind": "catch", "text": "A CATCH"}
    path.write_text(json.dumps(before) + "\n" + json.dumps(after) + "\n")

    log = MilestoneLog(path)
    log.baseline = {"badges": 1}
    assert log.cut(saved) == "1 event dropped"
    assert [json.loads(line) for line in path.read_text().splitlines()] == [before]
    assert log.baseline is None
