"""A hung Ollama call stops the player's run and lets the operator's request through.

No emulator: deploy/test-box.sh run tests/test_model_timeout.py
"""

import sys
from pathlib import Path
from typing import cast

import httpx
import ollama
import pytest

pytestmark = pytest.mark.noemu

HARNESS = Path(__file__).parent.parent / "harness"
sys.path[:0] = [str(HARNESS), str(HARNESS / "locationTracking")]

import brain
import feasibility
import player_ai


class HungClient:
    def chat(self, **kwargs):
        raise httpx.ReadTimeout("no reply", request=httpx.Request("POST", "http://ollama.invalid"))


class HungPlayer(player_ai.PlayerAI):
    def __init__(self, cfg):
        self.cfg = cfg
        self.inbox = None
        self.turn = 0
        self.brain = brain.Brain(cfg)
        self.brain.api.client = cast(ollama.Client, HungClient())
        self.steps = []
        self.pressed = []

    def step(self) -> dict:
        self.steps.append("asked")
        self.brain._chat([{"role": "user", "content": "hello"}])
        self.pressed.append("button")
        return {}


def test_playerRunEndsOnTimeout(capsys):
    player = HungPlayer(player_ai.Config(modelTimeout=0.01))
    player.run()

    out = capsys.readouterr().out
    assert "model call gave up after 0.01s" in out
    assert len(player.steps) == 1  # no second turn after the give-up
    assert player.pressed == []  # the model call comes before any button press


def test_refereeLetsRequestThroughOnTimeout(capsys):
    referee = feasibility.Referee("m", timeout=0.01)
    referee.api.client = cast(ollama.Client, HungClient())

    verdict = referee.judge("walk north", "a report")

    assert verdict.accepted is True
    assert "timed out after 0.01s" in verdict.reason
    assert "referee call gave up after 0.01s" in capsys.readouterr().out
