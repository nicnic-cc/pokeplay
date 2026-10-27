"""switch with two identical party members (two un-nicknamed RATTATA Lv5), one of them out: the other is not refused.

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
    def peek(self, addr, n):
        return bytes(n)  # gBattlerPartyIndexes[0]: party slot 0 (the first RATTATA) is out

    def screen(self):
        raise Reached


def rattata(level=5, hp=20):
    return {"species": "RATTATA", "nickname": "RATTATA", "level": level, "hp": hp}


def switchWith(party, args):
    a = player_ai.Actions.__new__(player_ai.Actions)
    a.client = Client()
    a.observation = SimpleNamespace(inBattle=True, state={"party": party})
    a.switch(args)


def test_switch_to_the_twin_that_is_not_out_is_not_refused():
    with pytest.raises(Reached):
        switchWith([rattata(), rattata()], ["2"])


def test_the_one_out_is_refused_by_its_slot():
    with pytest.raises(player_ai.ActionError, match="already out"):
        switchWith([rattata(), rattata()], ["1"])
