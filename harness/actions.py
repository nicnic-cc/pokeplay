"""The tool surface: Actions runs one parsed command against the game and says what happened, plus its timings."""

from __future__ import annotations

import contextlib
import re
import struct
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

HERE = Path(__file__).resolve().parent
for _p in (HERE / "mGBA", HERE / "battle", HERE / "locationTracking"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import addresses
import dialog
import evolve
import follow
import game
import gametime
import menus
import notes
import npcs
import offmap
import rommaps
import teach as teaching
import tiles
from battle_ram import (
    ACTION_BAG,
    ACTION_FIGHT,
    ACTION_NAMES,
    ACTION_POKEMON,
    ACTION_RUN,
    BAG_POCKETS,
    BATTLE_CURSORS,
    BATTLE_MOVED,
    BATTLE_SAID,
    BATTLER_STATUS2,
    EFFECT_PP_ONE,
    FIELD_SCREENS,
    NOTHING_USED,
    PARTY_SCREEN,
    PAUSE_UNTIL_PRESS,
    SAFARI_ACTIONS,
    SAFARI_NO_TRAINING,
    SEND_OUT_HINT,
    UNSPENT_ITEMS,
    battleChoice,
    battleMenu,
    battleOrder,
    changeOffer,
    choiceTaken,
    choosingTarget,
    fieldSlots,
    itemUseLine,
    medicineNeed,
    medicineTargets,
    ownedSpecies,
    partyMenuLine,
    partySubmenu,
    ppMoves,
    ppTargets,
    ramBox,
    readItemEffects,
    readItemHeals,
    seenSpecies,
    sendOutMenu,
    slotOut,
    targetCursor,
    yesNoWaiting,
)
from commands import (
    COMMANDS,
    CONTEXT_REFUSALS,
    DIR_ALIASES,
    DIRECTIONS,
    ActionError,
    _isPlaceholder,
)
from doubles import TARGET_SELECTED, moveTarget
from gametime import FPS
from matching import (
    LOOSE_MATCH,
    _bestMatch,
    _bySteps,
    _fromPlayer,
    _menuWords,
    _norm,
    _pickNear,
    _sharingAWord,
    _tokens,
    friendlyMapName,
    splitAim,
)
from matchup import (
    assess,
    bagCures,
    bagHeals,
    trainerHeals,
    waysToReady,
)
from matchup import (
    describe as describeReadiness,
)
from mgba_client import BUTTONS, MGBAClient, MGBAError
from move_learn import (
    BATTLE_TEXT,
    BATTLE_TEXT_LEN,
    CURSOR_ROWS,
    PAGE_BREAK,
    SUMMARY_CALLBACK,
    TEXT_PRINTER_CHAR,
    MoveBook,
    battlePages,
    battlePagesAt,
    battleText,
    battleTextAt,
    readCursor,
)
from move_learn import TEXT_END as BATTLE_TEXT_END
from naming_screen import Keyboard, NamingError
from navigator import Navigator
from observation import (
    EXIT_CATEGORY,
    FIELD_MENUS,
    Observation,
)
from pathfinder import WALK_THROUGH_OBJECT_CATEGORIES
from pursuit import TRAIN_FIGHTS

if TYPE_CHECKING:
    from player_ai import Config


def _rom() -> bytes:
    """The ROM game.py decodes names with; empty before rommaps has it, which only loses names."""
    return rommaps.rom()


# Every wait below is in game seconds (gametime).

# Raw taps into a menu need a beat to land: the tap returns when its frames
# elapse, but the menu redraws a few frames later, and a second tap fired into
# that window is eaten. Walking doesn't need this (navigator verifies each step
# against RAM), menus do.
MENU_TAP_FRAMES = 4  # well under MENU_TAP_DELAY: a same-key tap sent inside a hold is lost
MENU_TAP_DELAY = 0.15
# A box can draw well after MENU_TAP_DELAY (a speech that closes and reopens,
# a warp's first line); the longest prints in about this long at Fast text.
BOX_WAIT = 1.4
BAG_FADE = 1.0  # the bag, and its party list after USE, fade in: a tap before that is dropped
BATTLE_FADE = 1.5  # past BAG_FADE: the last page's A fades the battle out, in_battle set ~1.9 s more
# B out of the bag or party menu: the battle screen's callback2 is back ~0.8 s later, and a tap
# lands only 0.3-0.4 s after that, while the "What will" prompt already shows (LeafGreen v1.1).
BATTLE_RESHOW = 0.6
# After a command, the battle's messages that move on by themselves (the foe's move, its effect) print while the
# model thinks: the watch quotes them until the battle waits for input. The cap is game seconds, past a whole turn
# (one move and its effect: ~8 s). The move menu's buffer stays up ~1 s after A on a move before "used" prints, so
# reached by the command it counts as open only once it holds this long (LeafGreen v1.1).
BATTLE_WATCH = 20.0
MOVE_MENU_QUIET = 2.0
# The harness presses A itself on a battle page that only waits for A, and quotes it. After an A it waits this long
# for a different page or the battle's end: the last page's A fades the battle out for 1.3-1.7 s while every reader
# still says "same page, waits for A", and an A then lands on the map. Only the level-up stats window keeps the same
# page past it (LeafGreen v1.1).
PAGE_TURN_WAIT = 2.5
AUTO_A_PRESSES = 12  # per command; past it the page is the model's
NURSE = 64  # her sprite: every object in the ROM drawn with it runs the one healing script (call 0x081A65CC)
BACK_OUT_PRESSES = 4  # B taps a battle command spends: messages, then menus (summary, party menu, back to the action menu)
BAG_SPENT_WAIT = 5.0  # the game takes the item out at once after the last tap (measured 0.05 s): this is only the cap for a miss
BAG_SPENT_POLL = 0.25
BAG_MENU_DELAY = 0.5  # USE / CANCEL opens after the item text redraws
MOVE_LIST_WAIT = 2.0  # cap for an ETHER's move list to open after the Pokemon is picked
EVOLVE_WAIT = 40.0  # game seconds from the stone's A to the bag again: the item animation, the scene and its pages (a guess)
APPLY_WAIT = 12.0  # game seconds from a field move's pick to the map again: the effect and its pages (a guess)
STRUGGLE_TEXT = 1.0  # "<name> has no moves left!" prints before it takes A
TARGET_STEPS = 3  # right presses that visit every other battler in a double's target pick
CHOICE_WAIT = 3.0  # a double's move is taken within this of its last A, the target pick's included (a guess)
# The commands that go somewhere else than the grass: a weak member trained in the lead is put back before them.
LEAVES_TRAINING = ("goto", "talk", "examine", "heal", "catch", "collect", "move")
NO_WILD = "no place with wild Pokemon can be reached from here"
SWITCH_WAIT = 8.0  # the one out is called back and the new one sent out within this

NO_ITEM_NAME = {"an", "the", "nearest", "item", "items", "ball", "balls"}  # `collect` words that name no item in a ball
EDGE_WORDS = {"Up": "above", "Down": "below", "Left": "left of", "Right": "right of"}

YES_NO_LINES = ["YES", "NO"]

# gPaletteFade (pokefirered.sym; its EWRAM matches v1.1's): the top bit of its 8th byte is set from the
# frame a press starts a fade, while callback2 still names the screen the fade leaves.
PALETTE_FADE = 0x02037AB8
MENU_ESCAPE_PRESSES = 8
MENU_CLOSE = 1.5  # B to the map's callback2: ~0.7 s measured, the box's ~0.6 s after its NO
INPUT_QUIET = 0.4  # the PC's menu starts its fade-in ~0.25 s after callback2 reaches the map

# How many taps one command may fire. A model that answers "press a 50" is
# usually confused, and 50 blind A presses in the overworld can sell your
# Pokemon to a trade NPC.
MAX_PRESSES = 8
# The BUY list (pokefirered src/shop.c), measured on LeafGreen v1.1 2026-10-29. sShopData: selectedRow at +0x0C and
# scrollOffset at +0x0E. The shop task's func says which part is up (Task_BuyMenu, the count, the thank-you), its
# data[1] the count and data[5] the item. The functions sit 0x18 below the FireRed symbol file's.
SHOP_DATA, BUY_SCREEN = 0x02039934, "0809ADCD"
BUY_LIST, BUY_COUNT, BUY_THANKS = 0x0809BBA9, 0x0809BD75, 0x0809BF51
BUY_MAX = 99  # the count box stops there
SHOP_EXIT_PRESSES = 8  # B from the count box to the map: the list, the shop menu, "Please come again!"


def _partyCursorTaps(here: int, row: int, count: int) -> tuple[str, int]:
    """The key and taps from the party menu's cursor `here` to party row `row`, `count` mons in the party.

    The single layout is a ring of the rows with Cancel after the last: DOWN from Cancel is row 0 and UP from it the
    last row (UpdatePartySelectionSingleLayout), so Cancel (slotId 7, SLOT_CANCEL) is the one past the last row,
    whatever the party's size. The ring is walked the short way."""
    ring = count + 1
    place = min(count, here)  # 7 is Cancel, 6 is Confirm which only a pick-several menu holds
    down = (row - place) % ring
    return ("DOWN", down) if down <= ring - down else ("UP", ring - down)


def _blockers(nav, fix: dict, state, entry: dict) -> list:
    """RomMaps.blockers from fix to entry: (map, tile, label) of what alone shuts the way."""
    return rommaps.need().blockers(nav.pf, fix["mapName"], tuple(fix["tile"]), entry["map"], tuple(entry["tile"]),
                                   capabilities=nav.inferCapabilities(state),
                                   warpStack=nav.warpStack, interact=entry["interact"])


def blockedWords(nav, fix: dict, state, entry: dict) -> str:
    """"the way is blocked by a fossil at (13, 7)" when only object walls or drawn tiles shut the way from fix to
    entry (RomMaps.blockers), else "". Tiles and other maps included: only the objective's trainer line uses it
    (decided 2026-10-28, user). States the fact only, never what to do about it (decided 2026-10-24)."""
    found = _blockers(nav, fix, state, entry)
    return "the way is blocked by " + " and ".join(
        f"{label} at {tile}" + ("" if m == fix["mapName"] else f" on {friendlyMapName(m)}")
        for m, tile, label in found) if found else ""


def blockedOnScreen(nav, fix: dict, state, entry: dict) -> str:
    """"the way is blocked by a Snorlax" for the blockers inside the screen's box on the player's map, no tiles:
    a player names what they see, and an off-screen one would give the way round away (decided 2026-11-04, user)."""
    x, y = fix["tile"]
    seen = list(dict.fromkeys(
        label for m, (c, r), label in _blockers(nav, fix, state, entry)
        if m == fix["mapName"] and abs(c - x) <= npcs.SEEN_X and -npcs.SEEN_UP <= r - y <= npcs.SEEN_DOWN))
    return "the way is blocked by " + " and ".join(seen) if seen else ""


class Actions:
    """Executes one parsed command against the game.

    Every method returns a short string describing what happened; that string is
    what the model sees next turn, so it is written for the model, not for a log
    file - it says whether the thing worked and what changed.
    """

    # `train <member>` and `train team`: who led before the swap, and the team goal, for a lead put back after the
    # battle the model plays. This process only: a restart mid-training leaves the member in slot 1. Class-level so an
    # Actions built without __init__ (tests/test_stuck.py, no emulator) has them too.
    trainLead: tuple | None = None
    trainTeam: dict | None = None

    def __init__(self, nav: Navigator, cfg: Config, memory=None, roster=None,
                 data=None):
        self.nav = nav
        self.cfg = cfg
        self.client = nav.client
        self.memory = memory        # objectives.Memory, for `note`
        self.moveBook: MoveBook | None = None  # for `teach`; set by PlayerAI once loaded
        self.roster = roster        # matchup.Roster, for `check`
        self.data = data            # damage_calc.GameData, for `check`
        # Set by PlayerAI each turn so battle commands can name real moves.
        self.observation: Observation | None = None
        self.turn = 0               # for stamping notes
        # Written by the walking commands, read by PlayerAI._setPursuit: the
        # name the argument fuzzy-matched to, and the navigator's own verdict on
        # how the walk ended. Both are already computed in here, and guessing
        # either of them back out of the result string would be a second, worse
        # parser for something we already know exactly.
        self.lastTarget = ""
        self.lastStatus = ""
        self.lastRefused: tuple | None = None  # (map, tile, direction) the walk ended refused at, for sameRefusal
        self.itemEffects: dict | None = None  # readItemEffects, on the first bag
        self.itemHeals: dict | None = None  # readItemHeals, on the first readiness
        # And for `forget`: which move was deleted and which arrived, checked
        # next turn against the moves the Pokemon actually has. This is the one
        # action in the harness with no undo, so "it worked" is never asserted
        # on the strength of the taps alone.
        self.lastForget: dict | None = None
        # Battle messages a command waited out or pressed A past before its own taps, for its result: a trainer's
        # defeat line goes by there and was never seen.
        self.battleSaid: list[str] = []
        self.autoPresses = 0  # A taps on battle pages this command
        self.met = npcs.Met()       # who the model has talked to
        self.looked = npcs.Looked(cfg.memoriesPath.parent / "looked.json", self.client)
        self.boxes = dialog.Conversation()  # what boxes said
        self.names = offmap.GivenNames()    # no name given twice
        self.wildFound: set = set()  # (map, capabilities) a place with wild Pokemon was reached from

    # ---- primitives -------------------------------------------------------

    def _gameDeadline(self, seconds: float):
        return gametime.deadline(self.client, seconds)

    def _gameSleep(self, seconds: float):
        gametime.sleep(self.client, seconds)

    def _menuTap(self, button: str, times: int = 1):
        for _ in range(times):
            mark = self._inputMark() if times > 1 else None  # the last too: press reads its result next
            self.client.tap(button.upper(), MENU_TAP_FRAMES)
            self._gameSleep(MENU_TAP_DELAY)
            if mark is not None:
                self._awaitInput(mark)

    def _inputMark(self) -> dict | None:
        """What a tap can start that drops the next one: a new screen, a fade, a box printing, a menu closing."""
        try:
            client = self.client
            windowId = client.peek(menus.MENU + 5, 1)[0]
            return {"screen": game.screen(client).get("callback2"),
                    "fade": bool(client.peek(PALETTE_FADE + 7, 1)[0] & 0x80),
                    "printing": bool(client.peek(dialog.PRINTER_IDLE, 1)[0]),
                    "box": client.peek(dialog.FIELD_BOX, 1)[0],
                    "menu": windowId < menus.WINDOW_COUNT
                    and client.peek(menus.WINDOWS + menus.WINDOW_SIZE * windowId, 1)[0] != 0xFF}
        except (MGBAError, ValueError, IndexError, AttributeError):
            return None

    def _awaitInput(self, before: dict):
        """After a tap of a chain: wait until the screen it brought up takes input.

        The game drops a tap while callback2 moves and the screen fades (the PC's menu fades in after callback2
        reaches the map), and while a box prints; a menu comes up only after its box's text. A tap that closes
        the menu it was on shows nothing else for ~20 frames (the PC's storage box closes without gPaletteFade)."""
        after = self._inputMark()
        try:
            if after is not None and before["menu"] and not after["menu"]:
                expired = self._gameDeadline(MENU_CLOSE)
                while not (after["screen"] != before["screen"] or after["fade"] or after["printing"]
                           or after["menu"] or not after["box"] or expired()):
                    time.sleep(3 / FPS)
                    if (after := self._inputMark()) is None:
                        break
            if after is None:
                return
            moved = after["screen"] != before["screen"] or after["fade"]
            # a box waiting for A keeps the printer set
            printing = after["printing"] and (not before["printing"] or after["box"] != before["box"])
            if not (moved or printing):
                return
            if moved:
                self._settledScreen()
                expired, quiet = self._gameDeadline(MENU_CLOSE + INPUT_QUIET), self._gameDeadline(INPUT_QUIET)
                while not quiet() and not expired():
                    if self.client.peek(PALETTE_FADE + 7, 1)[0] & 0x80:
                        quiet = self._gameDeadline(INPUT_QUIET)
                    time.sleep(3 / FPS)
            expired = self._gameDeadline(BOX_WAIT)
            while self.client.peek(dialog.PRINTER_IDLE, 1)[0] and not expired():
                time.sleep(3 / FPS)
        except (MGBAError, ValueError, IndexError):
            return
        dialog.awaitMenu(self)

    def _resetCursor(self):
        """Park a 2x2 battle cursor on slot 0 (see the note at the top)."""
        self._menuTap("LEFT")
        self._menuTap("UP")

    def _cursorTo(self, slot: int):
        """Walk from slot 0 to `slot` in a 2x2 grid."""
        if slot & 1:
            self._menuTap("RIGHT")
        if slot & 2:
            self._menuTap("DOWN")

    def _chooseAction(self, slot: int):
        self._requireActionMenu()
        self._resetCursor()
        self._cursorTo(slot)
        self._menuTap("A")

    def _requireActionMenu(self):
        """Get "What will X do?" up with nothing over it, or refuse a battle command.

        Taps go wherever the screen is, so wait out a message that moves on by itself, press A through one that
        waits (_turnPage), and back out of a menu with B: told to `press a` or `press b`, the model kept repeating its
        command instead. A question (YES/NO) is refused: A would answer it."""
        if self.client is None:
            return
        backedOut, pressed = False, 0
        # a send-out or a move's animation runs for seconds with no page and no menu up
        moving = self._gameDeadline(BATTLE_WATCH)
        while True:
            expired = self._gameDeadline(BOX_WAIT)
            while True:
                try:
                    menu = battleMenu(game.screen(self.client).get("callback2"))
                    text = battleText(self.client)
                except (MGBAError, ValueError):
                    return  # no witness: tap as before, the next turn's checks say what landed
                if menu == "" and text and not text.startswith(("What will", "TYPE/")):
                    self._heardInBattle(text)
                if menu == "" and text.startswith("What will"):
                    if backedOut:
                        self._gameSleep(BATTLE_RESHOW)
                    return
                if expired():
                    break
                time.sleep(MENU_TAP_DELAY)
            pages, shown = battlePages(self.client)
            if menu == "" and shown is not None and yesNoWaiting(self.client):
                raise ActionError(f'the battle is asking "{pages[shown]}" - answer that first; {NOTHING_USED}')
            if menu == "" and shown is not None and self._messageWaits(shown):
                if not (pages[shown] and self._pagePrinted()) and not moving():
                    continue  # the moment right after a tap, or the page still printing
                if self.autoPresses >= AUTO_A_PRESSES or not pages[shown]:
                    break
                self._turnPage()
                backedOut = True
                continue
            if pressed == BACK_OUT_PRESSES:
                break
            if not (menu or text.startswith("TYPE/")):
                if not moving() and self._inBattle():
                    continue
                break
            if sendOutMenu(self.client, menu):
                raise ActionError(f"the party menu is open over the battle: {SEND_OUT_HINT}")
            self._menuTap("B")
            backedOut, pressed = True, pressed + 1
        if menu:
            raise ActionError(f"the {menu} is still open over the battle after "
                              f"{BACK_OUT_PRESSES} presses of B - look at the "
                              f"screenshot for what holds it")
        if text.startswith("TYPE/"):
            raise ActionError(f"the move menu is still open after "
                              f"{BACK_OUT_PRESSES} presses of B")
        with contextlib.suppress(MGBAError, ValueError):
            if not game.state(self.client, rom=_rom()).get("in_battle"):
                raise ActionError("the battle is over")
        raise ActionError("the battle is still showing a message, not \"What "
                          f"will ... do?\"; {NOTHING_USED} - `press a` moves it on, then try again")

    def _heardInBattle(self, text: str):
        """Keep a battle message for the command's result: not the healthbox (no pages), nor what the report quoted."""
        shown = getattr(self.observation, "battleMessage", "")
        if text not in self.battleSaid and text != shown and battlePages(self.client)[0]:
            self.battleSaid.append(text)

    def _turnPage(self):
        """A on a battle page that waits for A, then wait until a different page shows, a menu, or the battle's end.

        One A per read: a second A sent while the next page is not up yet answers the question that comes next. The
        same page past PAGE_TURN_WAIT is the level-up stats window, which takes another A. A page read empty is the
        moment right after a tap, not a new page."""
        def mark():
            pages, shown = battlePages(self.client)
            return shown, pages[shown] if shown is not None and pages else None
        before = mark()
        self.client.tap("A", MENU_TAP_FRAMES)
        self.autoPresses += 1
        expired = self._gameDeadline(PAGE_TURN_WAIT)
        while not expired():
            time.sleep(MENU_TAP_DELAY)
            try:
                if not game.state(self.client, rom=_rom()).get("in_battle"):
                    return
                if battleMenu(game.screen(self.client).get("callback2")) != "" or battleText(self.client).startswith(
                        ("What will", "TYPE/")):
                    return
                now = mark()
            except (MGBAError, ValueError):
                return
            if now != before and now[1]:
                return

    def _pagePrinted(self) -> bool:
        """The battle page on screen has printed: the printer is just past a page break or at the buffer's end (a last
        page ending in a wait for A, the level-up stats window). An A while it prints only finishes the print, and the
        printer flag stays set on a page waiting for A, so it cannot tell (LeafGreen v1.1)."""
        try:
            raw = self.client.peek(BATTLE_TEXT, BATTLE_TEXT_LEN)
            at = int.from_bytes(self.client.peek(TEXT_PRINTER_CHAR, 4), "little") - BATTLE_TEXT
        except (MGBAError, ValueError):
            return False
        end = raw.find(BATTLE_TEXT_END)
        return 0 < at <= len(raw) and (0 <= end <= at or raw[at - 1] == PAGE_BREAK)

    def _messageWaits(self, shown: int | None) -> bool:
        """A battle message waits for A: its page is up and the script waits on no yes/no box.

        Takes the caller's read of battlePages: a second read could find a page the caller's `shown` does not index."""
        return shown is not None and not yesNoWaiting(self.client)

    def _requireBattle(self):
        obs = self.observation
        if obs is None or not obs.inBattle:
            raise ActionError("that only works in battle")
        return obs

    def _requireNoDialog(self):
        """Refuse to walk while text is on screen, and say why.

        The game would ignore the input anyway; the difference is that a
        refusal explains itself in one turn, where being ignored looks exactly
        like a blocked tile and gets retried until the step budget runs out.
        """
        obs = self.observation
        if obs is not None and obs.namingOpen:
            raise ActionError("a naming keyboard is on screen - answer with "
                              "`name <what to call it>` first")
        if obs is not None and obs.dialogOpen:
            raise ActionError("there is a text box on screen - the game ignores "
                              "movement until it is cleared. Press A to advance "
                              "it first")

    # ---- overworld --------------------------------------------------------

    def press(self, args: list) -> str:
        if not args:
            raise ActionError("press needs a button, e.g. `press a`")
        button = (DIR_ALIASES.get(args[0].lower()) or args[0]).upper()
        if button not in BUTTONS:
            raise ActionError(f"{args[0]!r} is not a button; use one of "
                              f"{', '.join(b.lower() for b in BUTTONS)}")
        times = 1
        if len(args) > 1:
            match = re.search(r"\d+", args[1])
            if match:
                times = max(1, min(MAX_PRESSES, int(match.group())))

        before = self._worldMark()
        if before is not None:
            before["pressed"] = button.title()  # _cursorMoved tells a direction at an edge
        # the black screen after a blackout (offmap.throughScurry) comes before a text box's press
        if (mark := offmap.throughScurry(self, button)) is not None:
            mark["pressed"] = button.title()
            self.nav.facing = None
            return f"pressed {button}" + self._pressEffect(mark)
        if (first := self.boxes.press(self, button, times, before)) is not None:
            self.nav.facing = None
            return first
        self._menuTap(button, times)

        # navigator caches which way we're facing to save a tap per step. A raw
        # tap always ends facing that direction; an A/B press may have been a
        # cutscene that spun us, so drop the cache rather than trust it.
        title = button.title()
        self.nav.facing = title if title in DIRECTIONS else None
        label = f"pressed {button}" + (f" x{times}" if times > 1 else "")
        return label + self._pressEffect(before)

    def _worldMark(self) -> dict | None:
        """The two things a button press can change: where you are, and whether
        there is a box on screen."""
        try:
            mark = game.mark(self.client)
        except (MGBAError, ValueError):
            return None
        callback2 = mark["callback2"]
        dialog = False
        if self.cfg.detectDialog and not mark["in_battle"]:
            try:
                dialog = bool(ramBox(self.client, callback2, False)) or (
                    self.nav.controlsLocked() and callback2 in FIELD_SCREENS)
            except (MGBAError, ValueError):
                dialog = False
        # In a battle the dialog test above is skipped and the map never moves,
        # so every one of the checks in _pressEffect used to come back negative
        # and an A that advanced a battle message was reported as "nothing
        # responded" - the bluntest wrong answer the harness can give, because
        # it tells the model to stop doing the thing that was working. The
        # battle's own message buffer is the witness the other branches have.
        inBattle = mark["in_battle"]
        reading = self._battleReading() if inBattle else None
        menu = battleMenu(mark["callback2"]) if inBattle else None
        return {"battle": inBattle,
                "dialog": dialog,
                # a direction press can turn the player without a step; state dict has no facing
                "facing": None if inBattle else npcs.playerFacing(self.client),
                "menu": menu,
                "cursor": reading["cursor"] if reading else None,
                "text": reading["text"] if reading else "",
                "pages": (reading["pages"], reading["shown"]) if reading else ([], None),
                "ram": mark["ram"]}

    def _pressEffect(self, before: dict | None, after: dict | None = None) -> str:
        """Say what the press actually did.

        Every other command here reports its outcome - `move` says where you
        ended up, `goto` says whether it arrived. `press` used to answer
        "pressed A" whether it had opened a conversation or tapped thin air,
        which is the one case where the model cannot tell the difference for
        itself: a 240x160 screenshot is not enough to be sure a box is there,
        and six lines of "press a -> pressed A" in the history read exactly
        like a long conversation going well. That is how a player ends up
        pressing A at an empty gym floor for twenty turns, each turn more
        convinced by its own record. So report the effect, and be blunt when
        there wasn't one.
        """
        if after is None:
            after = self._worldMark()
        if before is None or after is None:
            return ""
        if said := offmap.pressEffect(before["ram"], after["ram"]):
            return said
        if not before["battle"] and (opened := self.fadeEffect()) is not None:
            return opened
        after = self._awaitBox(before, after)
        if after["battle"] and not before["battle"]:
            return " - a battle started"
        if after["battle"] and before["battle"]:
            if (moved := self._cursorMoved(before, after)) is not None:
                return moved
            # an empty buffer is the game between messages, not a change
            if ((after["menu"] is None and before["menu"]) or not after["text"]
                    or (after["menu"], after["text"]) == (before["menu"], before["text"])):
                after = self._menuSettled(after)
            if not after["battle"]:
                return " - the battle is over"
            screen = PARTY_SCREEN if after["menu"] == "party menu" else None
            if use := itemUseLine(self.client, screen, self._lastState()):
                return f" - {use}"
            if submenu := partySubmenu(self.client, screen):
                return f" - {partyMenuLine(submenu)}"
            if after["menu"]:
                return (f" - the {after['menu']} is open over the battle; "
                        + (SEND_OUT_HINT if sendOutMenu(self.client, after["menu"])
                           else "B backs out of it"))
            if before["menu"] and after["menu"] == "":
                # not quoting the battle text: it is mid-redraw at this point
                return f" - the {before['menu']} closed, back to the battle"
            if after["text"] and after["text"] != before["text"]:
                pages, shown = battlePages(self.client)
                if pages:  # a new message opens on its first page, before the printer reaches it
                    return f' - {BATTLE_MOVED}"{pages[0 if shown is None else shown]}"'
                if after["text"].startswith("TYPE/"):
                    return (f" - the move menu is open; the cursor is on "
                            f"{self._moveName(after)}; A uses it")
            if before.get("pressed") in ("A", "B") and after["text"]:
                # the same text after an A or B (both move battle text): a new page, the fade out after the last one,
                # or a message moving on by itself
                if self._battleEnded(BATTLE_FADE):
                    return " - the battle is over"
                pages, shown = battlePages(self.client)
                if shown is not None and (pages, shown) != before["pages"]:
                    return f' - {BATTLE_MOVED}"{pages[shown]}"'
            return " - the battle is saying the same thing it was"
        if before["battle"] and not after["battle"]:
            return " - the battle is over"
        if after["dialog"]:
            return self._boxEffect()
        if before["dialog"]:
            return " - the text box is gone; you can walk again"
        if (menu := self._menuEffect()) is not None:
            return menu
        if after["ram"] != before["ram"]:
            return " - you moved"
        button = before.get("pressed", "A")
        if before.get("facing") != (facing := after.get("facing")) and facing:
            return f"{TURNED}{facing.lower()} without a step; A now checks what is in front of you"
        if button == "A":
            return (" - nothing responded. There is no text box on screen and "
                    "nothing in front of you to talk to. Pressing A again will do "
                    "the same nothing; walk somewhere else instead")
        return (f" - nothing responded. There is no text box on screen and {button} "
                f"changed nothing. Pressing {button} again will do the same nothing; "
                "walk somewhere else instead")

    def fadeEffect(self) -> str | None:
        """A press that fades to a full screen over the map: what _menuEffect says once callback2 has moved
        to an id outside FIELD_SCREENS. None without a fade, or when it ends on the map or where it began,
        so the press is read as usual."""
        try:
            if self.client is None or not self.client.peek(PALETTE_FADE + 7, 1)[0] & 0x80:
                return None
            start = game.screen(self.client).get("callback2") or ""
            expired = self._gameDeadline(MENU_CLOSE)
            while game.screen(self.client).get("callback2") == start and not expired():
                time.sleep(MENU_TAP_DELAY)
            now = self._settledScreen()
        except (MGBAError, ValueError, IndexError):
            return None
        return self._menuEffect(now) if now and now not in FIELD_SCREENS and now != start else None

    def _settledScreen(self) -> str:
        """callback2 once it names the map or one of FIELD_MENUS, or after MENU_CLOSE: a fade holds other ids."""
        if self.client is None:
            return ""
        expired = self._gameDeadline(MENU_CLOSE)
        while True:
            cb = game.screen(self.client).get("callback2") or ""
            if cb in FIELD_SCREENS or cb in FIELD_MENUS or expired():
                return cb
            time.sleep(MENU_TAP_DELAY)

    def _menuEffect(self, now: str = "") -> str | None:
        """What a press did on or to a full screen over the map; None when it began and ended on the map.
        now: callback2 already settled, to skip a second wait."""
        was = self.observation.menuScreen if self.observation is not None else ""
        now = now or self._settledScreen()
        if now in FIELD_SCREENS:
            if not was:
                return None
            closed = f" - {FIELD_MENUS.get(was, ('the full screen',))[0]} closed"
            return closed + ("; the menu it was opened from is back up" if self._boxUp()
                             else "; you are on the map again")
        if use := itemUseLine(self.client, now, self._lastState()):
            return f" - {use}"
        if submenu := partySubmenu(self.client, now):
            return f" - {partyMenuLine(submenu)}"
        name, leave = FIELD_MENUS.get(now, ("a full screen over the map", "the screenshot shows it"))
        if now == was:
            return f" - still on {name}; the screenshot shows what the press did there. {leave[0].upper()}{leave[1:]}"
        return f" - {name} is open, and you are not on the map until it closes; {leave}"

    def _boxUp(self) -> bool:
        mark = self._worldMark()
        return mark is not None and mark["dialog"]

    def leaveMenu(self, menu: str, turns: int) -> str:
        """The safety net for a full screen left open: B until the map, with no box or menu it was
        opened from (the PC's) still up, at most MENU_ESCAPE_PRESSES."""
        name = FIELD_MENUS.get(menu, ("the full screen",))[0]
        if menu == BUY_SCREEN and self._leaveShop():  # its Bs run through the shop menu and "Please come again!"
            self.nav.facing = None
            return f"{name} had been open {turns} turns, so the harness pressed B out of the shop; you are on the map again"
        for taps in range(1, MENU_ESCAPE_PRESSES + 1):
            mark = self._inputMark()
            self._menuTap("B", 1)
            if mark is not None:
                self._awaitInput(mark)
            if self._settledScreen() in FIELD_SCREENS and not self._boxUp():
                self.nav.facing = None
                return (f"{name} had been open {turns} turns, so the harness pressed B x{taps} "
                        "and closed it; you are on the map again")
        return (f"{name} had been open {turns} turns; the harness pressed B x{MENU_ESCAPE_PRESSES} "
                "and it is still open. Look at the screenshot and press what it asks")

    def _awaitBox(self, before: dict, after: dict) -> dict:
        """Where the press would read "nothing responded" or "the box is gone",
        watch up to BOX_WAIT for a box, a battle or a step before saying so."""
        if (after["battle"] or before["battle"] or after["dialog"]
                or (not before["dialog"] and after["ram"] != before["ram"])):
            return after
        expired = self._gameDeadline(BOX_WAIT)
        while not expired():
            time.sleep(MENU_TAP_DELAY)
            mark = self._worldMark()
            if mark is None:
                return after
            if mark["dialog"] or mark["battle"] or mark["ram"] != after["ram"]:
                return mark
        return after

    def _cursorMoved(self, before: dict, after: dict) -> str | None:
        """Where the action or move cursor landed, or that a direction had
        nowhere to go; neither opens anything, so neither needs the _menuSettled wait."""
        if None in (before["cursor"], after["cursor"]) or after["menu"]:
            return None
        (action, move), (wasAction, wasMove) = after["cursor"], before["cursor"]
        moveName = self._moveName(after)
        if move != wasMove:
            return f" - the cursor is on {moveName} in the move menu; A uses it"
        if action != wasAction and action < len(ACTION_NAMES):
            return f" - the cursor is on {ACTION_NAMES[action]}; A picks it"
        side = EDGE_WORDS.get(before.get("pressed") or "")
        if side is None or after["text"] != before["text"]:
            return None
        # the battle text is the witness for which menu is up: the action prompt, or the move menu's type pane
        if after["text"].startswith("TYPE/"):
            return (f" - there is nothing {side} {moveName}; the cursor is still "
                    f"on {moveName} in the move menu; A uses it")
        if after["text"].startswith("What will") and action < len(ACTION_NAMES):
            name = ACTION_NAMES[action]
            return f" - there is nothing {side} {name}; the cursor is still on {name}; A picks it"
        return None

    def _moveName(self, mark: dict) -> str:
        """The move under the move menu's cursor in mark."""
        move = (mark["cursor"] or (0, 0))[1]
        slots = {i: m for m, i in (self.observation.moveSlots if self.observation else [])}
        return slots.get(move, f"move slot {move + 1}")

    def _menuSettled(self, mark: dict) -> dict:
        """A battle menu opens or closes, the next message prints, or the battle
        ends only after a fade or a print the tap does not wait for, so give each
        that long to change before calling it no change."""
        expired = self._gameDeadline(BAG_FADE)
        while not expired():
            time.sleep(MENU_TAP_DELAY)
            try:
                if not game.state(self.client, rom=_rom()).get("in_battle"):
                    return {**mark, "battle": False}
                menu = battleMenu(game.screen(self.client).get("callback2"))
            except (MGBAError, ValueError):
                return mark
            if menu is not None and menu != mark["menu"]:
                return {**mark, "menu": menu}
            if (text := battleText(self.client)) and text != mark["text"]:
                return {**mark, "text": text}
        return mark

    def _battleEnded(self, wait: float) -> bool:
        """Whether the battle flag drops within wait game seconds."""
        expired = self._gameDeadline(wait)
        while not expired():
            time.sleep(MENU_TAP_DELAY)
            try:
                if not game.state(self.client, rom=_rom()).get("in_battle"):
                    return True
            except (MGBAError, ValueError):
                return False
        return False

    def _boxEffect(self) -> str:
        ram = self.nav._ramPos()
        people = npcs.read(self.client, ram)
        try:  # the lock alone also holds the player for a menu with no box (START)
            boxUp = bool(ramBox(self.client, game.screen(self.client).get("callback2"), False))
        except (MGBAError, ValueError):
            boxUp = False
        self.met.check(self.client, self.memory, people, ram, boxUp)  # who opened it
        if boxUp:
            self.looked.check(self.client, people, follow.signs(ram), ram)
        menu = dialog.menuLine(self)
        if menu and self.boxes.fieldByte(self.client) == 0 and not dialog.drawn(self.client):
            return menu  # a menu with no message box (START): gStringVar4 holds no words of it
        said = self.boxes.heard(self.client)  # the box's words, else the plain line
        if menu:  # a question waits: its page did not move on
            return (said if dialog.SAYS in said else "") + menu
        return said or " - there is a text box on screen now; keep pressing A"

    def move(self, args: list) -> str:
        self._requireNoDialog()
        if not args:
            raise ActionError("move needs a direction, e.g. `move up 3`")
        direction = DIR_ALIASES.get(args[0].lower())
        if direction is None:
            raise ActionError(f"{args[0]!r} is not a direction (up/down/left/right)")
        steps = 1
        if len(args) > 1:
            match = re.search(r"\d+", args[1])
            if match:
                steps = max(1, min(20, int(match.group())))

        walked, outcome = 0, "moved"
        for _ in range(steps):
            outcome = self.nav._step(direction)
            if outcome == "blocked":
                break
            walked += 1

        where = self._whereNow()
        if outcome == "blocked":
            if fix := self.nav.locate():
                self.lastRefused = (fix["mapName"], tuple(fix["tile"]), direction)
            return (f"walked {walked} of {steps} tile(s) {direction}, then "
                    f"{self.nav.blockedBy(direction)}.{self._openFromHere()} {where}")
        return f"walked {walked} tile(s) {direction}. {where}"

    def _openFromHere(self) -> str:
        """tiles.openRuns as a sentence for a refused step's result. People on screen end a run."""
        ram = self.nav._ramPos()
        runs = tiles.openRuns(ram, {p.tile for p in npcs.read(self.nav.client, ram)}) if ram else {}
        if not runs:
            return ""
        open_ = ", ".join(f"{way.lower()} {n}" for way, n in runs.items() if n)
        return f" Open from here: {open_}." if open_ else " Nothing next to you is open."

    def _whereNow(self) -> str:
        fix = self.nav.locate()
        if fix is None:
            return "Location unknown now (battle, dialog or a fade)."
        return f"Now on {fix['mapName']} at tile {tuple(fix['tile'])}."

    def goto(self, args: list) -> str:
        self._requireNoDialog()
        if not args:
            raise ActionError("goto needs a place, e.g. `goto pokemon center`")
        name = " ".join(args)
        obs = self.observation

        # Someone on screen: walk to where they stand now. Near-exact only, so a
        # place's name never walks to a person.
        ram, near = self._onScreen()
        hit = _pickNear(name, [(label, _fromPlayer(p.tile, ram), (p, label)) for p, label, _ in near],
                        cutoff=0.9, needName=True)
        if hit is not None:
            shown, (person, self.lastTarget) = hit
            return follow.talkTo(self, person, shown)

        # The places listed in this turn's prompt come first: matching what the
        # model was actually shown beats matching the full index, where three
        # different maps own a "Pokemon Center".
        # A map's own name is never a typo for another: off the list, a loose guess walked "SS Anne 3F Corridor"
        # to the Deck. Matching stops at whole words, and naming the map you stand on says so.
        named = self._namedMap(name)
        here = obs.fix["mapName"] if obs is not None and obs.fix else None
        if named is not None and here is not None and named == friendlyMapName(here):
            raise ActionError(f"you are already on {named}")
        cutoff = 1.0 if named is not None else LOOSE_MATCH
        destinations = obs.destinations if obs else []
        if named is not None:
            # A map's name means that map: by fewest extra words, "Route 12 Fishing House" beat "Route 12, second
            # north part", and the gate refused `goto Route 12` over a house behind the Snorlax.
            entry = self._mapLine(obs, named)
            if entry is not None and entry.get("category") != EXIT_CATEGORY:
                entry = self._intoMap(obs, named, entry)
            hit = entry and (entry["name"], entry)
        else:
            hit = (_bestMatch(name, _sharingAWord(name, [(e["name"], e) for e in destinations]), cutoff=cutoff)
                   or _bySteps(name, destinations, cutoff))
        if hit is not None:
            label, entry = hit
            if not entry["found"]:
                self.lastTarget, self.lastStatus = label, "no_route"  # a failure for _recordMove, though no step was tried
                raise ActionError(f"{label} is known but not reachable from here "
                                  f"({self._blockedBy(entry) or entry['reason']})")
            self.lastTarget = label
            result = self.nav.goToTile(entry["map"], entry["tile"],
                                       interact=entry["interact"],
                                       label=f"go to {label}",
                                       maxSteps=self.cfg.moveBudget)
            return self._describeRun(result)

        # Asking for something the objective took off the menu. The name is
        # still in the full index, and the fallback below would happily walk
        # there - which is the exact loop the filtering exists to break - so
        # refuse it here, with the reason the objective gave.
        if obs is not None and obs.hiddenPlaces:
            for pattern in obs.hiddenPlaces:
                if _bestMatch(name, [(pattern, pattern)], cutoff=0.75):
                    raise ActionError(
                        obs.hiddenReason or
                        f"{name} is not somewhere to go for this objective")

        # Not on this turn's list: fall back to the landmark / object index, so
        # somewhere the model remembers from earlier still works.
        landmarks = [(k, k) for k in self.nav.pf.getAvailableLandmarks()]
        objects = [(entryName, entryName)
                   for entries in self.nav.pf.objectIndex.values()
                   for (_m, _c, _r, entryName) in entries]
        pool = landmarks + objects
        if named is not None:
            pool = [c for c in pool if _tokens(c[0]) == _tokens(name)]
        hit = _bestMatch(name, _sharingAWord(name, pool), cutoff=cutoff)
        if hit is None and named is not None:
            raise ActionError(f"{named} is out of goto's range from here. goto reaches only the places listed "
                              f"in the report.")
        if hit is None:
            raise ActionError(f"I don't know a place called {name!r}. Pick one of "
                              f"the places listed in the report.")
        self.lastTarget = hit[1]
        result = self.nav.goTo(hit[1], maxSteps=self.cfg.moveBudget)
        if result.get("status") == "no_route" and result.get("steps") == 0:
            blocked = next(filter(None, map(self._blockedBy, self._indexed(hit[1]))), "")
            if blocked:
                result = {**result, "reason": blocked}
        return self._describeRun(result)

    def _namedMap(self, name: str) -> str | None:
        """The map's friendly name when `name` is exactly one, else None."""
        return next((m for m in {friendlyMapName(k) for k in self.nav.pf.connections} if _tokens(m) == _tokens(name)), None)

    def _mapLine(self, obs, named: str) -> dict | None:
        """The entry a map's name goes by: its nearest exit, else its nearest line in the report, else None. Past the
        report's lines the survey holds the whole ROM, and going by those would walk the game for the model."""
        if obs is None:
            return None
        ids = {m for m in self.nav.pf.connections if friendlyMapName(m) == named}
        own = [e for e in obs.destinations if e["map"] in ids and e.get("category") == EXIT_CATEGORY]
        found = [e for e in own if e["found"]]
        if own:
            return min(found, key=lambda e: e["steps"]) if found else own[0]
        if any(_bestMatch(named, [(p, p)], cutoff=0.75) for p in obs.hiddenPlaces):
            return None
        return next((e for e in obs.listed(self.cfg.destinationLimit) if e["map"] in ids), None)

    def hintedBeyond(self, obs, hint: str) -> list:
        """The maps in hint's `goto`s that goto would refuse now. People and things are never refused as out of range,
        so a hint naming one stays unmarked."""
        here = friendlyMapName(obs.fix["mapName"])
        named = [self._namedMap(n) for n in re.findall(r"`goto ([^`]+)`", hint)]
        return list(dict.fromkeys(m for m in named if m and m != here and self._mapLine(obs, m) is None))

    def _intoMap(self, obs, named: str, line: dict) -> dict:
        """line's walk cut at its first tile on the map. A map's name presses A on nobody: the nearest line on a map
        with no exit line is a trainer on over a third of the run's turns."""
        plan = self.nav.pf.planToTile(obs.fix["mapName"], tuple(obs.fix["tile"]), line["map"], line["tile"],
                                      capabilities=self.nav.inferCapabilities(obs.state),
                                      warpStack=self.nav.warpStack, interact=line["interact"])
        tile = next((tuple(step[1:]) for step in plan["path"] or () if step[0] == line["map"]), line["tile"])
        return {**line, "name": named, "tile": tile, "interact": False}

    def _indexed(self, name: str) -> list:
        """Each place nav.goTo(name) plans to (Pathfinder.planToLandmark), as {map, tile, interact} for _blockedBy."""
        pf = self.nav.pf
        if name in pf.landmarks:
            return [{"map": pf.landmarks[name]["map"], "tile": pf.landmarks[name]["tile"], "interact": False}]
        return [{"map": m, "tile": (c, r), "interact": category not in WALK_THROUGH_OBJECT_CATEGORIES}
                for category, entries in pf.objectIndex.items()
                for m, c, r, entryName in entries if entryName.lower() == name.lower()]

    def _blockedBy(self, entry: dict) -> str:
        """blockedOnScreen from where this turn's report stands."""
        obs = self.observation
        if obs is None or obs.fix is None:
            return ""
        return blockedOnScreen(self.nav, obs.fix, obs.state, entry)

    def _onScreen(self) -> tuple[Any, list]:
        """follow.onScreen, each person named as this turn's PEOPLE NEAR YOU names them. ram is None only with no one."""
        fix = self.observation.fix if self.observation is not None else None
        return follow.onScreen(self.nav, lambda people, ram: npcs.names(self.nav, people, ram, fix))

    def talk(self, args: list) -> str:
        """Walk to the nearest person on screen, or the one named, and press A (follow.py)."""
        self._requireNoDialog()
        ram, near = self._onScreen()
        if not near:
            raise ActionError("nobody is on screen to talk to")
        words = " ".join(args)
        if not words or _isPlaceholder("talk", words):
            person, label, _ = near[0]
            shown = label
        else:
            hit = _pickNear(words, [(label, _fromPlayer(p.tile, ram), (p, label)) for p, label, _ in near])
            if hit is None:
                raise ActionError(f"nobody on screen is called {words!r}; on screen: "
                                  + ", ".join(dict.fromkeys(label for _, label, _ in near)))
            shown, (person, label) = hit
        self.lastTarget = label
        return follow.talkTo(self, person, shown)

    def examine(self, args: list) -> str:
        """Walk beside the nearest thing on screen, or the one named, face it and press A (follow.py)."""
        self._requireNoDialog()
        near = follow.things(self.nav, self.looked)
        if not near:
            raise ActionError("nothing on screen to examine")
        thing, words = near[0], " ".join(args)
        shown = thing.label
        if words and not _isPlaceholder("examine", words):
            hit = _pickNear(words, [(t.label, t.offset, t) for t in near])
            if hit is None:
                raise ActionError(f"nothing on screen is called {words!r}; on screen: "
                                  + ", ".join(dict.fromkeys(t.label for t in near)))
            shown, thing = hit
        self.lastTarget = thing.label
        return follow.examine(self, thing, shown)

    def heal(self, args: list) -> str:
        self._requireNoDialog()
        return self._describeRun(self.nav.goHeal(maxSteps=self.cfg.moveBudget))

    def train(self, args: list) -> str:
        self._requireNoDialog()
        if self.observation is not None and self.observation.safari:
            # Fuchsia City is out of goto's range from the rest houses (run turns 17172, 17173): name the way, not a map.
            raise ActionError(f"{SAFARI_NO_TRAINING} To train, leave first: `goto` back through the Safari Zone places "
                              f"to the Safari Zone Entrance. Answer YES if the gate asks to leave early, then `train`")
        if not self.wildReachable():
            raise ActionError(f"{NO_WILD}, so there is nowhere to train until you are out")
        if args and args[0].lower() == "team":
            return self._trainTeam(args[1:])
        self.trainTeam = None
        said = self._leadWith(args) if args else self._restoreLead()
        run = self._describeRun(self.nav.goTrain(maxSteps=self.cfg.moveBudget))
        # a battle is the model's to play: the old lead goes back once it is over (execute)
        if self.lastStatus != "encountered":
            said += self._restoreLead()
        return said + run

    def wildReachable(self, state: dict | None = None) -> bool:
        """Whether `train` has somewhere to walk to. Only a yes is kept: a no from one tile of a map can be a yes
        from another, and a no is cheap, since the search stops inside the small region it is shut in."""
        fix, _ = self.nav.observe()
        if fix is None:
            return True  # in a battle or an unknown map: goTrain says what it finds
        caps = frozenset(self.nav.inferCapabilities(state or self.nav._gameState()))
        if (fix["mapName"], caps) in self.wildFound:
            return True
        if not self.nav.pf.planToTrain(fix["mapName"], tuple(fix["tile"]), capabilities=set(caps),
                                       warpStack=self.nav.warpStack)["found"]:
            return False
        self.wildFound.add((fix["mapName"], caps))
        return True

    def _trainTeam(self, args: list) -> str:
        """Level every member under the level, one at a time: swap the lowest in, walk, and put the old lead back."""
        if len(args) != 1 or not args[0].isdigit() or not 2 <= int(args[0]) <= 100:
            raise ActionError("say the level to train the team to, e.g. `train team 20`")
        level = int(args[0])
        self.lastTarget = f"team {level}"
        plan = self.trainTeam
        if plan is None or plan["level"] != level:
            plan = self.trainTeam = {"level": level, "member": None, "fights": 0}
        said = ""
        if plan["member"] is not None:
            slot = self._find(self._party(), plan["member"])
            mon = self._party()[slot] if slot is not None else {}
            if slot is None or int(mon.get("hp") or 0) <= 0 or int(mon.get("level") or 0) >= level \
                    or plan["fights"] >= TRAIN_FIGHTS:
                said += f"{teaching.label(mon)} is done training. " if mon else ""
                said += self._restoreLead()
                plan["member"], plan["fights"] = None, 0
            else:
                plan["member"] = self._ident(mon)
        party = self._party()
        if plan["member"] is None:
            weak = [(int(m.get("level") or 0), i) for i, m in enumerate(party)
                    if not m.get("is_egg") and int(m.get("hp") or 0) > 0 and int(m.get("level") or 0) < level]
            if not weak:
                self.trainTeam, self.lastStatus = None, "trained"
                return said + f"no Pokemon that can fight is under Lv{level}: the team is trained. "
            plan["member"] = self._ident(party[min(weak)[1]])
        slot = self._find(party, plan["member"])
        if slot is None:
            raise ActionError("the member being trained is not in the party any more: `train team` again")
        said += self._leadSlot(party, slot)
        run = self._describeRun(self.nav.goTrain(maxSteps=self.cfg.moveBudget))
        if self.lastStatus == "encountered":
            plan["fights"] += 1
        elif self.lastStatus in ("no_route", "stuck"):
            # this member cannot be trained from here: a retry would walk the same way
            said += self._restoreLead()
            self.trainTeam = None
        return said + run

    @staticmethod
    def _ident(mon: dict) -> tuple:
        """What names a member across swaps and level-ups: levels only rise, so the level is a floor."""
        return mon.get("species_id"), mon.get("nickname"), int(mon.get("level") or 0)

    @staticmethod
    def _find(party: list, ident: tuple) -> int | None:
        """The slot of the member `ident` names, the nearest level when two share a species and a nickname."""
        same = [(abs(int(m.get("level") or 0) - ident[2]), i) for i, m in enumerate(party)
                if (m.get("species_id"), m.get("nickname")) == ident[:2] and int(m.get("level") or 0) >= ident[2]]
        return min(same)[1] if same else None

    def _party(self) -> list:
        client, obs = self.client, self.observation
        return (game.state(client, rom=_rom()).get("party") if client else None) or (obs.state.get("party") if obs else None) or []

    def _restoreLead(self) -> str:
        """Put the lead from before the training swap back in slot 1, or say why it stays out."""
        if self.trainLead is None:
            return ""
        party = self._party()
        slot = self._find(party, self.trainLead)
        keep, self.trainLead = self.trainLead, None
        if slot is None:
            return ""
        who = teaching.label(party[slot])
        if int(party[slot].get("hp") or 0) <= 0:
            return f"{who} fainted, so it does not go back to slot 1. "
        try:
            return self._leadSlot(party, slot, remember=False)
        except ActionError as exc:
            self.trainLead = keep  # tried again at the next command
            return f"{who} could not be put back in slot 1 ({exc}). "

    def _leadWith(self, args: list) -> str:
        """Put the party member `args` names in slot 1 through the party screen, and say who leads now."""
        client, obs = self.client, self.observation
        party = (obs.state.get("party") if obs else None) or (game.state(client, rom=_rom()).get("party") if client else None) or []
        return self._leadSlot(party, self._partySlot(party, " ".join(args)))

    def _leadSlot(self, party: list, slot: int, remember: bool = True) -> str:
        """Swap party member `slot` with slot 1, noting the old lead for _restoreLead unless one is noted already."""
        client = self.client
        who = teaching.label(party[slot])
        if int(party[slot].get("hp") or 0) <= 0:
            # a fainted lead is replaced by the game at once, so the swap would train somebody else
            raise ActionError(f"{who} has fainted and cannot lead: `heal` or revive it first")
        if slot == 0 or client is None:
            return f"{who} leads. "

        def giveUp(why: str) -> NoReturn:
            teaching._close(self)
            raise ActionError(f"{why}; the party order is unchanged")

        # the START menu's line and SWITCH are picked by their words: field moves above SWITCH shift its row
        menu = self._readMenu()
        if menu is None:
            self._menuTap("START")
        elif "POKéMON" not in menu["lines"]:
            raise ActionError(f"a menu is open: {menus.describe(menu)}. `press b` to close it first")
        if not teaching._pickLine(self, "POKéMON") or not teaching._await(self, PARTY_SCREEN):
            giveUp("the START menu did not open the party")
        cursor = lambda: client.peek(teaching.PARTY_SLOT, 1)[0]
        if not teaching._aim(self, cursor, slot):
            giveUp(f"could not get the party cursor onto number {slot + 1}")
        self._menuTap("A")
        if not teaching._pickLine(self, "SWITCH"):
            giveUp(f"{who} has no SWITCH line in its menu")
        self._gameSleep(teaching.FADE)
        # once SWITCH is picked the moving cursor is gPartyMenu.slotId2, and slotId stays on the picked member
        if not teaching._aim(self, lambda: client.peek(teaching.PARTY_SLOT + 1, 1)[0], 0):
            giveUp("could not get the party cursor onto number 1")
        self._menuTap("A")
        # not the whole entry: the observation's party may be a turn old, and HP or PP can differ since
        same = lambda mon: (mon.get("species_id"), mon.get("nickname"), mon.get("level"))
        expired = self._gameDeadline(SWITCH_WAIT)
        while same((game.state(client, rom=_rom()).get("party") or [{}])[0]) != same(party[slot]):
            if expired():
                giveUp(f"{who} did not move to slot 1")
            self._gameSleep(BAG_SPENT_POLL)
        teaching._close(self)
        if remember and self.trainLead is None:
            self.trainLead = self._ident(party[0])
        return f"{who} leads now, in slot 1. "

    def catch(self, args: list) -> str:
        self._requireNoDialog()
        if not args:
            # The commonest thing a model means by a bare `catch` is "go find me
            # something to fight", which is what `train` is for. Sending it
            # there beats an error: the species it would have had to invent is
            # the whole problem (`catch pokemon` was a real turn).
            raise ActionError("catch needs a species to hunt, e.g. `catch "
                              "pidgey`. If you just want a wild battle to level "
                              "up, use `train` instead - no species needed")
        known = [(s, s) for s in self.nav.species()]
        hit = _bestMatch(" ".join(args), known)
        if hit is None:
            # Only the seen ones: an unseen name would tell the model what the routes hold (decided 2026-10-30, user).
            seen = {_norm(name) for name in seenSpecies(self.client).values()}
            listed = [s for s, _ in known if _norm(s) in seen][:20]
            raise ActionError(f"no grass is tagged with {' '.join(args)!r}. "
                              + (f"Wild species you have seen: {', '.join(listed)}" if listed
                                 else "You have not seen a wild species yet"))
        # The matched name, not what the model typed: `catch pidgy` has to be
        # remembered as PIDGEY or the reminder will never recognise the foe.
        self.lastTarget = hit[1]
        outcome = self._describeRun(self.nav.goCatch(hit[1],
                                                     maxSteps=self.cfg.moveBudget))

        # Say it while the model is still thinking about it. The training
        # objectives recommend `catch` as the way to go find a wild battle, so
        # asking for one you already own is a reasonable thing to do - but the
        # model usually does not know it already owns one, and two hundred turns
        # of hunting something asleep in slot 2 starts right here.
        nickname = self._inParty(hit[1])
        if nickname or _norm(hit[1]) in map(_norm, ownedSpecies(self.client).values()):
            held = f" ({nickname})" if nickname else ""
            outcome += (f" You already have a {hit[1].upper()}{held}, so "
                        f"this was a walk to the grass rather than a hunt - "
                        f"good for training, and nothing is waiting to be "
                        f"caught. Just win the battles.")
        return outcome

    def _inParty(self, species: str) -> str:
        """The nickname of a party member of that species, or ''."""
        obs = self.observation
        want = _norm(species)
        for mon in ((obs.state.get("party") if obs else None) or []):
            if _norm(mon.get("species", "")) == want:
                return mon.get("nickname") or mon.get("species") or species
        return ""

    def teach(self, args: list) -> str:
        """Teach a TM or HM's move to a named party member (teach.run): no default member, so it never falls to the
        first one listed, and a full one names the move it forgets."""
        self._requireNoDialog()
        client = self.client
        if self.moveBook is None or client is None:
            raise ActionError("the move table or the emulator is missing, so nothing can be taught")
        state = game.state(client, rom=_rom())
        party = state.get("party") or []
        words = [w.lower() for w in args]
        at = words.index("forget") if "forget" in words else len(words)
        what, forgetWords = words[:at], " ".join(words[at + 1:])
        machines = {}
        for entry in (state.get("bag") or {}).get("tms_hms") or []:
            move = self.moveBook.move(teaching.machineMove(int(entry["id"])))
            if move is None:
                continue
            for name in (entry["name"], move["name"], f"{entry['name']} {move['name']}"):
                machines[_norm(name)] = (int(entry["id"]), entry["name"], move)
        split = next((i for i in range(len(what), 0, -1) if _norm(" ".join(what[:i])) in machines), 0)
        if not split:
            have = ", ".join(sorted({f"{n} ({m['name']})" for _, n, m in machines.values()})) or "none"
            raise ActionError(f"name a move from a TM or HM in your bag first, e.g. `teach cut 3`. Yours: {have}")
        item, itemName, move = machines[_norm(" ".join(what[:split]))]
        slot = self._partySlot(party, " ".join(what[split:]))
        mon, entry = party[slot], next(c for c in teaching.candidates(self.moveBook, party, item) if c["slot"] == slot)
        if entry["why"]:
            raise ActionError(f"{entry['label']} {entry['why']}")
        known = [m.get("name", "") for m in mon.get("moves") or []]
        forget = None
        if not entry["free"]:
            if not forgetWords:
                raise ActionError(f"{entry['label']} knows four moves ({', '.join(known)}): say which one goes, e.g. "
                                  f"`teach {move['name'].lower()} {slot + 1} forget {entry['forget'].lower()}`")
            hit = _bestMatch(forgetWords, [(k, i) for i, k in enumerate(known)], cutoff=0.85)
            if hit is None:
                raise ActionError(f"{entry['label']} does not know {forgetWords!r}; it knows {', '.join(known)}")
            forget = hit[1]
            if mon["moves"][forget].get("id") in teaching.hmMoves():
                raise ActionError(f"{hit[0]} is an HM move, and the game will not let it be forgotten")
        try:
            teaching.run(self, self.moveBook, item, slot, forget)
        except teaching.TeachError as exc:
            raise ActionError(str(exc)) from exc
        after = (game.state(client, rom=_rom()).get("party") or [])[slot]
        if not any(m.get("id") == move["id"] for m in after.get("moves") or []):
            return (f"went through {itemName} for {entry['label']}, but the party does not show {move['name']}: "
                    f"check the screenshot")
        gone = f", forgetting {known[forget]}" if forget is not None else ""
        return f"taught {move['name']} from {itemName} to {entry['label']}{gone}"

    def apply(self, args: list) -> str:
        """Use a field move a party member knows on the spot being faced. The game decides whether it works there."""
        self._requireNoDialog()
        if len(args) < 2 or args[-1].lower() != "here":
            raise ActionError("apply needs a move and 'here', e.g. `apply cut here`")
        client = self.client
        if client is None:
            raise ActionError("the emulator is missing")
        party = game.state(client, rom=_rom()).get("party") or []
        known = [(i, m.get("name")) for i, mon in enumerate(party) for m in mon.get("moves") or [] if m.get("name")]
        hit = _bestMatch(" ".join(args[:-1]), [(name, (i, name)) for i, name in known], cutoff=0.85)
        if hit is None:
            raise ActionError(f"no party member knows {' '.join(args[:-1])!r}")
        slot, move = hit[1]
        menu = self._readMenu()
        if menu is None:
            self._menuTap("START")
        elif "POKéMON" not in menu["lines"]:
            raise ActionError(f"a menu is open: {menus.describe(menu)}. `press b` to close it first")
        if not teaching._pickLine(self, "POKéMON") or not teaching._await(self, PARTY_SCREEN):
            teaching._close(self)
            raise ActionError("the START menu did not open the party")
        cursor = lambda: client.peek(teaching.PARTY_SLOT, 1)[0]
        if not teaching._aim(self, cursor, slot):
            teaching._close(self)
            raise ActionError(f"could not get the party cursor onto number {slot + 1}")
        self._menuTap("A")
        if not teaching._pickLine(self, move):
            teaching._close(self)
            raise ActionError(f"the party menu has no {move} line: the game did not offer that field move here")
        expired = self._gameDeadline(APPLY_WAIT)
        while not expired():
            if self._settledScreen() in FIELD_SCREENS and not self._boxUp():
                break
            if self._boxUp():
                self.client.tap("A", 4)
            gametime.sleep(self.client, 0.3)
        teaching._close(self)
        return f"used {move} here"

    def _shopTask(self) -> tuple | None:
        """(func, count, item id) of the BUY screen's task, or None while none runs (its func changes stage by stage)."""
        if self.client is None:
            return None
        raw = bytes(self.client.peek(offmap.G_TASKS, offmap.TASK_SIZE * 16))
        for i in range(16):
            func, active = struct.unpack_from("<IB", raw, i * offmap.TASK_SIZE)
            if active and func in (BUY_LIST, BUY_COUNT, BUY_THANKS):
                data = struct.unpack_from("<16h", raw, i * offmap.TASK_SIZE + 8)
                return func, data[1], data[5]
        return None

    def _awaitShopTask(self, func: int) -> tuple | None:
        expired = self._gameDeadline(teaching.SCREEN_WAIT)
        while (task := self._shopTask()) is None or task[0] != func:
            if expired():
                return None
            self._gameSleep(BAG_SPENT_POLL)
        return task

    def _leaveShop(self) -> bool:
        """B out of the BUY screen and the shop menu, and through "Please come again!", to the map. A B is never
        a purchase: on YES/NO it says NO."""
        client = self.client
        if client is None:
            return False
        for _ in range(SHOP_EXIT_PRESSES):
            if game.screen(client).get("callback2") != BUY_SCREEN and not dialog.Conversation.fieldByte(client):
                return True
            mark = self._inputMark()
            self._menuTap("B")
            if mark is not None:
                self._awaitInput(mark)
            self._gameSleep(teaching.MOVED)
        return game.screen(client).get("callback2") != BUY_SCREEN and not dialog.Conversation.fieldByte(client)

    def buy(self, args: list) -> str:
        """`buy <item> [count]` in a mart: walk to the clerk who sells it (rommaps.Mart), BUY, the item's row, the
        count, YES, then out to the map. Every cursor and the count are read back from RAM before the YES."""
        self._requireNoDialog()
        client, obs = self.client, self.observation
        if client is None or obs is None or obs.fix is None:
            raise ActionError("the emulator or the map is not read, so nothing can be bought")
        here = [mart for name, mart in obs.marts if name == obs.fix["mapName"]]
        if not here:
            visited = "; ".join(dict.fromkeys(friendlyMapName(name) for name, _ in obs.marts)) or "none yet"
            raise ActionError(f"nobody on this map sells anything: `buy` works inside a mart. Marts you have been "
                              f"to: {visited}")
        words, count = list(args), 1
        if words and words[-1].isdigit():
            count, words = int(words[-1]), words[:-1]
        stock = [(ware.name, (mart, row)) for mart in here for row, ware in enumerate(mart.stock)]
        offer = "This mart sells " + ", ".join(dict.fromkeys(f"{name} ${m.stock[r].price}" for name, (m, r) in stock))
        hit, _ = self._bagHit(words, stock) if words else (None, [])
        if hit is None:
            raise ActionError((f"this mart does not sell {' '.join(words)!r}. " if words
                               else "name the item, e.g. `buy potion 2`. ") + offer)
        name, (mart, row) = hit
        ware = mart.stock[row]
        money = int((game.state(client, rom=_rom()).get("player") or {}).get("money") or 0)
        if not 1 <= count <= BUY_MAX:
            raise ActionError(f"buy 1 to {BUY_MAX} at a time")
        if ware.price * count > money:
            raise ActionError(f"{count} {name} cost ${ware.price * count} and you have ${money}: "
                              f"you can pay for {money // ware.price}")
        ram = self.nav._ramPos()
        clerk = next((p for p in npcs.read(client, ram) if p.localId == mart.id), None) if ram else None
        if clerk is None:
            raise ActionError(f"the clerk who sells {name} is not on screen")
        talked = follow.talkTo(self, clerk, "the clerk")
        if teaching._menuWith(self, "BUY") is None:
            return f"{talked} - the shop did not open, so nothing was bought"

        def giveUp(why: str) -> NoReturn:
            said = menus.boxText(client, 2) if game.screen(client).get("callback2") == BUY_SCREEN else ""
            self._leaveShop()
            raise ActionError(f"{why}{f' (the clerk said: {said!r})' if said else ''}; nothing was bought")

        u16 = lambda at: struct.unpack("<H", client.peek(at, 2))[0]
        if not teaching._pickLine(self, "BUY") or not teaching._await(self, BUY_SCREEN) \
                or self._awaitShopTask(BUY_LIST) is None:
            giveUp("the shop menu did not open the BUY list")
        if not teaching._aim(self, lambda: u16(SHOP_DATA + 0xC) + u16(SHOP_DATA + 0xE), row):
            giveUp(f"could not get the cursor onto {name}")
        self._menuTap("A")
        task = self._awaitShopTask(BUY_COUNT)
        if task is None or task[2] != ware.item:
            giveUp(f"the BUY list did not ask how many {name}")
        countNow = lambda: (self._shopTask() or (0, 0, 0))[1]
        if not (teaching._aim(self, lambda: countNow() // 10, count // 10, "LEFT", "RIGHT")
                and teaching._aim(self, countNow, count, "DOWN", "UP")):
            giveUp(f"could not set the count to {count}")
        self._menuTap("A")
        if teaching._menuWith(self, "YES") is None or not teaching._pickLine(self, "YES"):
            giveUp("the clerk did not ask to confirm")
        if self._awaitShopTask(BUY_THANKS) is None:
            giveUp("the clerk did not hand it over")
        left = self._leaveShop()
        after = game.state(client, rom=_rom())
        now = int((after.get("player") or {}).get("money") or 0)
        have = sum(int(e.get("quantity") or 0) for pocket, _ in BAG_POCKETS
                   for e in (after.get("bag") or {}).get(pocket) or [] if e.get("id") == ware.item)
        out = f"bought {count} {name} for ${money - now}: money ${money:,} -> ${now:,}, {have} {name} in the bag now"
        return out if left else out + ". The shop is still on screen: check the screenshot"

    def _partySlot(self, party: list, words: str) -> int:
        """The party member words name: a number, a species, a nickname or "NICK (SPECIES)"; two by one name
        is refused, since a teach can't be undone."""
        if not words:
            raise ActionError("say who learns it, by party number or name, e.g. `teach cut 3`")
        if words.isdigit() and 1 <= int(words) <= len(party):
            return int(words) - 1
        want = _norm(words)
        names = [(i, _norm(f"{m.get('nickname')} ({m.get('species')})"), _norm(m.get("nickname") or ""),
                  _norm(m.get("species") or "")) for i, m in enumerate(party)]
        exact = {i for i, *ns in names if want in ns}
        if len(exact) > 1:
            raise ActionError(f"more than one party member is called {words!r}: use the party number")
        if exact:
            return exact.pop()
        hit = _bestMatch(words, [(n, i) for i, *ns in names for n in ns if n], cutoff=0.85)
        if hit is None:
            raise ActionError(f"no party member is called {words!r}")
        return hit[1]

    def collect(self, args: list) -> str:
        self._requireNoDialog()
        words = " ".join(args)
        if set(_tokens(words)) <= NO_ITEM_NAME:
            words = self._nearestItem()
        known = [(k, k) for k in self.nav.pf.itemIndex]
        hit = _bestMatch(words, known)
        if hit is None:
            raise ActionError(f"no item ball called {' '.join(args)!r} is mapped")
        self.lastTarget = hit[1]
        return self._describeRun(self.nav.collect(hit[1],
                                                  maxSteps=self.cfg.moveBudget))

    def _nearestItem(self) -> str:
        """The nearest item PLACES could list. THINGS NEAR YOU says "an item ball", and `collect item ball` then matched
        POKE BALL: 20 steps of the Safari Zone's last ones went past a FULL RESTORE 3 tiles off (run turn 16022)."""
        near = next((e for e in (self.observation.destinations if self.observation else [])
                     if e.get("kind") == "item" and e["found"]), None)
        if near is None:
            raise ActionError("no item ball can be walked to from here")
        return near["name"]

    def _describeRun(self, result: dict) -> str:
        """Turn a navigator result dict into one line the model can act on.

        A run that arrived in 0 steps says the player was already there: "arrived
        after 0 step(s)" three turns running read as progress. A stuck run's
        "blocked Nx heading X" gains what the tile ahead is, unless it is a plain wall.
        """
        self.lastStatus = str(result.get("status") or "")
        self.lastRefused = result.get("refused")
        if (result.get("status") == "arrived" and result.get("steps") == 0
                and result.get("reason") == "reached target"):
            return (f"{result['goal']}: you were already there, so nothing happened. Running it again does the same "
                    f"nothing: pick another place")
        said = (f"{result['goal']}: {result['status']} after "
                f"{result['steps']} step(s) - {result['reason']}")
        heading = re.search(r"blocked \d+x heading (\w+)", said)
        ram = self.nav._ramPos() if heading else None
        what = tiles.blockedBy(ram, heading.group(1)) if heading and ram else None
        return f"{said} - it {what}" if what and what != "hit something solid" else said

    # ---- battle -----------------------------------------------------------

    def use(self, args: list) -> str:
        obs = self._requireBattle()
        if not obs.moveSlots:
            raise ActionError("the battle hasn't loaded your moves yet - "
                              "`wait 1` and look again")
        # With every move at zero PP the game skips the move list: FIGHT alone
        # makes it Struggle. Refusing here left a lone Pokemon facing a trainer
        # with nothing it could do at all.
        pp = self._movePP(obs.state)
        if pp and all(pp.get(m, 1) <= 0 for m, _i in obs.moveSlots):
            self._chooseAction(ACTION_FIGHT)
            self._gameSleep(STRUGGLE_TEXT)
            self._menuTap("A")  # past "<name> has no moves left!"
            return ("every move is out of PP, so this picked FIGHT and the game "
                    "uses Struggle: it hits the foe and hurts you by a quarter "
                    "of the damage it does. PP comes back at a Pokemon Center, "
                    "or from an ETHER or ELIXIR item")
        names = ", ".join(m for m, _i in obs.moveSlots)
        args, aimWords = splitAim(args)
        if not args:
            raise ActionError(f"use needs a move: {names}")
        if all(a.isdigit() for a in args):
            # The damage table is sorted by expected damage, so its row numbers
            # are not the move's slot in the game menu. Refuse rather than guess
            # and attack with the wrong move.
            raise ActionError(f"name the move rather than numbering it - "
                              f"one of: {names}")
        hit = _bestMatch(" ".join(args), obs.moveSlots)
        if hit is None:
            raise ActionError(f"{' '.join(args)!r} isn't one of your moves "
                              f"({', '.join(m for m, _i in obs.moveSlots)})")
        name, slot = hit

        # Refused here rather than in the menu, for the reason `switch` refuses
        # a fainted Pokemon: the taps would go in, the game would bounce them
        # off "There's no PP left for this move!", and the only thing anyone
        # would learn is what the PP column already said. Refusing by name says
        # it in one line and leaves the cursor where it was.
        left = [m for m, _i in obs.moveSlots if pp.get(m, 1) > 0]
        if pp.get(name, 1) <= 0:
            raise ActionError(f"{name} is out of PP - the game will not let you "
                              f"pick it. Still usable: {', '.join(left)}")
        want, aimNote = self._aim(obs, name, aimWords)

        self._chooseAction(ACTION_FIGHT)
        self._resetCursor()          # the move cursor remembers last turn too
        self._cursorTo(slot)
        self._menuTap("A")
        battle = obs.state.get("battle") or {}
        if battle.get("double"):
            return self._doubleChoice(battle, name, slot, want) + aimNote
        return f"attacking with {name} (move slot {slot + 1})"

    def _aim(self, obs, name: str, words: list) -> tuple[int | None, str]:
        """The battler a double's one-target move goes at: the one named, else the calculator's. Refused before any
        tap when the name fits nobody on the field, or two of the same name, which left and right tell apart."""
        if not obs.doubleField:
            return None, ""
        if moveTarget(name) != TARGET_SELECTED:
            return None, f" ({name} needs no target, so `on` changes nothing)" if words else ""
        if not words:
            return obs.doubleTargets.get(name.upper()), ""
        asked = int((obs.state.get("battle") or {}).get("asking") or 0)
        others = [b for b in obs.doubleField if b.alive and b.battler != asked]
        said = " ".join(words).lower()
        named = [b for b in others if said in (b.name.lower(), str(b.raw.get("species") or "").lower())]
        if said in ("left", "right"):
            named = [b for b in others if not b.ours and b.side == said]
        elif said in ("ally", "partner"):
            named = [b for b in others if b.ours]
        elif not named:
            hit = _bestMatch(said, [(b.name, b) for b in others] + [(str(b.raw.get("species")), b) for b in others])
            named = [hit[1]] if hit else []
        if len(named) != 1:
            who = ", ".join(f"{b.name} on the {b.side}" + (" (yours)" if b.ours else "") for b in others)
            why = "fits more than one: say left or right" if named else "fits nobody standing"
            raise ActionError(f"`on {said}` {why}. On the field: {who}; {NOTHING_USED}")
        return named[0].battler, ""

    def _doubleChoice(self, battle: dict, name: str, slot: int, want: int | None) -> str:
        """A double takes a move only once its target pick, if one opens, is on `want` and confirmed. The first of
        ours to choose starts no round: the game asks the partner next. Saying "attacking" then kept a stuck one 950
        turns. The pick's cursor is read back after each step, never counted."""
        asked = battle.get("asking", 0)
        who = (battle.get("player_active") or {}).get("nickname") or "your Pokemon"
        expired, confirmed = self._gameDeadline(CHOICE_WAIT), False
        while not choiceTaken(self.client, asked):
            if not confirmed and choosingTarget(self.client, asked):
                for _ in range(TARGET_STEPS):
                    if want is None or targetCursor(self.client) == want:
                        break
                    self._menuTap("RIGHT")
                if want is not None and targetCursor(self.client) != want:
                    self._menuTap("B")  # back to the move list: the next command starts clean
                    raise ActionError(f"the target pick would not reach the one asked for; {NOTHING_USED}")
                self._menuTap("A")
                confirmed = True
            elif expired():
                raise ActionError(f"the game did not take {name} for {who}; the screenshot shows what is up")
            else:
                time.sleep(MENU_TAP_DELAY)
        field = {int(b.get("battler", -1)): b for b in battle.get("battlers") or ()}
        aimed = field.get(want if want is not None else -1, {}).get("nickname")
        on = f" on {aimed}" if aimed and confirmed else ""
        partner = field.get(2 - asked, {})
        if asked == 0 and not partner.get("absent"):
            return (f"{who} will use {name}{on} when the turn starts. Now the game asks what "
                    f"{partner.get('nickname') or 'your other Pokemon'} does")
        return f"{who} is attacking with {name} (move slot {slot + 1}){on}"  # the history tells the two apart

    @staticmethod
    def _movePP(state: dict) -> dict:
        """{move name: PP} for whoever is out in front.

        The battler struct rather than the party entry, because those two
        disagree mid-battle: Mimic and Transform rewrite the battler's move
        list and the party copy never hears about it. An empty dict is a real
        answer - the structs are not populated for the first few frames - and
        every caller treats an unknown move as usable.
        """
        active = (state.get("battle") or {}).get("player_active") or {}
        return {m["name"]: int(m.get("pp") or 0)
                for m in active.get("moves") or [] if m.get("name")}

    def switch(self, args: list) -> str:
        obs = self._requireBattle()
        if not args:
            raise ActionError("switch needs a party member, e.g. `switch bulbasaur`")

        party = obs.state.get("party") or []
        # The slot, not a field match: two party members can be identical (RATTATA Lv5 twice).
        out = fieldSlots(self.client, obs.state)

        # The report prints "NOODLE (ZUBAT)", and two party members can share a
        # nickname: the whole label is listed so that an exact copy of it wins,
        # and the one already out or fainted goes last so a tie on the nickname
        # alone picks someone who can actually be sent out.
        table = []
        for i, pk in sorted(enumerate(party), key=lambda e: e[0] in out or e[1].get("hp", 0) <= 0):
            nick, species = pk.get("nickname") or pk.get("species", "?"), pk.get("species", "?")
            table.append((f"{nick} ({species})", i))
            table.append((nick, i))
            table.append((species, i))
            table.append((str(i + 1), i))
        hit = _bestMatch(" ".join(args), table)
        if hit is None:
            raise ActionError("no party member by that name")
        name, index = hit
        if party[index].get("hp", 0) <= 0:
            raise ActionError(f"{name} has fainted and can't be sent out")
        if index in out:
            raise ActionError(f"{name} is already out - name another party member")

        try:
            menu = battleMenu(game.screen(self.client).get("callback2"))
            offer = changeOffer(self.client, menu)
            forced = sendOutMenu(self.client, menu) or offer == "list"
        except (MGBAError, ValueError):
            offer, forced = "", False
        if offer == "question":
            self._answer("yes")  # its YES opens the party menu to pick from
        elif not forced:  # the menu a faint or the trainer's offer opens is already the one to pick from
            self._chooseAction(ACTION_POKEMON)
        else:
            # an A left on the list opened one Pokemon's SHIFT / SUMMARY menu, where DOWN would move that menu's cursor
            with contextlib.suppress(MGBAError, ValueError, IndexError, struct.error):
                if menus.read(self.client) is not None:
                    self._menuTap("B")
        # The party screen opens on the first slot and DOWN walks the list; the
        # per-Pokemon menu that follows opens on SEND OUT / SHIFT. The screen
        # fades in like the bag, and the taps sent during the fade are dropped.
        self._gameSleep(BAG_FADE)
        row = self._battleMenuRow(index)
        try:
            here = self.client.peek(teaching.PARTY_SLOT, 1)[0]
        except (MGBAError, ValueError, IndexError):
            here = 0
        # an open menu keeps the cursor the model left on it
        key, taps = _partyCursorTaps(here, row, len(party))
        self._menuTap(key, taps)
        self._menuTap("A")
        self._gameSleep(BAG_MENU_DELAY)
        self._menuTap("A")
        battle = obs.state.get("battle") or {}
        if battle.get("double") and not forced and not battle.get("asking"):
            return self._doubleSwitchChosen(battle, name)
        # The report taken right after showed the old Pokemon mid-animation and
        # read as a hung switch, so wait for the new one to be out.
        wanted, now = party[index], {}
        expired = self._gameDeadline(SWITCH_WAIT)
        while not expired():
            landed = False
            time.sleep(MENU_TAP_DELAY)
            try:
                state = game.state(self.client, rom=_rom())
            except (MGBAError, ValueError):
                continue
            now = (state.get("battle") or {}).get("player_active") or {}
            with contextlib.suppress(MGBAError, ValueError, IndexError):
                landed = index in fieldSlots(self.client, state)
            if landed:
                label = f"{wanted.get('nickname') or wanted.get('species', '?')} ({wanted.get('species', '?')})"
                return f"switched: {label} (party slot {index + 1}) is out now"
            if not state.get("in_battle"):
                return f"the battle ended before {name} was sent out"
        return self._switchMissed(now.get("nickname") or now.get("species") or "nobody")

    def _doubleSwitchChosen(self, battle: dict, name: str) -> str:
        """The left one's switch in a double runs no round until the partner chooses too, so waiting for it to land
        would report a miss."""
        expired = self._gameDeadline(CHOICE_WAIT)
        while not choiceTaken(self.client, 0):
            if expired():
                return self._switchMissed((battle.get("player_active") or {}).get("nickname") or "nobody")
            time.sleep(MENU_TAP_DELAY)
        field = {b.get("battler"): b for b in battle.get("battlers") or ()}
        who = (field.get(0) or {}).get("nickname") or "your Pokemon"
        partner = field.get(2) or {}
        return (f"{who} will go back for {name} when the turn starts. Now the game asks what "
                f"{partner.get('nickname') or 'your other Pokemon'} does")

    def _switchMissed(self, out: str) -> str:
        """The result of a switch that did not land, with the menu or message left on screen."""
        try:
            menu = battleMenu(game.screen(self.client).get("callback2"))
        except (MGBAError, ValueError):
            menu = None
        # the buffer also holds the move menu's type pane and the healthbox, which battlePages gives no pages
        pages, shown = battlePages(self.client)
        text = pages[0 if shown is None else shown] if pages else ""
        onScreen = (f"the {menu} is open" if menu
                    else f'the battle says "{text}"' if text else "")
        return (f"the switch did not land: {out} is still out"
                + (f" and {onScreen}" if onScreen else ""))

    def _battleOrder(self) -> list:
        return battleOrder(self.client)

    def _battleMenuRow(self, index: int, order: list | None = None) -> int:
        """The party menu row in battle of party slot `index`."""
        order = self._battleOrder() if order is None else order
        return order.index(index) if index in order else index

    def bag(self, args: list) -> str:
        """Open the bag - and, given an item name, use that item in one go.

        The taps are counted from state dict rather than described to the model:
        the cursor is parked on the first line of ITEMS, then the pocket is
        RIGHT x its index in BAG_POCKETS, and the item is DOWN x its index in
        the pocket's list, the order the game draws it in. Nothing is guessed.

        It deliberately does not try to work out whether the bag is already
        open, because it cannot: no address the harness knows reports the bag,
        and asking the screenshot is the question the model is already getting
        wrong. Instead it always opens from the action menu, after backing out
        to it (_requireActionMenu), and the bag count after the taps says
        plainly if they landed somewhere unexpected (_bagLeft).
        """
        if self.observation is not None and not self.observation.inBattle:
            return self._bagOnMap(args)
        obs = self._requireBattle()
        if obs.safariBattle:
            return self._safariThrow(obs, args)
        if not args:
            self._chooseAction(ACTION_BAG)
            return ("opened the bag, on the pocket it was last left at. "
                    "The pockets are ITEMS -> KEY ITEMS -> POKE BALLS "
                    "along the top: `press right` moves one pocket that way, "
                    "`press left` moves one back, `press down` moves down the "
                    "item list, `press a` uses what is highlighted and `press "
                    "b` closes the bag. Key items do nothing in a battle. "
                    "Easier: `press b` to close it, then `bag <item name>` - "
                    "that finds the item and uses it without you steering.")

        table = self._bagIndex(obs.state)
        if not table:
            raise ActionError("your bag is empty")
        # Stricter than everywhere else in here on purpose. Fuzzy matching is
        # forgiveness for a typo, and the usual cutoff is tuned for place names,
        # where guessing wrong costs a walk. In the bag it costs the item: at
        # 0.55, `bag master ball` - a ball you do not own - is close enough to
        # GREAT BALL to throw one of those instead, which is a resource the
        # player cannot get back. Better to be told what you actually have.
        hit, moveWords = self._bagHit(args, table)
        if hit is None:
            # Key items are left out of the list for the same reason the report
            # does not name them: offering one is offering a dead end.
            usable = [name for name, e in table if self._usableInBattle(e)]
            raise ActionError(f"you have no {' '.join(args)!r}. What you can "
                              f"use in here: {', '.join(usable[:12]) or 'nothing'}")
        name, entry = hit
        if entry["pocket"] == "poke_balls":
            self._refuseOwnedFoe(obs)
        if entry["pocket"] == "key_items":
            raise ActionError(f"{name} is a key item - the game will not let you "
                              f"use one during a battle")
        if not self._usableInBattle(entry):
            raise ActionError(f"the game will not let you use {name} in a "
                              f"battle - it only works outside one")
        # A medicine nobody in the party would take (a POTION at full HP, a
        # REVIVE with nobody fainted): the game says it has no effect and leaves
        # the bag open, so refuse it here the way `switch` refuses a fainted
        # Pokemon. Otherwise it goes on one who needs it, the Pokemon in battle
        # first: the party list opens on it, in battle order.
        target = None
        effect = self._itemEffect(entry["id"])
        # Not battleOrder: it holds the last battle's order until the party menu opens. The menu then lists
        # the one out first and the rest in party order (pokefirered BufferBattlePartyOrder).
        party, out = obs.state.get("party") or [], slotOut(self.client)
        status2 = int.from_bytes(self.client.peek(BATTLER_STATUS2, 4), "little")
        targets = medicineTargets(effect, party, out, status2) if effect else None
        if targets is None and effect and self.moveBook is not None:
            targets = ppTargets(effect, party, self._basePP)
        if effect and targets == []:
            raise ActionError(f"nobody in your party {medicineNeed(effect)}, "
                              f"so {name} would do nothing")
        askMove = bool(effect and effect[4] & EFFECT_PP_ONE and targets)
        if moveWords and not askMove:
            raise ActionError(f"{name} is not used on one move: `bag {name}` alone")
        moveSlot = None
        if askMove and targets:
            target, moveSlot = self._ppMove(party, targets, out, moveWords)
        elif targets:
            target = min(targets, key=lambda i: (i != out, i))

        # The bag reopens on the pocket and line it was left at, and each pocket
        # keeps its own line. Neither wraps, so surplus LEFT and UP taps park
        # the cursor on the first line of ITEMS, then of the target pocket.
        self._chooseAction(ACTION_BAG)
        self._gameSleep(BAG_FADE)
        self._menuTap("LEFT", len(BAG_POCKETS) - 1)
        self._menuTap("RIGHT", entry["pocketIndex"])
        lines = len((obs.state.get("bag") or {}).get(entry["pocket"]) or [])
        self._menuTap("UP", lines)
        self._menuTap("DOWN", entry["itemIndex"])
        self._menuTap("A")  # opens USE / CANCEL
        self._gameSleep(BAG_MENU_DELAY)
        self._menuTap("A")  # USE: a ball is thrown; a medicine asks for a Pokemon
        if entry["onPokemon"]:
            self._gameSleep(BAG_FADE)
            # the party list opens on the Pokemon in battle, in battle order
            if target is not None:
                self._menuTap("DOWN", self._battleMenuRow(target))
            self._menuTap("A")
            # The game asks which move (ItemUseCB_TryRestorePP); its list opens on the first one.
            # A wrong row is left for the report to show rather than confirmed.
            if moveSlot is not None and self._awaitPartySubmenu() is not None:
                self._menuTap("DOWN", moveSlot)
                if (self._partySubmenu() or {}).get("cursor") == moveSlot:
                    self._menuTap("A")
        # A battle item is spent by using it, so the count is the witness that the taps landed. A flute is not
        # spent: the cure it gives is the witness. Said in this result: a check a turn later came after the model
        # had already believed "used it".
        if entry["id"] in UNSPENT_ITEMS:
            # no effect table read: nothing to judge the cure by, so it is taken as used rather than called a miss
            landed = self._cureLanded(effect, target, out) if effect and target is not None else None
            left = entry["quantity"] if landed is False else 0
        else:
            left = self._bagLeft(entry, name)
        if left >= entry["quantity"]:
            return (f"you still have {left} {name} - none was used, so those taps "
                    f"did not land where the harness expected and the bag may "
                    f"still be open on screen. `press b` to close it, then try "
                    f"again.")
        if target is not None:
            pk = (obs.state.get("party") or [])[target]
            onMove = (f" for {pk['moves'][moveSlot].get('name')}" if moveSlot is not None else "")
            return (f"took {name} out of the {entry['label']} pocket and used "
                    f"it on {pk.get('nickname') or pk.get('species', '?')} "
                    f"({pk.get('species', '?')}, party slot {target + 1}){onMove}, "
                    f"who needed it. Check the next screenshot: a text box "
                    f"may need A.")
        return (f"took {name} out of the {entry['label']} pocket and used it "
                f"(pocket {entry['pocketIndex'] + 1}, item "
                f"{entry['itemIndex'] + 1} down the list). An item from the "
                f"ITEMS pocket goes to the Pokemon in battle. Check the next "
                f"screenshot: a text box may need A.")

    @staticmethod
    def _bagHit(args: list, table: list) -> tuple:
        """((name, entry) or None, the words after the name): the longest run of words that names an item, so what
        follows can name a move or a Pokemon. An exact name first: _bestMatch takes a name inside longer words, so
        `bag ether tackle` matched ETHER whole and the move was lost."""
        for n in range(len(args), 0, -1):
            exact = [(name, entry) for name, entry in table if _tokens(name) == _tokens(" ".join(args[:n]))]
            if exact:
                return exact[0], args[n:]
        for n in range(len(args), 0, -1):
            if hit := _bestMatch(" ".join(args[:n]), table, cutoff=0.85):
                return hit, args[n:]
        return None, []

    def _itemEffect(self, item) -> bytes | None:
        if self.itemEffects is None:
            try:
                self.itemEffects = readItemEffects(self.client)
            except (MGBAError, ValueError):
                pass  # tried again on the next bag
        return (self.itemEffects or {}).get(item)

    def healAmounts(self) -> dict:
        if self.itemHeals is None:
            try:
                self.itemHeals = readItemHeals(self.client)
            except (MGBAError, ValueError):
                pass  # tried again on the next readiness
        return self.itemHeals or {}

    def _mapTargets(self, effect: bytes | None, party: list) -> list | None:
        """Who a medicine or PP item would help out of battle; None for any other item, which the map refuses."""
        if not effect:
            return None
        targets = medicineTargets(effect, party)
        if targets is None and self.moveBook is not None:
            targets = ppTargets(effect, party, self._basePP)
        return targets

    def mapItems(self, state: dict) -> list:
        """[(name, count, slots)] of the ITEMS pocket's medicines and PP items, the ones `bag` uses on the map, and
        each stone that evolves someone, with the party slots it fits (empty for the rest)."""
        party = state.get("party") or []
        out = []
        for e in (state.get("bag") or {}).get("items") or []:
            item = int(e.get("id") or 0)
            slots = evolve.fits(party, item) if item in evolve.stones() else []
            if slots or self._mapTargets(self._itemEffect(item), []) is not None:
                out.append((str(e.get("name")), int(e.get("quantity") or 0), slots))
        return out

    def _bagOnMap(self, args: list) -> str:
        """`bag <item> [pokemon]`, or `bag <item> [move]` for an ETHER, out of battle: START, BAG, the item's USE,
        the Pokemon and its move, then back to the map. Every cursor is read back after its taps, as teach.run does,
        since a dropped tap there spends the wrong item."""
        self._requireNoDialog()
        client = self.client
        if client is None:
            raise ActionError("the emulator is missing, so no item can be used")
        state = game.state(client, rom=_rom())
        party = state.get("party") or []
        table = self._bagIndex(state)
        offer = f"What works on the map: {', '.join(n for n, _, _ in self.mapItems(state)) or 'nothing in your bag'}"
        hit, words = self._bagHit(args, table) if args else (None, [])
        if hit is None:
            raise ActionError((f"you have no {' '.join(args)!r}. " if args else "name the item, e.g. `bag potion`. ")
                              + offer)
        name, entry = hit
        stone = entry["pocket"] == "items" and int(entry["id"]) in evolve.stones()
        moveSlot = None
        if stone:
            targets = evolve.fits(party, int(entry["id"]))
            if not targets:
                raise ActionError(f"{name} evolves nobody in your party: the party screen marks them all NO USE")
            # an evolution can't be undone, so with two who fit, the model names one, as teach takes no default
            target = self._partySlot(party, " ".join(words)) if words else targets[0]
            if target not in targets:
                raise ActionError(f"{name} would do nothing for {teaching.label(party[target])}: the party screen "
                                  f"marks it NO USE")
            if not words and len(targets) > 1:
                raise ActionError(f"say who gets {name}, e.g. `bag {name.lower()} {targets[0] + 1}`. It fits "
                                  + ", ".join(f"{i + 1}. {teaching.label(party[i])}" for i in targets))
        else:
            effect = self._itemEffect(entry["id"])
            targets = self._mapTargets(effect, party) if entry["pocket"] == "items" else None
            if effect is None or targets is None:
                raise ActionError(f"on the map `bag` uses only a medicine, a PP item or an evolution stone, and "
                                  f"{name} is none of those. {offer}")
            if not targets:
                raise ActionError(f"nobody in your party {medicineNeed(effect)}, so {name} would do nothing")
            if effect[4] & EFFECT_PP_ONE:
                target, moveSlot = self._ppMove(party, targets, None, words)
            else:
                target = self._partySlot(party, " ".join(words)) if words else targets[0]
                if target not in targets:
                    raise ActionError(f"{name} would do nothing for {teaching.label(party[target])}: it is for a "
                                      f"Pokemon that {medicineNeed(effect)}")

        def giveUp(why: str) -> NoReturn:
            teaching._close(self)
            raise ActionError(f"{why}; nothing was used")

        menu = self._readMenu()
        if menu is None:
            self._menuTap("START")
        elif "BAG" not in menu["lines"]:
            raise ActionError(f"a menu is open: {menus.describe(menu)}. `press b` to close it first")
        if not teaching._pickLine(self, "BAG") or not teaching._await(self, teaching.BAG):
            giveUp("the START menu did not open the bag")
        u16 = lambda at: struct.unpack("<H", client.peek(at, 2))[0]
        if not (teaching._aim(self, lambda: u16(teaching.BAG_POCKET), 0, "LEFT", "RIGHT")
                and teaching._aim(self, lambda: u16(teaching.BAG_CURSOR) + u16(teaching.BAG_ABOVE), entry["itemIndex"])):
            giveUp(f"could not get the bag's cursor onto {name}")
        self._menuTap("A")
        if not teaching._pickLine(self, "USE") or not teaching._await(self, PARTY_SCREEN):
            giveUp(f"the bag did not ask which Pokemon {name} is for")
        if not teaching._aim(self, lambda: client.peek(teaching.PARTY_SLOT, 1)[0], target):
            giveUp(f"could not get the party cursor onto number {target + 1}")
        if stone:
            return self._evolveWith(client, name, entry, party[target], target)
        self._menuTap("A")
        if moveSlot is not None:
            if self._awaitPartySubmenu() is None or not teaching._aim(
                    self, lambda: (self._partySubmenu() or {}).get("cursor", -1), moveSlot):
                giveUp("could not get the cursor onto the move")
            self._menuTap("A")
        # "<item> was used on <name>." waits for A on a screen of its own, then the result on the party screen
        teaching._aUntil(self, teaching.BAG)
        after = game.state(client, rom=_rom())
        teaching._close(self)
        left = next((int(e.get("quantity") or 0) for e in (after.get("bag") or {}).get("items") or []
                     if e.get("name") == name), 0)
        if left >= entry["quantity"]:
            return (f"you still have {left} {name} - none was used, so those taps did not land where the harness "
                    f"expected. Check the screenshot: a menu may still be open.")
        was, now = party[target], (after.get("party") or party)[target]
        changes = []
        if int(now.get("hp") or 0) != int(was.get("hp") or 0):
            changes.append(f"HP {was.get('hp')}/{was.get('max_hp')} -> {now.get('hp')}/{now.get('max_hp')}")
        status = (was.get("status") or "OK").upper()
        if status != (now.get("status") or "OK").upper():
            changes.append(f"no longer {status}")
        for old, new in zip(was.get("moves") or [], now.get("moves") or [], strict=False):
            if int(new.get("pp") or 0) != int(old.get("pp") or 0):
                changes.append(f"{new.get('name')} PP {old.get('pp')} -> {new.get('pp')}")
        return (f"used {name} on {teaching.label(was)} (party slot {target + 1}): "
                f"{', '.join(changes) or 'the party shows no change'}. {left} {name} left.")

    def _evolveWith(self, client: MGBAClient, name: str, entry: dict, was: dict, target: int) -> str:
        """A on the party slot, then A through the evolution's pages until the bag is back. A move the evolved one
        tries to learn asks with a battle-style YES/NO, left to the model. The bag and party screens own BG0, so the
        cursor is read only past them. A move lost all the same is named: the evolution scene's box is unmeasured."""
        self._menuTap("A")
        expired = self._gameDeadline(EVOLVE_WAIT)
        asked = ""
        while not expired():
            screen = game.screen(client).get("callback2")
            if screen == teaching.BAG:
                break
            if screen != PARTY_SCREEN and yesNoWaiting(client):
                asked = battleText(client)
                break
            mark = self._inputMark()
            if not (mark and mark["fade"]):
                client.tap("A", 4)
            self._gameSleep(0.4)
        now = (game.state(client, rom=_rom()).get("party") or [])[target]
        if not asked:
            teaching._close(self)
        left = self._bagLeft(entry, name)
        if now.get("species_id") == was.get("species_id"):
            return (f"picked {name} for {teaching.label(was)}, but it is still a {was.get('species')}. "
                    f"{left} {name} left. Check the screenshot: a menu may still be open.")
        said = f" The game now asks: \"{asked}\" Answer it with `yes` or `no`." if asked else ""
        moves = {m.get("name") for m in now.get("moves") or []}
        lost = [m.get("name") for m in was.get("moves") or [] if m.get("name") not in moves]
        forgot = f" It forgot {', '.join(lost)}." if lost else ""
        return (f"used {name} on {teaching.label(was)} (party slot {target + 1}): it evolved into "
                f"{now.get('species')}.{forgot} {left} {name} left.{said}")

    def _lastState(self) -> dict:
        """The last report's state dict, for names by id: the bag's items do not change under a press."""
        return self.observation.state if self.observation is not None else {}

    def _basePP(self, move: str) -> int:
        book = self.moveBook
        return int((book.move(move) or {}).get("pp") or 0) if book is not None else 0

    def _ppMove(self, party: list, targets: list, out: int | None, moveWords: list) -> tuple:
        """(party slot, move slot) for an item used on one move: the move named, or the one with the fewest PP
        left, on the Pokemon in battle first."""
        order = sorted(targets, key=lambda i: (i != out, i))
        if not moveWords:
            mon = order[0]
            moves = party[mon]["moves"]
            return mon, min(ppMoves(party[mon], self._basePP), key=lambda m: (int(moves[m].get("pp") or 0), m))
        for mon in order:
            low = [(party[mon]["moves"][m].get("name") or "", m) for m in ppMoves(party[mon], self._basePP)]
            if hit := _bestMatch(" ".join(moveWords), low):
                return mon, hit[1]
        offer = "; ".join(f"{party[i].get('nickname') or party[i].get('species')}: "
                          + ", ".join(party[i]["moves"][m].get("name") for m in ppMoves(party[i], self._basePP))
                          for i in order)
        raise ActionError(f"{' '.join(moveWords)!r} is no move below its full PP. Those are - {offer}")

    def _partySubmenu(self) -> dict | None:
        if self.client is None:
            return None
        try:
            return partySubmenu(self.client, game.screen(self.client).get("callback2"))
        except (MGBAError, ValueError):
            return None

    def _awaitPartySubmenu(self) -> dict | None:
        gone = self._gameDeadline(MOVE_LIST_WAIT)
        while (menu := self._partySubmenu()) is None and not gone():
            self._gameSleep(BAG_SPENT_POLL)
        return menu

    def _bagLeft(self, entry: dict, name: str) -> int:
        """How many of an item are in the bag once the game has taken the one used, or what is there at BAG_SPENT_WAIT."""
        gone = self._gameDeadline(BAG_SPENT_WAIT)
        while True:
            pocket = (game.state(self.client, rom=_rom()).get("bag") or {}).get(entry["pocket"]) or []
            left = next((int(e.get("quantity") or 0) for e in pocket if e.get("name") == name), 0)
            if left < entry["quantity"] or gone():
                return left
            self._gameSleep(BAG_SPENT_POLL)

    def _cureLanded(self, effect: bytes, target: int, out: int | None) -> bool:
        """Whether `effect` no longer has anything to do on party slot `target`, once the game has applied it."""
        gone = self._gameDeadline(BAG_SPENT_WAIT)
        while True:
            party = game.state(self.client, rom=_rom()).get("party") or []
            status2 = int.from_bytes(self.client.peek(BATTLER_STATUS2, 4), "little")
            if target not in (medicineTargets(effect, party, out, status2) or []):
                return True
            if gone():
                return False
            self._gameSleep(BAG_SPENT_POLL)

    @staticmethod
    def _refuseOwnedFoe(obs: Observation):
        if obs.foeOwned:
            raise ActionError(f"no ball thrown: you already have a {obs.foeSpecies.upper()}, and one of each is enough")

    def _safariThrow(self, obs: Observation, args: list) -> str:
        """A Safari battle has no bag: `bag` picks BALL, BAIT or ROCK off its menu."""
        hit = _bestMatch(" ".join(args), list(SAFARI_ACTIONS)) if args else None
        if hit is None:
            raise ActionError("a Safari battle has no bag, only BALL, BAIT, ROCK and RUN: `bag safari ball`, "
                              "`bag bait` or `bag rock`")
        name, slot = hit
        if slot == ACTION_FIGHT:
            self._refuseOwnedFoe(obs)
        self._chooseAction(slot)
        return f"picked {name} on the Safari battle menu"

    @staticmethod
    def _usableInBattle(entry: dict) -> bool:
        return entry["pocket"] != "key_items" and entry["battleUsage"] != 0

    @staticmethod
    def _bagIndex(state: dict) -> list:
        """[(item name, where it is)] over every pocket, in the game's order."""
        bag = state.get("bag") or {}
        table = []
        for pocketIndex, (key, label) in enumerate(BAG_POCKETS):
            for itemIndex, item in enumerate(bag.get(key) or []):
                table.append((str(item.get("name") or ""),
                              {"pocket": key, "label": label,
                               "pocketIndex": pocketIndex,
                               "itemIndex": itemIndex,
                               "id": item.get("id"),
                               "quantity": int(item.get("quantity") or 0),
                               # None from an older server: assume ITEMS go
                               # on a Pokemon, as before battle_usage existed
                               "battleUsage": item.get("battle_usage"),
                               "onPokemon": (item.get("battle_usage") == 1
                                             if item.get("battle_usage") is not None
                                             else key == "items")}))
        return table

    def run(self, args: list) -> str:
        self._requireBattle()
        self._chooseAction(ACTION_RUN)
        return "tried to run from the battle"

    # ---- memory and planning ----------------------------------------------

    def note(self, args: list) -> str:
        if self.memory is None:
            raise ActionError("memory is disabled for this run")
        text = " ".join(args).strip()
        if len(text) < 4:
            raise ActionError("write a whole sentence worth remembering, "
                              "e.g. `note the gym door is on the west side`")
        self.memory.note(text, self.turn)
        return f"wrote it down: \"{text}\""

    def unnote(self, args: list) -> str:
        """Drop the model's notes that contain its words (notes.drop)."""
        if self.memory is None:
            raise ActionError("memory is disabled for this run")
        try:
            return notes.drop(self.memory, " ".join(args))
        except ValueError as exc:
            raise ActionError(str(exc)) from exc

    def _metTrainers(self) -> set:
        """Roster keys the player has met: beaten (the game's trainer flags) or lost to (the memory's losses).
        An unmet trainer's team is not something a player knows, so `check` never reads one out."""
        roster = self.roster
        if roster is None:
            return set()
        everyone = [(t, t) for t in roster.ids()]
        beaten = self.nav.beatenTrainers()
        met = {t for t, _ in everyone if beaten and beaten.intersection((roster.get(t) or {}).get("ids") or [])}
        for name in (self.memory.data.get("losses") if self.memory else None) or {}:
            if hit := _bestMatch(name, everyone):
                met.add(hit[1])
        return met

    def check(self, args: list) -> str:
        if self.roster is None or self.data is None:
            raise ActionError("the battle calculator isn't loaded")
        met = self._metTrainers()
        known = [(t, t) for t in self.roster.ids() if t in met]
        if not known:
            raise ActionError("you have not met a trainer yet: `check` works on one you have beaten or lost to")
        if not args:
            raise ActionError(f"check needs a trainer: "
                              f"{', '.join(t for t, _ in known)}")
        hit = _bestMatch(" ".join(args), known)
        if hit is None:
            raise ActionError(f"I have no notes on {' '.join(args)!r}. "
                              f"Known: {', '.join(t for t, _ in known)}")
        trainerId = hit[1]
        obs = self.observation
        party = (obs.state.get("party") if obs else None) or []
        starter = self.memory.starter if self.memory else ""
        team = self.roster.team(trainerId, variant=starter)
        if not team and self.roster.varies(trainerId):
            raise ActionError(f"{trainerId}'s team depends on which starter you "
                              f"took, and I haven't recorded the one for yours")
        heals = bagHeals(obs.state.get("bag") if obs else None, self.healAmounts())
        cures = bagCures(obs.state.get("bag") if obs else None, self.itemEffects)
        foeItems = trainerHeals(self.roster.items(trainerId), self.healAmounts())
        alone = self.roster.alone(trainerId)
        report = assess(self.data, party, team, heals=heals, book=self.moveBook, cures=cures, foeItems=foeItems,
                        alone=alone)
        entry = self.roster.get(trainerId) or {}
        money = int(((obs.state if obs else {}).get("player") or {}).get("money") or 0)
        ways = (waysToReady(self.data, party, team, heals, self.moveBook, obs.marts if obs else [], money,
                            self.itemHeals, friendlyMapName, cures, foeItems, alone)
                if report["verdict"] != "ready" else None)
        return describeReadiness(report, entry.get("name") or trainerId, ways=ways)

    # ---- the naming keyboard ----------------------------------------------

    def name(self, args: list) -> str:
        """Hand a name to the keyboard driver, which types and confirms it."""
        obs = self.observation
        if obs is None or not obs.namingOpen:
            raise ActionError("nothing is asking for a name right now")
        wanted = " ".join(args).strip()
        if not wanted:
            raise ActionError("name needs the name to type, e.g. `name sprout`")
        if clash := self.names.clash(obs.state, wanted, offmap.heldNames(self.client)):
            raise ActionError(clash)
        try:
            result = Keyboard(self.client).enter(wanted)
        except NamingError as exc:
            raise ActionError(str(exc))
        note = f" ({result['note']})" if result["note"] else ""
        if not result["confirmed"]:
            return (f"typed {result['name']!r}{note}, but the keyboard is still "
                    f"open - check the screen and press A to accept it")
        self.names.add(result["name"])
        return f"named it {result['name']!r}{note} and confirmed"

    # ---- learning a move --------------------------------------------------

    # How many nudges the five-row move list gets before we give up on aiming
    # it. Four is the furthest any row can be from any other once the wrap is
    # used, so this is one spare tap, not a search.
    AIM_TRIES = 5

    def forget(self, args: list) -> str:
        """Delete one of the four old moves so the new one can be learned.

        The one command in here that cannot be taken back, so it is the one that
        refuses to guess. The move list wraps in both directions, which means
        counting taps from an assumed starting row - the way every other menu in
        this file is driven - would be a guess that deletes a Pokemon's best
        attack and reports success. The cursor is readable in RAM, so this aims
        by reading, checks it arrived, and only then presses A.
        """
        obs = self.observation
        pending = obs.learn if obs is not None else None
        if pending is None or pending.stage != "list":
            raise ActionError("the move list is not open, so there is nothing "
                              "to forget yet")

        names = ", ".join(m["name"] for m in pending.known)
        if not args:
            raise ActionError(f"forget needs a move name: {names}")

        table = [(m["name"], m["slot"]) for m in pending.known]
        wanted = " ".join(args)
        hit = _bestMatch(wanted, table)
        if hit is None:
            # Naming the new move is a plausible way to mean "don't learn it",
            # and it is one row down from the four that get deleted - so say
            # which command does that rather than aiming at row five.
            if _bestMatch(wanted, [(pending.offeredName, 0)]) is not None:
                raise ActionError(
                    f"{pending.offeredName} is the move being offered, not one "
                    f"you can delete - use `keep` to turn it down")
            raise ActionError(f"{wanted!r} is not one of the four moves it "
                              f"knows ({names})")
        name, slot = hit

        landed = self._aimList(slot)
        if landed != slot:
            raise ActionError(f"could not get the cursor onto {name} (row "
                              f"{slot + 1}) - it is on row {landed + 1}. "
                              f"Nothing was deleted; try again")

        # Recorded before the press, so next turn can check the party rather
        # than believe this sentence.
        self.lastForget = {"species": pending.species,
                           "forgot": name,
                           "learned": pending.offeredName}
        if not self._confirmList():
            return (f"aimed at {name} and pressed A, but the move list is "
                    f"still on screen, so nothing may have been deleted - the "
                    f"next report will say which moves it actually has")
        return (f"deleting {name} and learning {pending.offeredName} - the "
                f"next report will confirm which moves it actually has")

    def keep(self, args: list) -> str:
        """Back out of the move list without deleting anything.

        B here is not "cancel and come back later" - it opens the "Stop
        learning X?" question, which is a real fork with a real YES. So this
        says what is now on screen instead of claiming the matter is settled.
        """
        obs = self.observation
        pending = obs.learn if obs is not None else None
        if pending is None or pending.stage != "list":
            raise ActionError("the move list is not open")
        self._menuTap("B")
        return (f"backing out of the move list - the game will now ask whether "
                f"to stop learning {pending.offeredName}. Answer `yes` to keep "
                f"the current four moves")

    # A confirm fired straight after a cursor move is eaten. The move list
    # redraws for a few frames after each nudge, and the A that lands in that
    # window does nothing at all - measured: aiming at GROWL and pressing A one
    # MENU_TAP_DELAY later left the list open with the cursor sitting on the
    # right row, which reads from the outside exactly like a confirm that was
    # ignored on purpose. So the confirm waits longer than a menu tap, and then
    # checks that the screen actually left the list rather than assuming.
    LIST_SETTLE = 0.45
    CONFIRM_TRIES = 3

    def _confirmList(self) -> bool:
        """Press A on the move list until the list is no longer on screen."""
        for _ in range(self.CONFIRM_TRIES):
            self._gameSleep(self.LIST_SETTLE)
            self._menuTap("A")
            if self._leftMoveList():
                return True
        return False

    def _leftMoveList(self, tries: int = 8) -> bool:
        """Has the summary screen closed? callback2 answers outright."""
        for _ in range(tries):
            self._gameSleep(self.LIST_SETTLE / 3)
            try:
                if game.screen(self.client).get("callback2") != SUMMARY_CALLBACK:
                    return True
            except (MGBAError, ValueError):
                return False
        return False

    def _aimList(self, row: int) -> int:
        """Walk the five-row move cursor to `row`, reading it after each nudge.

        Returns where the cursor actually ended up, which the caller is
        expected to check. The list wraps, so the shortest way round is
        sometimes up and sometimes down; working that out is cheap and being
        wrong about it is not.
        """
        for _ in range(self.AIM_TRIES):
            now = readCursor(self.client)
            if now == row:
                return now
            down = (row - now) % CURSOR_ROWS
            up = (now - row) % CURSOR_ROWS
            self._menuTap("DOWN" if down <= up else "UP")
        return readCursor(self.client)

    # ---- yes/no questions -------------------------------------------------

    # How many nudges to give the cursor before giving up on moving it. Two
    # options means one press should do it; the budget is for a dropped tap, not
    # for a menu that turns out to be longer than we thought.
    CURSOR_TRIES = 3

    def yes(self, args: list) -> str:
        return self._answer("yes")

    def no(self, args: list) -> str:
        return self._answer("no")

    def _answer(self, wanted: str) -> str:
        """Put the cursor on one option and press A.

        Written as move-check-move rather than "press UP, then A" on purpose.
        Whether this menu's cursor wraps from YES round to NO is a fact about
        the ROM that we would be taking on trust, and being wrong about it gives
        exactly the failure this whole change exists to prevent - a confident
        answer of the opposite thing, with a result string saying it went fine.
        Reading the cursor back after each nudge costs a screenshot and needs to
        trust nothing.
        """
        obs = self.observation
        if obs is None or not obs.choiceOpen:
            raise ActionError("there is no YES/NO question on screen; "
                              "`yes` and `no` only answer one of those")

        menu = self._readChoice()
        if menu["choice"] is None:
            raise ActionError("a YES/NO menu is up but I cannot tell which "
                              "option the cursor is on - use `press up` or "
                              "`press down`, then look at the screenshot")

        moved = 0
        while menu["choice"] != wanted and moved < self.CURSOR_TRIES:
            self._menuTap("UP" if wanted == "yes" else "DOWN")
            moved += 1
            menu = self._readChoice()
            if not menu["open"]:
                # The menu closed while we were aiming at it. Something else
                # answered the question, and saying so is better than pressing A
                # into whatever replaced it.
                raise ActionError("the YES/NO menu closed before I could answer "
                                  "- check the screenshot for what is up now")

        if menu["choice"] != wanted:
            raise ActionError(f"could not get the cursor onto {wanted.upper()} "
                              f"- it is still on {str(menu['choice']).upper()}")

        self._menuTap("A")
        # A menu answer can start a cutscene, open a keyboard or do nothing
        # visible, so the cache of which way we are facing is no longer sound -
        # the same reasoning as `press`.
        self.nav.facing = None
        return f"answered {wanted.upper()}"

    # ---- list menus -------------------------------------------------------

    def pick(self, args: list) -> str:
        """Put the cursor on one line of the list menu up (menus.read) and press A, as _answer does for YES/NO."""
        menu = self._readMenu()
        if menu is None:
            raise ActionError("there is no list menu on screen; `pick` only chooses a line in one")
        lines, query = menu["lines"], _menuWords(" ".join(args))
        if not query:
            raise ActionError("pick needs a line's words or number, e.g. `pick 2`")
        if query.isdigit():
            want = int(query) - 1
            if not 0 <= want < len(lines):
                raise ActionError(f"the menu has {len(lines)} lines; pick a number from 1 to {len(lines)}")
        else:
            found = [i for i, t in enumerate(lines) if _menuWords(t) == query] or \
                [i for i, t in enumerate(lines) if t and query in _menuWords(t)]
            if len(found) != 1:
                which = "more than one line" if found else "no line"
                raise ActionError(f"{which} of the menu matches {' '.join(args)!r}: {menus.describe(menu)}. "
                                  f"Pick by words from one line, or by its number")
            want = found[0]
        for _ in range(len(lines) + self.CURSOR_TRIES):
            if menu["cursor"] == want:
                break
            self._menuTap("DOWN" if want > menu["cursor"] else "UP")
            menu = self._readMenu()
            if menu is None or len(menu["lines"]) != len(lines):
                raise ActionError("the menu closed before I could pick - check the screenshot for what is up now")
        if menu["cursor"] != want:
            raise ActionError(f"could not get the cursor onto line {want + 1} - it is still on line "
                              f"{menu['cursor'] + 1}")
        name = f'"{lines[want]}" (line {want + 1})' if lines[want] else f"line {want + 1}"
        return f"picked {name}" + self.press(["a"]).removeprefix("pressed A")

    def _readChoice(self, inBattle: bool | None = None) -> dict:
        """The YES/NO menu from RAM: menus.read on the map, the battle's own cursor in a battle.
        inBattle: the turn's observation's answer, so a snapshot-driven turn needs no state dict read."""
        if self.client is None:
            return {"open": False, "choice": None}
        try:
            if inBattle is None:
                inBattle = bool(game.state(self.client, rom=_rom()).get("in_battle"))
            if inBattle:
                return battleChoice(self.client)
            menu = menus.read(self.client)
        except (MGBAError, ValueError, IndexError, struct.error):
            return {"open": False, "choice": None}
        if menu is None or menu["lines"] != YES_NO_LINES:
            return {"open": False, "choice": None}
        return {"open": True, "choice": ("yes", "no")[menu["cursor"]]}

    def _readMenu(self, inBattle: bool | None = None) -> dict | None:
        """The list menu up from RAM (menus.read), or None: none up, a battle (its menus are not sMenu's), or RAM unread.
        inBattle: the turn's observation's answer, so a snapshot-driven turn needs no state dict read."""
        try:
            if inBattle is None:
                inBattle = bool(game.state(self.client, rom=_rom()).get("in_battle"))
            if inBattle:
                return None
            return menus.read(self.client)
        except (MGBAError, ValueError):
            return None

    # ---- misc -------------------------------------------------------------

    def wait(self, args: list) -> str:
        seconds = 1.0
        if args:
            match = re.search(r"\d+(\.\d+)?", args[0])
            if match:
                seconds = max(0.1, min(5.0, float(match.group())))
        self._gameSleep(seconds)
        return f"waited {seconds:g}s"

    # ---- dispatch ---------------------------------------------------------

    def execute(self, verb: str, args: list) -> str:
        # before a refusal below, or PlayerAI._recordMove and _setPursuit read the last command's walk as this one's
        self.lastRefused, self.lastTarget, self.lastStatus = None, "", ""
        method = getattr(self, verb, None)
        if method is None:
            raise ActionError(f"unknown command {verb!r}")
        self._requireContext(verb)
        self.lastForget, self.battleSaid, self.autoPresses = None, [], 0
        reading = self._battleReading()
        before, fought = reading["text"], reading["in_battle"]
        page = (reading["pages"][reading["shown"]]
                if reading["pages"] and reading["shown"] is not None else "")
        back = ""
        if verb in LEAVES_TRAINING and (self.trainLead or self.trainTeam):
            self.trainTeam = None
            if not fought and (self.observation is None or self.observation.context == "overworld"):
                back = self._restoreLead()
        try:
            out = method(args)
        except ActionError as exc:
            if back:
                raise ActionError(f"{exc} ({back.strip()})") from exc
            if self.battleSaid:
                raise ActionError(f"{exc}{self._battleSaidLine()}") from exc
            raise
        out = back + out + (self._battleSaidLine() if self.battleSaid else "")
        return self._watchBattle(self._throughChallenge(self._throughNurse(out)), before, page, fought)

    def _throughNurse(self, out: str) -> str:
        """The nurse's box up: press A through it to its end, quoting each message. A on her question answers YES, only
        with the cursor on it: a heal costs nothing. As in _throughChallenge, one A per read, never on a printing page,
        then a wait for a change, which waits out the heal under her unchanged page (dialog.awaitChange)."""
        if self.client is None or self._inBattle() or not self._facingNurse():
            return out
        client, said, taps = self.client, [], 0
        printing = self._gameDeadline(BOX_WAIT)
        while self.autoPresses < AUTO_A_PRESSES and dialog.Conversation.fieldByte(client):
            state = dialog.boxState(client)
            if state in ("printing", "") and not printing():  # "": her next message not drawn yet
                time.sleep(MENU_TAP_DELAY)
                continue
            if state not in ("waiting", "shown", "question"):
                break
            if state == "question" and (menus.read(client) or {}).get("cursor") != 0:
                break  # the model moved the cursor off YES: the answer is theirs
            words = " ".join((game.screen(client).get("dialog_text") or "").split())
            if words and words not in said and f'"{words}"' not in out:
                said.append(words)
            mark = dialog.boxMark(client)
            client.tap("A", MENU_TAP_FRAMES)
            self.autoPresses, taps = self.autoPresses + 1, taps + 1
            dialog.awaitChange(self, mark, True)
            printing = self._gameDeadline(BOX_WAIT)
        if not taps:
            return out
        out = re.sub(re.escape(dialog.YES_NO).replace(re.escape("{cursor}"), ".*?"), "", out)  # answered now
        if said:
            out += dialog.SAID + " / ".join(f'"{w}"' for w in said)
        if dialog.Conversation.fieldByte(client):
            return out + f" - I pressed A {taps} time(s) through the nurse's words but her box is still up: it is yours"
        return out + f" - I pressed A {taps} time(s) through the nurse's words; her box is gone"

    def _facingNurse(self) -> bool:
        """A script's box is up and the player faces the nurse, across her counter."""
        client = self.client
        try:
            if client is None or not dialog.Conversation.fieldByte(client):
                return False
            player = game.state(client, rom=_rom()).get("player") or {}
        except (MGBAError, ValueError):
            return False
        ram = (player.get("map_bank"), player.get("map_number"), player.get("x"), player.get("y"))
        if None in ram:
            return False
        ahead = npcs.faced(npcs.read(client, ram), ram, npcs.playerFacing(client))
        return ahead is not None and ahead.gfx == NURSE

    def _throughChallenge(self, out: str) -> str:
        """A trainer's challenge box up on the map: press A through it into the battle, quoting it.

        Only a box that is sure to start a battle: its words are the ROM intro of an unbeaten trainer on this map.
        The game's last talked id is no witness, since it outlives the talk. As in battle (_turnPage), one A per
        read, only on a page waiting for A, then a wait for a change: never on a question, a menu or a page printing."""
        if (self.client is None or self._inBattle() or dialog.battleStarting(self.client)
                or not (said := self._challengeWords())):
            return out
        client, started, taps = self.client, False, 0
        printing = self._gameDeadline(BOX_WAIT)
        while self.autoPresses < AUTO_A_PRESSES:
            if dialog.battleStarting(client) or self._inBattle():
                started = True
                break
            state = dialog.boxState(client)
            if state == "printing" and not printing():
                time.sleep(MENU_TAP_DELAY)
                continue
            if state not in ("waiting", "shown"):  # a challenge's last page waits for A in its script: "shown"
                break
            mark = dialog.boxMark(client)
            client.tap("A", MENU_TAP_FRAMES)
            self.autoPresses, taps = self.autoPresses + 1, taps + 1
            expired, printing = self._gameDeadline(PAGE_TURN_WAIT), self._gameDeadline(BOX_WAIT)
            while not expired():
                time.sleep(MENU_TAP_DELAY)
                if (dialog.battleStarting(client) or self._inBattle() or not dialog.Conversation.fieldByte(client)
                        or dialog.boxMark(client) != mark):
                    break
        obs = self.observation
        if f'"{said}"' not in out and not (obs is not None and obs.dialogOpen
                                           and " ".join((obs.dialogText or "").split()) == said):
            out += f'{dialog.SAID}"{said}"'
        if started:
            return out + (" - a battle started" if "a battle started" not in out else "")
        if taps:
            return out + (f" - I pressed A {taps} time(s) through the trainer's challenge but no battle started: "
                          "the box is yours")
        return out

    def _challengeWords(self) -> str:
        """The words of the box up on the map when they are an unbeaten trainer's challenge here, else ""."""
        client = self.client
        try:
            if not dialog.Conversation.fieldByte(client):
                return ""
            player = game.state(client, rom=_rom()).get("player") or {}
            said = " ".join((game.screen(client).get("dialog_text") or "").split())
        except (MGBAError, ValueError):
            return ""
        maps, beaten = rommaps.load(), self.nav.standingTrainers()
        bank, number = player.get("map_bank"), player.get("map_number")
        if not said or maps is None or beaten is None or bank is None or number is None:
            return ""
        texts = (text for trainer, words in rommaps.challenges(maps.rom, bank, number).items() if trainer not in beaten
                 for text in words)
        # {VAR} is a name the game fills in: the player's, the rival's
        return said if any(re.fullmatch(".+?".join(map(re.escape, text.split("{VAR}"))), said) for text in texts) else ""

    def _battleSaidLine(self) -> str:
        said = " / ".join(f'"{t}"' for t in self.battleSaid)
        return f" (before that {BATTLE_SAID}{said})"

    def _inBattle(self) -> bool:
        try:
            return game.in_battle(self.client)
        except (MGBAError, ValueError, AttributeError):
            return False

    def _battleReading(self) -> dict:
        """Whether a battle holds the screen, its text, pages and cursors: one READ, not five.

        A battle-menu press is timed: the pre-checks, two marks and the watch used to read the party and bag
        three times over and the message buffer four times to learn this.
        """
        empty = {"in_battle": False, "callback2": "", "text": "", "pages": [], "shown": None,
                 "cursor": None, "raw": b""}
        if self.client is None:
            return empty
        specs = (addresses.SNAPSHOT_SPECS["gmain"],
                 f"0x{BATTLE_TEXT:08X}:0x{BATTLE_TEXT_LEN:X}",
                 f"0x{TEXT_PRINTER_CHAR:08X}:4",
                 f"0x{BATTLE_CURSORS:08X}:8")
        try:
            blob = self.client.read(specs)
        except (MGBAError, ValueError):
            return empty
        at = addresses.GMAIN_BYTES
        screen = game.screen_from_gmain(blob[:at])
        raw = blob[at:at + BATTLE_TEXT_LEN]
        printerAt = int.from_bytes(blob[at + BATTLE_TEXT_LEN:at + BATTLE_TEXT_LEN + 4], "little")
        cursors = blob[at + BATTLE_TEXT_LEN + 4:at + BATTLE_TEXT_LEN + 12]
        pages, shown = battlePagesAt(raw, printerAt) if screen.in_battle else ([], None)
        return {"in_battle": screen.in_battle,
                "callback2": screen.callback2,
                "text": battleTextAt(raw) if screen.in_battle else "",
                "pages": pages,
                "shown": shown,
                "cursor": (cursors[0], cursors[4]) if len(cursors) >= 8 else None,
                "raw": raw,
                "printerAt": printerAt}

    def _watchBattle(self, out: str, before: str, page: str = "", fought: bool = False) -> str:
        """The messages that print after the command, until the battle waits for input: each is quoted.

        A page that waits for A (its buffer has a page break or ends in PAUSE_UNTIL_PRESS; one that moves on by itself
        has neither) is pressed past
        (_turnPage), up to AUTO_A_PRESSES. Waits: "What will X do?", a menu over the battle, a question, the move menu,
        or the battle over. `before` is the battle
        text when the command began: a move menu the command started on is open, not the one A just left. `page` is the
        page on screen then: it stays in the buffer while a menu opens over it (YES opens the party menu over its
        question), so it is not news until a different page has shown. `fought`: the command began in a battle, so a
        battle flag that drops by the end of the watch is that battle over."""
        if self.client is None:
            return out
        heard: list[str] = []
        expired, quiet, last, ended = self._gameDeadline(BATTLE_WATCH), self._gameDeadline(MOVE_MENU_QUIET), None, False
        while not expired():
            try:
                reading = self._battleReading()
                if not reading["in_battle"]:
                    # the A on a challenge's last page returns before in_battle is set, while the battle fades in
                    if not fought and dialog.battleStarting(self.client):
                        time.sleep(MENU_TAP_DELAY)
                        continue
                    ended = True
                    break
                menu = battleMenu(reading["callback2"])
                text, raw = reading["text"], reading["raw"]
                pages, shown = reading["pages"], reading["shown"]
            except (MGBAError, ValueError):
                break
            if menu or (menu == "" and text.startswith("What will")):
                break
            if menu == "" and text.startswith("TYPE/"):
                if before.startswith("TYPE/"):
                    break
                if text != last:
                    quiet = self._gameDeadline(MOVE_MENU_QUIET)
                elif quiet():
                    break
            elif menu == "" and pages:
                said = pages[0 if shown is None else shown]
                if said != page:
                    page = ""
                    # the prompt can print between the text's read and the pages'
                    if said not in heard and f'"{said}"' not in out and not said.startswith("What will"):
                        heard.append(said)
                end = raw.find(BATTLE_TEXT_END)
                # a message is in the buffer a moment before the printer starts on it, and the report then sees no page
                body = raw[:len(raw) if end < 0 else end]
                # A question waits for the model: an auto A answers YES. The cursor can draw a moment after the
                # page's words, so the words ending in "?" (and the change offer's script bytes) say it sooner.
                asks = (yesNoWaiting(self.client) or (said or "").rstrip().endswith("?")
                        or changeOffer(self.client, menu) == "question")
                if shown is not None and (PAGE_BREAK in body or body.endswith(PAUSE_UNTIL_PRESS) or asks):
                    if asks:
                        # battleChoice calls the question up only once its text has printed
                        if not self.client.peek(dialog.PRINTER_IDLE, 1)[0] or self.autoPresses >= AUTO_A_PRESSES:
                            break
                    elif self.autoPresses >= AUTO_A_PRESSES:
                        break
                    elif said and self._pagePrinted():  # empty: the moment right after a tap
                        self._turnPage()
                        expired = self._gameDeadline(BATTLE_WATCH)
                        continue
            last = text
            time.sleep(MENU_TAP_DELAY)
        if heard:
            out += f" - then {BATTLE_SAID}" + " / ".join(f'"{t}"' for t in heard)
        if fought and ended and "battle is over" not in out:
            out += " - the battle is over"
        return out

    def _requireContext(self, verb: str):
        """Refuse a command the report did not offer this turn.

        The command list in the prompt has always been filtered by context, but
        nothing enforced it, so the filter was advice - and a model that ignores
        advice got the command run anyway. That is not a harmless disagreement:
        `bag` on a naming screen is LEFT UP RIGHT A RIGHT RIGHT A sent into a
        keyboard, which types two letters of a nickname and reports back that it
        threw a Poke Ball. Six turns of that is a Caterpie called TUNOIJDEXM and
        a model with no way to work out why the ball count never moved.

        So the menu and the dispatcher now read the same table. What the model
        is told it can do is exactly what it can do, and being wrong costs it
        one turn and an explanation instead of a Pokemon's name.
        """
        obs = self.observation
        if obs is None:
            return          # manual console before the first observation
        command = next((c for c in COMMANDS if c.name == verb), None)
        if command is None or command.context == "listmenu" or obs.offers(command):
            return  # a listmenu command reads the menu itself and says why when none is up
        raise ActionError(f"`{verb}` is not something you can do right now: "
                          f"{CONTEXT_REFUSALS[obs.context]}")


# A press that turned the player in place: the controls answered.
TURNED = " - you turned to face "
