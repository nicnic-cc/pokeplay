"""harness/dialog.py: which box words reach the model, in press results and the block after a box closes.

Pure logic on fake observations, no emulator: docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_dialog.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
from dialog import Conversation

OLD = "GROCER: Apples are half price today."
NEW = "FERRYMAN: The boat leaves at dusk."


class FakeClient:
    def __init__(self, text: str):
        self.text = text

    def screen(self) -> dict:
        return {"dialog_text": self.text}


def obs(raw: str, box: bool, doubted: bool = False):
    """One turn's observation: what gStringVar4 holds and whether the pixel test saw a box."""
    return SimpleNamespace(screen={"dialog_text": raw}, inBattle=False, namingOpen=False,
                           dialogOpen=box, dialogDoubted=doubted, dialogText=raw if box else "",
                           dialogTextLive=False, dialogFresh=False, toldBlock="", noDialogNotice=False)


def closeAndRead(talk: Conversation, raw: str) -> str:
    after = obs(raw, box=False)
    talk.update(after)
    return after.toldBlock


def test_a_new_conversation_is_told_after_it_closes():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    assert NEW in talk.heard(FakeClient(NEW))
    talk.update(obs(NEW, box=True))
    assert NEW in closeAndRead(talk, NEW)


def test_text_left_from_an_earlier_box_is_not_passed_off_as_this_one():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    assert talk.heard(FakeClient(OLD)) == ""
    talk.update(obs(OLD, box=True))
    assert closeAndRead(talk, OLD) == ""


def test_paging_through_one_message_does_not_repeat_its_words():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.heard(FakeClient(NEW))
    talk.update(obs(NEW, box=True))
    again, more = talk.heard(FakeClient(NEW)), talk.heard(FakeClient(NEW))
    assert NEW not in again and NEW not in more
    assert again != more  # identical results read as a frozen box, and the model gives up on it


def test_a_box_the_harness_stopped_believing_is_not_told():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.update(obs(NEW, box=True))
    talk.update(obs(NEW, box=True, doubted=True))
    assert closeAndRead(talk, NEW) == ""


THIRD = "SAILOR: Mind the gulls on the pier."


class FakeActions:
    """Each A or B tap moves the game one step: the buffer's text after it, and whether a box is still drawn."""

    def __init__(self, texts: list, boxes: list):
        self.texts, self.boxes, self.step = texts, boxes, -1
        self.observation = SimpleNamespace(choiceOpen=False)
        self.client = self

    def _menuTap(self, button: str, times: int = 1):
        if button in ("A", "B"):
            self.step += times

    def screen(self) -> dict:
        return {"dialog_text": self.texts[max(self.step, 0)]}

    def _worldMark(self) -> dict:
        return {"dialog": self.boxes[max(self.step, 0)], "battle": False, "text": "", "ram": (3, 0, 5, 5)}


def openBox() -> Conversation:
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.update(obs(NEW, box=True))
    return talk


def test_mashing_a_keeps_every_box_it_went_through():
    talk = openBox()
    actions = FakeActions([NEW, THIRD, THIRD, OLD + "!"], [True, True, True, False])
    result = talk.press(actions, "A", 4, actions._worldMark())
    assert THIRD in result and OLD + "!" in result
    told = closeAndRead(talk, OLD + "!")
    assert NEW in told and THIRD in told


def test_a_direction_during_a_box_is_not_reported_as_moving_it_on():
    talk = openBox()
    actions = FakeActions([NEW], [True])
    result = talk.press(actions, "UP", 3, actions._worldMark())
    assert "moved on" not in result and NEW not in result
