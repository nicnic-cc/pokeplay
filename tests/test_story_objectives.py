"""The walkthrough past Lt. Surge: a party move as a condition (`knows`), and a load mid-game landing on the right
objective once the save holds the S.S. Ticket and HM01.

The load tests run against a test box's emulator: deploy/test-box.sh run tests/test_story_objectives.py
"""

import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import player_ai
from objectives import Context, describeCondition, flagIds, isSatisfied
from run import Runner
from test_screens import SAVE_BLOCK1, load, setFlag

SAVE_BLOCK2, SECURITY_KEY = 0x0300500C, 0x0F20  # gSaveBlock2Ptr, SaveBlock2.encryptionKey
TMS_HMS, TMS_HMS_SLOTS = 0x0464, 58  # SaveBlock1.bagPocket_TMHM: item id and quantity ^ key, two bytes each
HM01 = 339  # ITEM_HM01


def party(*moves):
    return {"party": [{"species": "ODDISH", "moves": [{"name": m} for m in moves]}]}


@pytest.mark.noemu
def test_knows_holds_when_a_party_member_knows_the_move():
    assert isSatisfied({"knows": "CUT"}, Context(party("TACKLE", "CUT")))
    assert isSatisfied({"knows": "cut"}, Context(party("CUT")))
    assert not isSatisfied({"knows": "CUT"}, Context(party("TACKLE")))
    assert not isSatisfied({"knows": ["CUT", "SURF"]}, Context(party("CUT")))
    assert not isSatisfied({"knows": "CUT"}, Context({}))
    assert describeCondition({"knows": "SURF"}) == "a Pokemon in your party knows SURF"


@pytest.mark.noemu
def test_a_misspelled_move_says_so(capsys):
    """A typo in a `knows` would leave its objective undone forever without a word."""
    assert not isSatisfied({"knows": "CUTT"}, Context(party("CUT")))
    assert "CUTT" in capsys.readouterr().out
    assert isSatisfied({"knows": "CUT"}, Context(party("CUT")))
    assert not capsys.readouterr().out


def giveItem(client, item: int):
    """Put one of item in the first free TM case slot (RAM only): the quantity is stored XORed with the save's key."""
    sb1 = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + TMS_HMS
    key = struct.unpack("<I", client.peek(struct.unpack("<I", client.peek(SAVE_BLOCK2, 4))[0] + SECURITY_KEY, 4))[0]
    slots = client.read_range(sb1, 4 * TMS_HMS_SLOTS)
    free = next(i for i in range(TMS_HMS_SLOTS) if struct.unpack_from("<H", slots, 4 * i)[0] == 0)
    client.send(f"POKE|{sb1 + 4 * free:08X}|{struct.pack('<HH', item, 1 ^ key & 0xFFFF).hex()}")


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def landsOn(ai) -> str:
    """The objective a load of the game as it is now catches up to, from a fresh memory."""
    mem = ai.memory
    mem.data.update(trainer_id=ai.client.game_state()["player"]["trainer_id"], objective_index=0)
    mem.save()
    Runner(ai).loaded("test_cerulean_two_badges")
    return ai.book.at(mem.data["objective_index"]).id


def test_a_load_with_the_ticket_lands_on_the_way_to_vermilion(ai):
    load("cerulean_two_badges")
    assert landsOn(ai) == "reach-vermilion"


def test_a_load_with_the_ticket_and_hm01_lands_on_teaching_cut(ai):
    """HM01 in the bag puts the walk south and the S.S. Anne behind the save, and nobody knows Cut yet: Lt. Surge's
    gym is behind a tree, so teaching Cut comes first."""
    load("cerulean_two_badges")
    ticket = flagIds("FLAG_GOT_SS_TICKET")
    assert ticket
    setFlag(ai.client, ticket[0])
    giveItem(ai.client, HM01)
    assert ai.client.game_state()["player"]["badges"] == 2
    assert landsOn(ai) == "teach-cut"
