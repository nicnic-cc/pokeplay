"""player_ai.recordLosses and lossBlock: the losses to a trainer, counted from real battle results until a win.

losses.json: every result of the played run that ends a battle with the rival or a leader, in turn order.
Needs no emulator: deploy/test-box.sh run tests/test_losses.py
"""

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA"),
                str(REPO / "harness/battle")]
import player_ai

RESULTS = json.loads((Path(__file__).parent / "losses.json").read_text())
PARTY = [{"level": 49}, {"level": 13}, {"level": 14}]


def _replay(entries) -> dict:
    losses = {}
    for e in entries:
        player_ai.recordLosses(losses, e["result"], e["turn"], PARTY)
    return losses


def test_aWinClearsTheLossAndAnUnbeatenLeaderStays():
    """The rival's loss on 7146 goes with his defeat on 7199. Erika, lost to on 12409 and never beaten, stays."""
    rival = next(i for i, e in enumerate(RESULTS) if "lost against RIVAL" in e["result"])
    assert "RIVAL AAAAAAA" in _replay(RESULTS[:rival + 1])
    losses = _replay(RESULTS)
    assert list(losses) == ["LEADER ERIKA"]
    assert losses["LEADER ERIKA"]["n"] == 1 and losses["LEADER ERIKA"]["turn"] == 12409


def test_eachLossCountsAndTheBlockChanges():
    """Three losses to Erika in a row: the count rises and each block differs from the one before."""
    erika = next(e for e in RESULTS if "lost against LEADER ERIKA" in e["result"])
    losses, blocks = {}, []
    for turn in (100, 200, 300):
        player_ai.recordLosses(losses, erika["result"], turn, PARTY)
        blocks.append(player_ai.lossBlock(losses, PARTY))
    assert losses["LEADER ERIKA"]["n"] == 3 and losses["LEADER ERIKA"]["turn"] == 300
    assert len(set(blocks)) == 3 and all("LEADER ERIKA" in b for b in blocks)


def test_noLossNoBlock():
    assert player_ai.lossBlock({}, PARTY) == ""
