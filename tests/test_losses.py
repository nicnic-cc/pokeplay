"""player_ai.recordLosses and lossBlock: the losses to a trainer, counted from real battle results until a win.

losses.json: every result of the played run that ends a battle with the rival or a leader, in turn order.
Needs no emulator: deploy/test-box.sh run tests/test_losses.py
"""

import json
import re
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA"),
                str(REPO / "harness/battle")]
import heal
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


def _partyFromReport(lines) -> list:
    """The report's YOUR PARTY lines as the game_state party: nickname, species, hp, max_hp, moves."""
    party = []
    for line in lines:
        if m := re.match(r"\s+\d+\. (.+) \((.+)\) Lv\d+\s+HP (\d+)/(\d+)", line):
            party.append({"nickname": m[1], "species": m[2], "species_id": m[2], "hp": int(m[3]), "max_hp": int(m[4])})
        elif m := re.match(r"\s+moves: (.+)", line):
            party[-1]["moves"] = [{"name": n, "pp": int(pp)} for n, pp in re.findall(r"([A-Z' -]+)\((\d+)pp\)", m[1])]
    return party


def _grunt():
    """The loss at 13279, the fight's start party as the report at 13249 showed it, and the watcher's PP maxima."""
    entry = next(e for e in RESULTS if e["turn"] == 13279)
    party = _partyFromReport(entry["start_party"])
    watcher = heal.PPWatcher()
    for name, full in entry["start_full_pp"].items():
        watcher.observe([{**party[0], "moves": [{"name": name, "pp": full}]}])
    return entry, player_ai.partyAtStart(party, watcher)


def test_aLossStoresHpAndPpFromTheFightsStartAndTheBlockStatesThem():
    """Venusaur went in on 10/156 HP with Razor Leaf on 2 of 25 PP. Moves above half their PP are left out."""
    entry, start = _grunt()
    losses = {}
    player_ai.recordLosses(losses, entry["result"], entry["turn"], PARTY, start)
    assert losses["TEAM ROCKET GRUNT"]["start"] == start
    assert start[0] == {"name": "NOODLE (VENUSAUR)", "hp": 10, "max_hp": 156, "low": [["RAZOR LEAF", 2, 25]]}
    assert start[2] == {"name": "SANDSHREW", "hp": 41, "max_hp": 41, "low": []}
    block = player_ai.lossBlock(losses, PARTY)
    print(block)
    assert ("When that fight began, NOODLE (VENUSAUR): 10/156 HP, RAZOR LEAF 2/25 PP. NOODLE (ZUBAT): 17/39 HP. "
            "SANDSHREW: 41/41 HP.") in block


def test_aMoveOutOfPpIsStatedWithoutAKnownMaximum():
    party = [{"nickname": "X", "species": "X", "species_id": 1, "hp": 5, "max_hp": 9,
              "moves": [{"name": "TACKLE", "pp": 0}, {"name": "GROWL", "pp": 3}]}]
    assert player_ai.partyAtStart(party, heal.PPWatcher())[0]["low"] == [["TACKLE", 0, 0]]


def test_aRecordKeptFromBeforeHpAndPpWasStoredStillRenders():
    """The memory file survives a restart, so an old loss has no start. Its block just has no HP and PP sentence."""
    old = {"LEADER ERIKA": {"n": 1, "turn": 12409, "levels": [49, 13, 14]}}
    block = player_ai.lossBlock(old, PARTY)
    assert "You lost to LEADER ERIKA on turn 12409." in block and "When that fight began" not in block


def test_aLaterLossWithoutAStartDropsTheOlderOne():
    entry, start = _grunt()
    losses = {}
    player_ai.recordLosses(losses, entry["result"], entry["turn"], PARTY, start)
    player_ai.recordLosses(losses, entry["result"], 14000, PARTY)
    assert losses["TEAM ROCKET GRUNT"]["n"] == 2 and "start" not in losses["TEAM ROCKET GRUNT"]
