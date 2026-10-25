"""Make the model read text boxes instead of only clearing them.

Upstream reports a box as an obstacle ("press A until it is gone") and forgets the words once it closes.
Actions keeps the words through this module: in each press result, and in a block after the conversation ends.
"""

import struct
import time

import menus
import numpy as np
from screen_state import BOX_BOTTOM, BOX_LEFT, BOX_RIGHT, BOX_TOP, _load, yesNoMenu

READ_IT = ("  Boxes often say where to go or what to do next. Read what it says: "
           "it can change your plan.")

PRESS_CAP = 200   # characters of the box in one press result
TOLD_CAP = 400    # characters of the whole conversation in the block
TOLD_TURNS = 5    # overworld reports that show the block
SETTLE_CAP = 2.0  # seconds a page may take to print; the nurse's YES/NO draws ~1 s after the A
BUSY_CAP = 5.0    # seconds an unchanged box may hide the game at work; the nurse's heal takes ~3.4 s
ARROW = 24        # right-hand columns of the box the bobbing ▼ moves in
FIELD_BOX = 0x03000EB1  # 0 unless a field message box is up; set with the box's text in gStringVar4
PRINTER_IDLE = 0x02020034 + 0x1B  # sTextPrinters[0].active: 0 once the box's text has printed with no wait for A
MENU_WAIT = 0.5   # seconds a printed box may take to draw its menu; the PC's comes ~0.3 s after its text
SAYS = "a text box is up and says: "
SAID = " - the box said: "  # a press that read new pages
MENU_UP = (" - a menu is up: {menu}. `pick <line>` picks a line by its words or number; up and down move the cursor, "
           "A picks the line it is on")
YES_NO = " - a YES/NO menu is up{cursor}: answer it with `yes` or `no`"
MOVED_ON = (" - the box moved on to part {part} of the same long message (its text is in the report). "
            "If the report shows a YES/NO question, answer it with `yes` or `no`; otherwise keep reading with A")
BUSY = " - the box has not changed yet; the game is busy behind it, press A again"


def flat(text: str, cap: int) -> str:
    out = " ".join((text or "").split())
    return out if len(out) <= cap else out[:cap - 3] + "..."


def drawn(client) -> str:
    """The words drawn in the message box (menus.boxText), "" when unread."""
    try:
        return menus.boxText(client)
    except (RuntimeError, OSError, ValueError, struct.error):
        return ""


def words(client, stored: str) -> str:
    """The box's words. gStringVar4 (stored) holds every page of a message, so it stands while the drawn page is
    part of it; a menu's help is printed straight from the ROM, so then the drawn words are the box's."""
    now = drawn(client)
    return now if now and " ".join(now.split()) not in " ".join((stored or "").split()) else stored


def menuLine(actions) -> str:
    """A press that leaves a menu up: the box waits on an answer, so its page did not move on."""
    awaitMenu(actions)
    menu = actions._readChoice()
    if not menu.get("open"):
        return listMenu(actions)
    return YES_NO.format(cursor=f", the cursor is on {menu['choice'].upper()}" if menu.get("choice") else "")


def listMenu(actions) -> str:
    """A press that leaves a list menu up (the PC's, START, a shop's): its lines and where the cursor is now."""
    menu = actions._readMenu()
    return MENU_UP.format(menu=menus.describe(menu)) if menu else ""


def awaitMenu(actions) -> None:
    """Wait up to MENU_WAIT for a menu the game draws after a box's text (the PC's own): a box that waits for A,
    or no box, has none coming."""
    end = time.monotonic() + MENU_WAIT
    while time.monotonic() < end:
        try:
            idle = actions.client.peek(PRINTER_IDLE, 1)[0] == 0
        except (RuntimeError, OSError, ValueError, IndexError):
            return
        if not idle or not Conversation.fieldByte(actions.client) or actions._readMenu() or actions._readChoice()["open"]:
            return
        time.sleep(0.05)


def ink(frame) -> int:
    """Pixels in the box that are not its white: letters add ink, the bobbing ▼ only moves it."""
    box = frame[BOX_TOP:BOX_BOTTOM, BOX_LEFT:BOX_RIGHT].reshape(-1, 3).astype(np.int32)
    codes = (box[:, 0] << 16) | (box[:, 1] << 8) | box[:, 2]
    return int(codes.size - np.bincount(np.unique(codes, return_inverse=True)[1]).max())


def boxCrop(client):
    """The box's pixels without the ▼, or None with no frame: an A that turned a page changes them."""
    try:
        return _load(client.screenshot())[BOX_TOP:BOX_BOTTOM, BOX_LEFT:BOX_RIGHT - ARROW].copy()
    except (RuntimeError, OSError, ValueError, TypeError):
        return None


def awaitChange(client, crop, wasUp) -> None:
    """Wait while the box looks as it did before the A: the game is at work behind it (the nurse's heal) or closing it."""
    end = time.monotonic() + BUSY_CAP
    while time.monotonic() < end:
        now = boxCrop(client)
        if now is None or not np.array_equal(now, crop) or (wasUp and Conversation.fieldByte(client) == 0):
            return
        time.sleep(0.1)


def menuAfterPrint(actions) -> bool:
    """Wait for the page to finish printing; True if a YES/NO opened at its end, so the next A would answer it."""
    last, still, end = None, 0, time.monotonic() + SETTLE_CAP
    while time.monotonic() < end and still < 2:
        try:
            frame = _load(actions.client.screenshot())
        except (RuntimeError, OSError, ValueError):
            frame = None
        if frame is None:
            break  # no frame to watch the printing on: take the menu reading as it stands
        if yesNoMenu(frame)["open"]:
            return True
        now = ink(frame)
        still, last = (still + 1 if now == last else 0), now
    return actions._readChoice()["open"]


class Conversation:
    """The pages said while one box run is open, and the block that shows them once it closes."""

    def __init__(self):
        self.reset()

    def reset(self):
        """Forget everything; a load puts the game at a moment these pages do not belong to."""
        self.pages, self.told, self.left = [], [], 0
        self.running, self.lastRaw, self.doubted = False, None, False
        self.beforeBox = self.lastHeard = None
        self.part = 1

    def add(self, text: str):
        text = " ".join((text or "").split())
        if text and text not in self.pages:
            self.pages.append(text)

    @staticmethod
    def read(client) -> str:
        try:
            return words(client, client.screen().get("dialog_text") or "")
        except (RuntimeError, OSError, ValueError):  # MGBAError is a RuntimeError; a refused read must not fail the press
            return ""

    @staticmethod
    def fieldByte(client):
        try:
            return client.peek(FIELD_BOX, 1)[0]
        except (RuntimeError, OSError, ValueError, IndexError):
            return None

    @classmethod
    def fieldBox(cls, client) -> bool:
        return bool(cls.fieldByte(client))  # unknown is False: the beforeBox check alone decides, as before

    def hear(self, text: str, live: bool = False) -> str:
        """Note a page; "new" for words not seen yet, "same" for the next page of one long message, "" for none.

        live: the game says a field message box is up, so the buffer is its text even if it equals the old one."""
        if not text.strip() or (text == self.beforeBox and not live):
            return ""  # what the buffer held before this box opened: an earlier box's words
        if text == self.lastHeard:
            self.part += 1
            return "same"
        self.lastHeard, self.part = text, 1
        self.add(text)
        return "new"

    def heard(self, client) -> str:
        """The press result when a press opened a box: what it says. "" if the game cannot say, so upstream's answer stands."""
        text = self.read(client)
        kind = self.hear(text, self.fieldBox(client))
        if kind == "same":
            return MOVED_ON.format(part=self.part)
        return f' - {SAYS}"{flat(text, PRESS_CAP)}"' if kind else ""

    def press(self, actions, button: str, times: int, before):
        """A press while a box is already up: tap A/B one at a time so no page is skipped unread.

        None leaves the press to upstream: no box, a battle, or a yes/no menu (where up and down move the cursor).
        """
        obs = actions.observation
        if before is None or not before["dialog"] or before["battle"] or (obs is not None and obs.choiceOpen):
            return None
        if button not in ("A", "B"):
            actions._menuTap(button, times)
            return (f"pressed {button}" + (f" x{times}" if times > 1 else "") + (menuLine(actions) or
                    f" - a plain text box ignores {button}; if the screenshot shows a menu, it moved the cursor"))
        said, kind, taps, after = [], "", 0, before
        client, gone = actions.client, False
        for _ in range(times):
            crop, wasUp = boxCrop(client), self.fieldByte(client)
            actions._menuTap(button, 1)
            taps += 1
            if (opened := actions.fadeEffect()) is not None:
                return f"pressed {button}" + (f" x{taps}" if taps > 1 else "") + opened
            after = actions._worldMark()
            if after is not None:
                after = actions._awaitBox(before, after)  # a box that closes and reopens is still talking
            text = self.read(client)
            if text == self.lastHeard and crop is not None:
                awaitChange(client, crop, wasUp)
                text = self.read(client)
            if wasUp and self.fieldByte(client) == 0:
                # the game took the box down while its picture fades: the buffer holds the old words, or a menu
                # line drawn through it (the PC's "<player>'s PC"); a new box sets both in one frame
                gone = True
                break
            kind = self.hear(text, self.fieldBox(client))  # after the wait: a reopened box's words
            if kind == "new":
                said.append(self.lastHeard)
            if after is None or not after["dialog"] or after["battle"] or menuAfterPrint(actions):
                break
        out = f"pressed {button}" + (f" x{taps}" if taps > 1 else "")
        if said:
            out += SAID + " / ".join(
                f'"{flat(t, PRESS_CAP // len(said))}"' for t in said)
        if after is not None and after["battle"]:
            return out + " - a battle started"
        if gone or (after is not None and not after["dialog"]):
            return out + " - the text box is gone; you can walk again"
        if kind == "same" and not said and np.array_equal(boxCrop(client), crop):
            return out + BUSY
        return out + (menuLine(actions) or
                      (MOVED_ON.format(part=self.part) if kind == "same" and not said else " - the box is still up"))

    def update(self, obs):
        """Called once per observation, after every override: mark a changed text, collect pages, close a run."""
        raw = (obs.screen or {}).get("dialog_text") or ""
        fresh = self.lastRaw is not None and raw != self.lastRaw
        self.lastRaw = raw
        obs.toldBlock = ""
        if obs.inBattle:
            # A box up as a battle starts is a trainer's challenge, and a battle outdates any told block: shown after
            # it, either reads as what the battle came to. The battle's own words reach the model in battle reports.
            self.pages, self.told, self.left, self.running = [], [], 0, False
            self.doubted, self.lastHeard, self.part, self.beforeBox = False, None, 1, raw
            return
        if obs.namingOpen:
            return  # not a conversation, and neither ends one
        if obs.dialogDoubted:
            self.doubted = True  # most likely scenery, so its "words" are an earlier box's
            return
        # A real box has gStringVar4 text; dialogTextLive marks a battle message, read live (harness words go to NOTE).
        real = obs.dialogOpen and bool(obs.dialogText) and not obs.dialogTextLive
        if real:
            if fresh or obs.dialogText == self.lastHeard or obs.dialogText != raw:
                # changed, heard or read off the box itself (not gStringVar4): current, so upstream's hedge stays off
                obs.dialogTextLive = True
            if obs.dialogText != self.beforeBox:
                self.add(obs.dialogText)
            self.running = True
            return
        if self.running:
            self.running = False
            if self.pages and not self.doubted:
                self.told, self.left = self.pages, TOLD_TURNS
            # The model closed a box with A: "you pressed A and nothing answered" is wrong about that.
            obs.noDialogNotice = False
        self.pages, self.doubted, self.lastHeard, self.part = [], False, None, 1
        if not obs.dialogOpen:
            self.beforeBox = raw
        if obs.dialogOpen or not self.told or self.left <= 0:
            return
        self.left -= 1
        obs.toldBlock = toldBlock(self.told)


def toldBlock(pages: list) -> str:
    """The pages, oldest first, newest kept whole when the cap bites."""
    kept, size = [], 0
    for page in reversed(pages):
        page = flat(page, TOLD_CAP)
        if kept and size + len(page) > TOLD_CAP:
            kept.append("...")
            break
        kept.append(page)
        size += len(page) + 3
    text = " / ".join(reversed(kept))
    return "\n".join(["WHAT YOU WERE JUST TOLD  (in the text box you just closed)",
                      f'  "{text}"',
                      "  Use it: it may change where you go or what you do next."])
