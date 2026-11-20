"""switch with two identical party members (two un-nicknamed RATTATA Lv5), one of them out: the other is not refused.
And with two members sharing a nickname, one of them fainted: the nickname alone sends out the other.

Needs no emulator: Actions is built without __init__, and its client raises at the first screen read, which is
past the refusal. deploy/test-box.sh run tests/test_switch_twins.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA"),
                str(REPO / "harness/battle")]
import player_ai


class Reached(Exception):
    pass


class Client:
    def __init__(self, out):
        self.out = out  # gBattlerPartyIndexes[0]: party slot 0 (the first RATTATA) is out by default

    def peek(self, addr, n):
        return self.out.to_bytes(n, "little")

    def screen(self):
        raise Reached


def rattata(level=5, hp=20):
    return {"species": "RATTATA", "nickname": "RATTATA", "level": level, "hp": hp}


def switchWith(party, args, out=0):
    a = player_ai.Actions.__new__(player_ai.Actions)
    a.client = Client(out)
    a.observation = SimpleNamespace(inBattle=True, state={"party": party})
    a.switch(args)


def test_switch_to_the_twin_that_is_not_out_is_not_refused():
    with pytest.raises(Reached):
        switchWith([rattata(), rattata()], ["2"])


def test_the_one_out_is_refused_by_its_slot():
    with pytest.raises(player_ai.ActionError, match="already out"):
        switchWith([rattata(), rattata()], ["1"])


def test_a_shared_nickname_skips_the_fainted_one():
    # The Lance fight of 2026-11-20: `switch NOODLE` hit the fainted VENUSAUR 20 times in a row.
    party = [{"species": "VENUSAUR", "nickname": "NOODLE", "level": 100, "hp": 0},
             {"species": "NIDORINO", "nickname": "NIBBLE", "level": 36, "hp": 50},
             {"species": "ZUBAT", "nickname": "NOODLE", "level": 21, "hp": 40}]
    with pytest.raises(Reached):
        switchWith(party, ["NOODLE"], out=1)
