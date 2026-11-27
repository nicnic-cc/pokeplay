"""A battle's YES/NO is up only while the battle script waits on a yes/no box, never because a page ends in "?".
Seen at run turn 46901: a trainer's "Oh, see? We lost. Happy now?" was read as a question and the next command refused.
Fake RAM, no emulator: deploy/test-box.sh run tests/test_battle_question.py
"""

import battle_ram
import pytest

SCRIPT = 0x08400000


class Client:
    def __init__(self, opcode):
        self.opcode = opcode

    def peek(self, addr, length=1):
        if addr == battle_ram.BATTLE_SCRIPT_AT:
            return SCRIPT.to_bytes(4, "little")
        if addr == SCRIPT:
            return bytes([self.opcode])
        return bytes(length)  # the printer is idle, the cursor on YES

    def screen(self):
        return {}


@pytest.mark.parametrize("opcode, open_", [
    (0x10, False),  # printstring: a trainer's line that only ends in "?"
    (battle_ram.YESNOBOX, True),
    (0x5A, True),  # yesnoboxlearnmove: "Make it forget another move?"
    (0x5B, True),  # yesnoboxstoplearningmove
])
def test_a_page_ending_in_a_question_mark_asks_only_at_a_yes_no_box(monkeypatch, opcode, open_):
    monkeypatch.setattr(battle_ram, "battleMenu", lambda callback2: "")
    monkeypatch.setattr(battle_ram, "battlePages", lambda client: (["LIL: Oh, see? We lost. Happy now?"], 0))
    assert battle_ram.battleChoice(Client(opcode))["open"] is open_
