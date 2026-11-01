"""dialog.py: which box words reach the model, in press results and the block after a box closes.

Pure logic on fake observations, no emulator: deploy/test-box.sh run tests/test_dialog.py
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness" / "locationTracking"):
    sys.path.insert(0, str(p))
import dialog
import npcs
from dialog import Conversation

OLD = "GROCER: Apples are half price today."
NEW = "FERRYMAN: The boat leaves at dusk."


class FakeClient:
    def __init__(self, text: str, fieldBox: int = 0):
        self.text, self.fieldBox = text, fieldBox  # fieldBox: the game's field message mode byte, 0 when none is up

    def screen(self) -> dict:
        return {"dialog_text": self.text}

    def peek(self, addr: int, length: int = 16) -> bytes:
        return bytes([self.fieldBox])


def obs(raw: str, box: bool, turn: int = 1):
    """One turn's observation: what gStringVar4 holds and whether the pixel test saw a box."""
    return SimpleNamespace(turn=turn, screen={"dialog_text": raw}, inBattle=False, namingOpen=False,
                           dialogOpen=box, dialogText=raw if box else "",
                           dialogTextLive=False, dialogFresh=False, toldBlock="", noDialogNotice="")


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


def test_the_told_block_says_how_long_ago_the_box_closed():
    """mtmoon_1f_before_miguel: after walking out of the Pokemon Center the nurse's farewell was still "just closed"."""
    talk = Conversation()
    talk.update(obs(OLD, box=False, turn=1))
    talk.heard(FakeClient(NEW, fieldBox=2))
    talk.update(obs(NEW, box=True, turn=1))
    closed = obs(NEW, box=False, turn=2)
    talk.update(closed)
    assert "just closed" in closed.toldBlock
    later = obs(NEW, box=False, turn=4)
    talk.update(later)
    assert NEW in later.toldBlock and "just closed" not in later.toldBlock and "2 turns ago" in later.toldBlock


def test_text_left_from_an_earlier_box_is_not_passed_off_as_this_one():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    assert talk.heard(FakeClient(OLD)) == ""
    talk.update(obs(OLD, box=True))
    assert closeAndRead(talk, OLD) == ""


def test_a_script_holding_the_player_with_no_box_drawn_quotes_nothing(monkeypatch):
    """A trainer walking up runs a script, so the mode byte reads as a box up while the buffer holds the last box."""
    monkeypatch.setattr(dialog, "boxState", lambda _client: "")
    assert Conversation().heard(FakeClient(OLD, fieldBox=2)) == ""


def test_a_fresh_box_with_the_words_of_the_last_one_is_told():
    """Oak repeats his speech in lab_starters.ss0: the buffer held it before his box opened, and it went unquoted."""
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    assert OLD in talk.heard(FakeClient(OLD, fieldBox=2))
    opened = obs(OLD, box=True)
    talk.update(opened)
    assert opened.dialogTextLive  # no "may be older" hedge on words the game just printed
    assert OLD in closeAndRead(talk, OLD)


def test_paging_through_one_message_does_not_repeat_its_words():
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.heard(FakeClient(NEW))
    talk.update(obs(NEW, box=True))
    again, more = talk.heard(FakeClient(NEW)), talk.heard(FakeClient(NEW))
    assert NEW not in again and NEW not in more
    assert again != more  # identical results read as a frozen box, and the model gives up on it


def test_a_box_from_before_a_battle_is_not_told_after_it():
    """A trainer's challenge, then the battle: after a win the report quoted the challenge as just told."""
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.update(obs(NEW, box=True))
    fight = obs(NEW, box=False)
    fight.inBattle = True
    talk.update(fight)
    assert closeAndRead(talk, NEW) == ""
    assert closeAndRead(talk, NEW) == ""


THIRD = "SAILOR: Mind the gulls on the pier."


class FakeActions:
    """Each A or B tap moves the game one step: the buffer's text after it, and whether a box is still drawn."""

    def __init__(self, texts: list, boxes: list, menus: list | None = None):
        self.texts, self.boxes, self.step = texts, boxes, -1
        self.menus = menus or [{"open": False, "choice": None}] * len(texts)
        self.observation = SimpleNamespace(choiceOpen=False)
        self.client = self

    def _menuTap(self, button: str, times: int = 1):
        if button in ("A", "B"):
            self.step += times

    def screen(self) -> dict:
        return {"dialog_text": self.texts[max(self.step, 0)]}

    def screenshot(self):
        return None  # no frame, so dialog reads the menu through _readChoice

    def peek(self, addr: int, length: int = 16) -> bytes:
        return b"\x00"  # no field message mode: only the beforeBox check decides

    def _readChoice(self) -> dict:
        return self.menus[max(self.step, 0)]

    def _readMenu(self):
        return None  # no list menu: these cases test the box and its YES/NO

    def _worldMark(self) -> dict:
        return {"dialog": self.boxes[max(self.step, 0)], "battle": False, "text": "", "ram": (3, 0, 5, 5)}

    def _awaitBox(self, before: dict, after: dict) -> dict:
        return after  # each fake step is already settled

    def fadeEffect(self):
        return None  # no fake step fades to a full screen

    def _gameDeadline(self, seconds: float):
        end = time.monotonic() + seconds  # no emulator, so no frames: wall time stands in  # noqa: TID251
        return lambda: time.monotonic() >= end  # noqa: TID251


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


ASK = "MILLER: Shall I grind your wheat?"
MENU = {"open": True, "choice": "yes"}


def test_a_press_that_brings_up_a_yes_no_menu_says_so():
    """At a live nurse the A that drew her question was told "moved on to part 2", the YES/NO unmentioned."""
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.update(obs(ASK, box=True))
    actions = FakeActions([ASK], [True], [MENU])
    result = talk.press(actions, "A", 1, actions._worldMark())
    assert "moved on" not in result and "YES/NO" in result


def test_a_direction_on_a_yes_no_menu_is_not_reported_as_moving_the_box_on():
    """Upstream's press takes a direction on a seen menu; player_ai._boxEffect must not call it a new page."""
    import player_ai
    talk = Conversation()
    talk.update(obs(OLD, box=False))
    talk.update(obs(ASK, box=True))
    talk.hear(ASK)
    actions = player_ai.Actions.__new__(player_ai.Actions)  # no emulator: only what _boxEffect reads
    vars(actions).update(boxes=talk, client=FakeClient(ASK), _readChoice=lambda: {"open": True, "choice": "no"},
                         nav=SimpleNamespace(_ramPos=lambda: None), met=npcs.Met(), looked=npcs.Looked(), memory=None)
    result = actions._boxEffect()
    assert "moved on" not in result and "NO" in result
