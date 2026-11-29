"""player_ai._oscillationAlert on real history: two goals pulling apart with wild fights between them.

Needs no emulator: deploy/test-box.sh run tests/test_oscillation.py
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA"),
                str(REPO / "harness/battle")]
import player_ai

LOOP = json.loads((Path(__file__).parent / "oscillation.json").read_text())
VARIED = json.loads((Path(__file__).parent / "same_answer.json").read_text())["varied"]


def _alerts(entries) -> list:
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)
    ai.cfg = player_ai.Config()
    out = []
    for n in range(1, len(entries) + 1):
        ai.history = entries[:n]
        out.append(ai._oscillationAlert())
    return out


def test_healAndCollectWithFightsBetweenFire():
    """Victory Road 3F: `heal` walked west, `collect guard spec.` walked back east, a wild fight after each."""
    alerts = _alerts(LOOP)
    assert any(alerts), "no alert in 17 turns of heal and collect"
    assert "`heal`" in next(a for a in alerts if a) and "collect guard spec" in next(a for a in alerts if a)


def test_variedPlayNeverFires():
    assert not any(_alerts(VARIED))


def test_theLoopNudgeWaitsUntilTheModelIsBackInTheOverworld():
    """A fight does not consume the loop: its report is silent, the next field report warns."""
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)
    ai.cfg = player_ai.Config()
    fired = next(n for n, alert in enumerate(_alerts(LOOP), 1) if alert)
    ai.history = LOOP[:fired]
    battle = SimpleNamespace(inBattle=True, destinations=[])
    field = SimpleNamespace(inBattle=False, destinations=[])
    assert ai._repeatAlert(battle) == ""
    assert "switching between" in ai._repeatAlert(field)
