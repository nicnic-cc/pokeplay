"""
player_ai.py - the harness that lets a local LLM actually play Pokemon Leaf Green.

This is the top of the stack. Everything below it already works and is left
alone; this file's whole job is to turn the three tool modules into something a
small local model can drive:

    mGBA/mgba_client.py        buttons, screenshots, GAME_STATE
    locationTracking/          where am I, and how do I walk to X
    battle/                    what will each of my moves actually do
    objectives.py              what am I supposed to be doing, and how far in

One turn of the loop is:

    screenshot -> game state -> location fix -> (battle: damage table)
        -> advance the walkthrough if the game says an objective is done
        -> render it all as a compact report -> ask the model
        -> parse one command out of the reply -> execute it -> remember it

Three design notes worth reading before changing anything:

* No JSON tool calling. Gemma's chat template has no tool-call slot, and the
  combination "images + tools" is the least reliable corner of every local
  runtime. So the tool surface is a one-line text grammar (`goto viridian city`,
  `use ember`, `press a 2`) and the parser is deliberately forgiving - it
  fuzzy-matches the verb, fuzzy-matches the argument against the names actually
  on offer this turn, and retries with a correction before it gives up. A 12B
  model gets a grammar right far more often than it gets a JSON schema right.

* The command list in the prompt is generated from the same table that
  dispatches it, and is filtered to what is legal right now (battle commands
  only appear in battle). Documentation that can't drift, and a smaller menu to
  choose from, which is most of the battle with a small model.

* A goal set on the map survives the battle that interrupts it. The report is
  written from the present tense of the screen, and a battle replaces the whole
  screen - so the walk that led into it is remembered separately (Pursuit) and
  shown again in the battle, loudest when the Pokemon on screen is the one the
  player went out to catch. Without that, "catch a pidgey" reliably dies at the
  first wild encounter, which is the one it asked for.

* Progress is measured, never asserted. objectives.json says what "done" means
  for the current objective as a condition over the game state, and the harness
  advances the moment RAM agrees - the model is never asked whether it has
  finished, because a model asked that says yes. What the model does own is
  memories.json, which it writes with `note`, and which is what stops it
  rediscovering the same locked door every twenty turns.

Usage:
    python player_ai.py                 # play: loop until Ctrl-C
    python player_ai.py once            # a single turn, then stop
    python player_ai.py manual          # drive the tool layer by hand, no LLM
    python player_ai.py dry-run         # ask the model, print, execute nothing
    python player_ai.py gui             # play, with a pause/request console
                                         # (operator_gui.py) alongside the terminal
    python player_ai.py --goal "get to Pewter City and beat Brock"
    python player_ai.py --no-objectives # play with no walkthrough at all
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import io
import json
import re
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE / "mGBA", HERE / "battle", HERE / "locationTracking"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import dialog
import follow
import gametime
import menus
import notes
import npcs
import offmap
import ollama
import rommaps
import teach as teaching
import tiles
from damage_calc import GameData
from gametime import FPS
from live_calc import (
    Session,
    Snapshot,
    build_rows,
    ko_text,
    move_names,
    print_matchup,
)
from matchup import (
    Roster,
    assess,
    levelsNeeded,
)
from matchup import (
    describe as describeReadiness,
)
from matchup import (
    summarize as summarizeReadiness,
)
from mgba_client import BUTTONS, MGBAClient, MGBAError
from move_learn import (
    BATTLE_TEXT,
    BATTLE_TEXT_LEN,
    CURSOR_ROWS,
    PAGE_BREAK,
    SUMMARY_CALLBACK,
    TEXT_PRINTER_CHAR,
    LearnError,
    MoveBook,
    battlePages,
    battleText,
    pendingLearn,
    readCursor,
)
from move_learn import TEXT_END as BATTLE_TEXT_END
from move_learn import (
    rank as rankLearn,
)
from move_learn import (
    report as learnReport,
)
from naming_screen import Keyboard, NamingError, currentName
from naming_screen import isOpen as namingScreenOpen
from navigator import Navigator
from objectives import (
    Memory,
    ObjectiveBook,
    mapKey,
    readSetFlags,
    renderObjective,
)
from offmap import INTRO_RAM, WHITEOUT_CB2, ramOf
from pathfinder import BLOCKED, RETURN_TARGET, WALK_THROUGH_OBJECT_CATEGORIES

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
# a result that quotes the battle keeps all its words in the history: the model reads every page the harness passed
BATTLE_SAID = "the battle said: "
# EXT_CTRL_CODE_PAUSE_UNTIL_PRESS: a trainer's defeat line waits for A with it and no page break (LeafGreen v1.1)
PAUSE_UNTIL_PRESS = bytes([0xFC, 0x09])
BATTLE_MOVED = "the battle moved on: "
# a refused battle command read as its move missing, and the model pressed A and attacked a turn late
NOTHING_USED = "nothing was used: no move, item or switch"
# The harness presses A itself on a battle page that only waits for A, and quotes it. After an A it waits this long
# for a different page or the battle's end: the last page's A fades the battle out for 1.3-1.7 s while every reader
# still says "same page, waits for A", and an A then lands on the map. Only the level-up stats window keeps the same
# page past it (LeafGreen v1.1).
PAGE_TURN_WAIT = 2.5
AUTO_A_PRESSES = 12  # per command; past it the page is the model's
BACK_OUT_PRESSES = 4  # B taps a battle command spends: messages, then menus (summary, party menu, back to the action menu)
BAG_MENU_DELAY = 0.5  # USE / CANCEL opens after the item text redraws
STRUGGLE_TEXT = 1.0  # "<name> has no moves left!" prints before it takes A
SWITCH_WAIT = 8.0  # the one out is called back and the new one sent out within this

# How many characters of an open text box the report quotes: all mgba_server.lua's readDialogText reads.
DIALOG_TEXT_CAP = 512

# Battle menus are 2x2 grids whose cursor persists between turns, so "press A
# twice to attack" is not reliable - you might attack with whatever you picked
# last turn. The cursor movement is clamped rather than wrapping (DPAD_LEFT is
# ignored in the left column, DPAD_UP in the top row), which gives us a free
# reset: LEFT then UP lands on slot 0 from anywhere. Every battle action below
# normalises that way first and then walks to the slot it wants.
#
#   action menu:  FIGHT 0  BAG 1        move menu:  slot0  slot1
#                 POKEMON 2 RUN 3                   slot2  slot3
ACTION_FIGHT, ACTION_BAG, ACTION_POKEMON, ACTION_RUN = 0, 1, 2, 3
ACTION_NAMES = ("FIGHT", "BAG", "POKEMON", "RUN")
# A Safari battle's menu is BALL BAIT / ROCK RUN on the same cursor (pokefirered battle_controller_safari.c), so
# FIGHT's taps throw a ball there: gBattleTypeFlags' BATTLE_TYPE_SAFARI tells the two apart.
BATTLE_TYPE_FLAGS, BATTLE_TYPE_SAFARI = 0x02022B4C, 0x80
SAFARI_ACTIONS = (("SAFARI BALL", ACTION_FIGHT), ("BAIT", ACTION_BAG), ("ROCK", ACTION_POKEMON))
SAFARI_VERBS = ("bag", "run")
# gNumSafariBalls (u8), then gSafariZoneStepCounter (u16). The steps count down from 600 only while the Safari is
# on, and both drop to 0 as it ends (pokefirered src/safari_zone.c), so steps above 0 means the player is in it.
SAFARI_COUNTS = 0x02039994
EDGE_WORDS = {"Up": "above", "Down": "below", "Left": "left of", "Right": "right of"}

# gActionSelectionCursor and gMoveSelectionCursor, 4 bytes each, one per battler
# (LeafGreen v1.1, measured live). Each keeps its slot while its menu is hidden,
# so the one that changed on a tap is the menu on screen.
BATTLE_CURSORS = 0x02023FF8

# Screens a battle opens over itself, by callback2 (LeafGreen v1.1). The battle
# message buffer does not change under them, so only the screen id shows them.
PARTY_SCREEN = "0811EBF1"  # the party menu's callback2, in battle and on the map
BATTLE_MENUS = {"08107F31": "bag", PARTY_SCREEN: "party menu",
                SUMMARY_CALLBACK: "summary screen"}
BATTLE_MAIN = "08011115"

# callback2 while the player is on the map or fading to or from it, and while a battle starts
# (LeafGreen v1.1, mGBA/screens.json). Any other id held through a fade, out of battle, is a
# full screen over the map, where walking does nothing and only buttons work.
FIELD_SCREENS = frozenset({
    "080565C9", "0805681D", "08056761", "08056731", "080C9BE5", "080567F1", "080568BD",
    "080568F5", "08056659", WHITEOUT_CB2,
    "080565BD", "0800FDB1", "0801051D", BATTLE_MAIN, "080777FD"})
YES_NO_LINES = ["YES", "NO"]


INTRO_SPEECH = "0812EB61"  # callback2 through Oak's speech (tests/states/intro_oak)
BATTLE_YES_NO = 0x02023E83  # gBattleCommunication[CURSOR_POSITION]: 0 on YES, 1 on NO (pokefirered Cmd_yesnoboxlearnmove)


def ramBox(client, callback2, inBattle: bool) -> str | None:
    """dialog.boxState where window 0 is the message box: on the map and in Oak's speech. A full screen has none
    (""). None in a battle, whose report reads its own text, and when RAM is unread."""
    if inBattle:
        return None
    if callback2 in FIELD_SCREENS or callback2 == INTRO_SPEECH:
        return dialog.boxState(client)
    return ""


# The full screens the model can open from START or a PC, measured from each: what to call it, and
# how to leave it. Each closes with B; the box's first B asks "Continue BOX operations?", and B
# answers NO.
FIELD_MENUS = {
    "0808CDAD": ("the PC's POKéMON Storage box",
                 "B, then B again at \"Continue BOX operations?\" closes it"),
    "08102525": ("the POKéDEX", "B closes it"),
    PARTY_SCREEN: ("the party menu", "B closes it"),
    SUMMARY_CALLBACK: ("a Pokemon's summary", "B goes back to the party menu, and B again closes that"),
    "08107F31": ("the bag", "B closes it"),
    "08089059": ("the TRAINER CARD", "B closes it"),
    "08088345": ("the OPTION screen", "B closes it"),
}
# gPaletteFade (pokefirered.sym; its EWRAM matches v1.1's): the top bit of its 8th byte is set from the
# frame a press starts a fade, while callback2 still names the screen the fade leaves.
PALETTE_FADE = 0x02037AB8
MENU_ESCAPE_TURNS = 5  # turns on one of FIELD_MENUS before the harness presses B out of it itself
MENU_ESCAPE_PRESSES = 8
MENU_CLOSE = 1.5  # B to the map's callback2: ~0.7 s measured, the box's ~0.6 s after its NO
INPUT_QUIET = 0.4  # the PC's menu starts its fade-in ~0.25 s after callback2 reaches the map
# The party menu in battle lists the party in battle order, the one out first,
# while GAME_STATE's party keeps the save's order. gBattlePartyCurrentOrder
# holds that order: 3 bytes, one party index per nibble, high nibble first
# (01 23 45 at the start of a battle, 10 23 45 after slot 1 and 2 swap).
BATTLE_PARTY_ORDER = 0x0203B0DC
# gBattlerPartyIndexes[0], u16: the party slot the player's battler is. gBattlePartyCurrentOrder is only
# brought up to date when the party menu opens (it still read 10 23 45 with slot 0 out, before the menu).
BATTLER_PARTY_INDEX = 0x02023BCE
# gBattleMons[0].status2, the player's battler: confusion and infatuation, which
# GAME_STATE's status leaves out (pokefirered include/constants/battle.h).
BATTLER_STATUS2 = 0x02023BE4 + 0x50
STATUS2_CONFUSION, STATUS2_INFATUATION = 0x7, 0xF0000


# gPartyMenu.action (LeafGreen v1.1, measured): PARTY_ACTION_SEND_OUT on the party menu a faint or
# Baton Pass opens, where B only buzzes (pokefirered HandleChooseMonCancel). It outlives the menu.
PARTY_MENU_ACTION, PARTY_ACTION_SEND_OUT = 0x0203B0A0 + 11, 1
SEND_OUT_HINT = ("the game is asking who goes out next, and B does not close it - "
                 "`switch <name>` sends one out")


def battleMenu(callback2: str | None) -> str | None:
    """The menu open over the battle, "" for none, None between screens."""
    return "" if callback2 == BATTLE_MAIN else BATTLE_MENUS.get(callback2)


def safariCounts(client) -> dict | None:
    """{"balls", "steps"} left while the player is in the Safari Zone, else None."""
    raw = client.peek(SAFARI_COUNTS, 4)
    steps = int.from_bytes(raw[2:4], "little")
    return {"balls": raw[0], "steps": steps} if steps else None


def safariBattle(client) -> bool:
    """Whether the battle on screen is a Safari battle. gBattleTypeFlags outlives its battle: ask only in one."""
    return bool(client.peek(BATTLE_TYPE_FLAGS, 1)[0] & BATTLE_TYPE_SAFARI)


def beyondSafariSteps(destinations: list, steps: int):
    """Mark the places a walk can't reach in the Safari Zone's steps left: the game ends the Safari on the way."""
    for e in destinations:
        if e["found"] and e["steps"] > steps:
            e["found"], e["beyondSafari"] = False, True
            e["reason"] = (f"{e['steps']} steps away, and the Safari Zone has {steps} left: the game sends you back "
                           "to the gate when they run out")


def battleOrder(client) -> list:
    """Party slots in battle order, the one out first (see BATTLE_PARTY_ORDER)."""
    return [n for b in client.peek(BATTLE_PARTY_ORDER, 3) for n in (b >> 4, b & 0x0F)]


def slotOut(client) -> int:
    """The party slot of the Pokemon out now."""
    return int.from_bytes(client.peek(BATTLER_PARTY_INDEX, 2), "little")


def fieldOrderParty(client, state: dict, menu: str | None):
    """Put GAME_STATE's party back in the save's order: the party menu and its summary screen hold
    it in battle order while they are open (pokefirered UpdatePartyToBattleOrder)."""
    party = state.get("party")
    if menu not in ("party menu", "summary screen") or not party:
        return
    order = battleOrder(client)[:len(party)]
    if sorted(order) == list(range(len(party))):
        state["party"] = [party[order.index(i)] for i in range(len(party))]


def sendOutMenu(client, menu: str | None) -> bool:
    """Whether `menu`, the one on screen now, is the party menu that must send someone out."""
    if menu != "party menu":
        return False
    try:
        return client.peek(PARTY_MENU_ACTION, 1)[0] == PARTY_ACTION_SEND_OUT
    except (MGBAError, ValueError, IndexError):
        return False


def partySubmenu(client, callback2: str | None) -> dict | None:
    """The one Pokemon's menu an A on the party list opens (SHIFT / SUMMARY in battle, SUMMARY / ITEM on the map),
    from menus.read. The party list itself is no sMenu, so a menu read on the party screen is this one. callback2
    stays on the party screen under it, so nothing else tells it from the list, and a B on it looked lost."""
    if callback2 != PARTY_SCREEN:
        return None
    try:
        return menus.read(client)
    except (MGBAError, ValueError, IndexError, struct.error):
        return None


def partyMenuLine(menu: dict) -> str:
    return (f"a Pokemon's own menu is open on the party list: {menus.describe(menu)}. A picks the line the cursor "
            "is on, and B goes back to the party list")


# gBattlescriptCurrInstr (LeafGreen v1.1, measured): the battle script waits with it on its yesnobox, or just past
# its openpartyscreen, so the ROM there tells a trainer's change-Pokemon offer from the other battle questions and
# party menus in any language (pokefirered BattleScript_FaintedMonTryChooseAnother: printstring
# STRINGID_ENEMYABOUTTOSWITCHPKMN, setbyte, yesnobox, then openpartyscreen BS_ATTACKER | PARTY_SCREEN_OPTIONAL).
BATTLE_SCRIPT_AT = 0x02023D74
CHANGE_QUESTION = bytes([0x10, 0x1A, 0x01])  # printstring 282
YESNOBOX, OPEN_PARTY_SCREEN, PARTY_SCREEN_OPTIONAL = 0x67, 0x50, 0x80


def changeOffer(client, menu: str | None) -> str:
    """A trainer's offer to change Pokemon before its next one comes out: "question" while its YES/NO is on screen
    (`menu` ""), "list" on the party menu its YES opens, "" otherwise."""
    if menu not in ("", "party menu"):
        return ""
    try:
        at = int.from_bytes(client.peek(BATTLE_SCRIPT_AT, 4), "little")
        if not 0x08000000 <= at < 0x0A000000:
            return ""
        code = client.peek(at - 9, 10)
    except (MGBAError, ValueError, IndexError):
        return ""
    if menu == "" and code[9] == YESNOBOX and code[:3] == CHANGE_QUESTION:
        return "question"
    if menu == "party menu" and code[3] == OPEN_PARTY_SCREEN and code[4] & PARTY_SCREEN_OPTIONAL:
        return "list"
    return ""


def nextFoe(client) -> str:
    """The Pokemon a trainer is about to send out, from its "<trainer> is about to use <next>." page."""
    pages, _ = battlePages(client)
    found = re.search(r"about to use (.+?)\.?$", pages[0]) if pages else None
    return found.group(1) if found else "its next Pokemon"


def battleChoice(client) -> dict:
    """A battle's YES/NO: up once its page asks (ends in "?") and has printed. Its cursor is not sMenu's.

    The page outlives its answer: the party menu that YES opens is drawn over the same question."""
    if battleMenu(client.screen().get("callback2")) != "":
        return {"open": False, "choice": None}
    pages, shown = battlePages(client)
    if shown is None or not pages[shown].endswith("?") or client.peek(dialog.PRINTER_IDLE, 1)[0]:
        return {"open": False, "choice": None}
    cursor = client.peek(BATTLE_YES_NO, 1)[0]
    return {"open": True, "choice": ("yes", "no")[cursor] if cursor < 2 else None}

# The bag is a row of pockets with the item list underneath, and it reopens on
# the pocket it was left at. RIGHT steps one pocket along the row, LEFT steps one back:
#
#   ITEMS 0        KEY ITEMS 1        POKE BALLS 2
#
# Leaf Green has exactly these three. TMs and berries look like pockets in other
# games but here they live in the TM Case and the Berry Pouch, which are
# themselves key items - GAME_STATE reports them separately for that reason, and
# neither is reachable from this row.
#
# That row is the menu the model cannot play. A cursor on a 240x160 screenshot
# is a few pixels of highlight, so LEFT and RIGHT look identical in the
# aftermath, and a model that cannot see which pocket it is in oscillates
# between two of them indefinitely - the exact failure the move cursor above
# would have had if `use` made it press the directions itself. The fix is the
# same one: the harness knows the pocket and the row from GAME_STATE, so it
# counts the taps and the model names the item (`bag poke ball`).
BAG_POCKETS = (("items", "ITEMS"),
               ("key_items", "KEY ITEMS"),
               ("poke_balls", "POKE BALLS"))

# What a medicine does, from the ROM's item effect table (pokefirered
# gItemEffectTable, src/data/pokemon/item_effects.h): one pointer per item from
# POTION on, each to bytes whose bits say what it heals. GAME_STATE's
# battle_usage says only "on a Pokemon", the same for a POTION and a REVIVE.
# The data opens with POTION, ANTIDOTE and BURN HEAL, whose bytes occur once in
# the ROM (POTION's alone occur 11 times), so they find it in every revision.
# The search stays in the 0x0824-0x0825 region, with the species and move tables.
ITEM_POTION = 13
ITEM_EFFECT_COUNT = 163                    # POTION .. ENIGMA BERRY
ITEM_EFFECT_SEARCH = (0x08240000, 0x20000)
POTION_EFFECT = bytes([0, 0, 0, 0, 0x04, 0, 20])
EFFECT_DATA_START = POTION_EFFECT + bytes([0, 0, 0, 0x10, 0, 0, 0, 0, 0, 0x08, 0, 0])
# The bits bag can judge from GAME_STATE, as PokemonUseItemEffects (pokemon.c)
# reads them: byte 3 cures a status, byte 4 heals HP, and with REVIVE only from
# 0 HP. Byte 5's friendship bits change nothing unless another effect landed.
EFFECT_CURES = {0x20: "asleep", 0x10: "poisoned", 0x08: "burned",
                0x04: "frozen", 0x02: "paralyzed"}
EFFECT_STATUS = {"SLP": 0x20, "PSN": 0x10, "TOX": 0x10, "BRN": 0x08,
                 "FRZ": 0x04, "PAR": 0x02}
EFFECT_HEAL_HP, EFFECT_REVIVE, EFFECT_FRIENDSHIP = 0x04, 0x40, 0xE0
# Only on the Pokemon in battle: byte 0 cures love, byte 3 confusion.
EFFECT_LOVE, EFFECT_CONFUSION = 0x80, 0x01


def readItemEffects(client) -> dict:
    """{item id: its first 6 effect bytes} for every item the ROM's table has.

    Empty when the table is not found, and bag then refuses nothing on effect.
    """
    start, length = ITEM_EFFECT_SEARCH
    hits = client.find(start, length, EFFECT_DATA_START)
    if len(hits) != 1:
        return {}
    data = hits[0]
    tables = client.find(data, 0x1000, data.to_bytes(4, "little")
                         + (data + len(POTION_EFFECT)).to_bytes(4, "little"))
    if not tables:
        return {}
    raw = client.read_range(tables[0], 4 * ITEM_EFFECT_COUNT)
    blob = client.read_range(data, tables[0] - data)
    effects = {}
    for i in range(ITEM_EFFECT_COUNT):
        ptr = int.from_bytes(raw[4 * i:4 * i + 4], "little")
        if ptr:
            at = ptr - data
            effects[ITEM_POTION + i] = (blob[at:at + 6] if 0 <= at <= len(blob) - 6
                                        else client.peek(ptr, 6))
    return effects


def medicineTargets(effect: bytes, party: list, active: int | None = None,
                    status2: int = 0) -> list | None:
    """The party slots `effect` would do something to, by the game's own rule.

    `active` is the party slot in battle and `status2` its BATTLER_STATUS2.
    None when the item does something the harness cannot judge (PP, an X item,
    a level, EVs): bag lets it through as it always did.
    """
    if (effect[0] & ~EFFECT_LOVE or effect[1] or effect[2]
            or effect[3] & ~(sum(EFFECT_CURES) | EFFECT_CONFUSION)
            or effect[4] & ~(EFFECT_HEAL_HP | EFFECT_REVIVE)
            or effect[5] & ~EFFECT_FRIENDSHIP):
        return None
    targets = []
    for i, mon in enumerate(party or []):
        if mon.get("is_egg"):
            continue
        hp, maxHp = int(mon.get("hp") or 0), int(mon.get("max_hp") or 0)
        cures = effect[3] & EFFECT_STATUS.get((mon.get("status") or "OK").upper(), 0)
        heals = (effect[4] & EFFECT_HEAL_HP and hp < maxHp
                 and (hp <= 0 if effect[4] & EFFECT_REVIVE else hp > 0))
        if i == active:
            cures |= ((effect[3] & EFFECT_CONFUSION and status2 & STATUS2_CONFUSION)
                      or (effect[0] & EFFECT_LOVE and status2 & STATUS2_INFATUATION))
        if cures or heals:
            targets.append(i)
    return targets


def medicineNeed(effect: bytes) -> str:
    """Who `effect` is for, as "nobody in your party ..." ends: "has fainted"."""
    needs = []
    if effect[4] & EFFECT_HEAL_HP:
        needs.append("has fainted" if effect[4] & EFFECT_REVIVE
                     else "has lost HP without fainting")
    cures = [word for bit, word in EFFECT_CURES.items() if effect[3] & bit]
    if effect[3] & EFFECT_CONFUSION:
        cures.append("confused")
    if effect[0] & EFFECT_LOVE:
        cures.append("in love")
    if cures:
        needs.append("is " + (", ".join(cures[:-1]) + " or " + cures[-1]
                              if len(cures) > 1 else cures[0]))
    return " or ".join(needs)

DIRECTIONS = ("Up", "Down", "Left", "Right")
DIR_ALIASES = {"u": "Up", "up": "Up", "n": "Up", "north": "Up",
               "d": "Down", "down": "Down", "s": "Down", "south": "Down",
               "l": "Left", "left": "Left", "w": "Left", "west": "Left",
               "r": "Right", "right": "Right", "e": "Right", "east": "Right"}

# How many taps one command may fire. A model that answers "press a 50" is
# usually confused, and 50 blind A presses in the overworld can sell your
# Pokemon to a trade NPC.
MAX_PRESSES = 8

# Map exits offered as destinations, so "leave town and go north" is something
# the player can ask for by name. Only the current map's exits and those one
# hop away: that is enough to get out of a building and out of a town, and it
# keeps the survey to a handful of extra route plans per turn.
EXIT_HOPS = 1
EXIT_CATEGORY = "exit"
NOT_BEEN = " (not been there yet)"  # an exit to a map not in Memory.visited


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


@dataclass
class Config:
    """Everything tunable in one place (the old TODO's yaml file, in Python)."""

    model: str = "gemma4:12b"
    ollamaHost: str | None = None       # None = ollama's own default
    mgbaHost: str = "127.0.0.1"
    mgbaPort: int = 54321

    screenshotPath: Path = HERE / "screenshot.png"
    sendImage: bool = True

    temperature: float = 0.6
    numPredict: int = 200
    keepAlive: str = "30m"              # keep the model resident between turns
    # Gemma 4 is a thinking model, and left to itself it spends the whole token
    # budget reasoning and returns an empty message - the answer never arrives.
    # Thinking off is both the reliable setting and the honest one for a local
    # model on a laptop: a turn should cost seconds, not a minute of monologue.
    think: bool = False

    historyLength: int = 6              # recent action/result pairs in the prompt
    # A battle and the walk that led into it are two different stories, and the
    # history is split between them (see Observation._history). This is how much
    # of the *other* one is still shown: enough to remember why you are here,
    # not enough to drown the six lines that are about right now.
    recallLength: int = 3
    destinationLimit: int = 10          # walkable places listed per turn
    showDestinations: bool = True
    noteLimit: int = 6                  # remembered notes shown per turn
    bagLimit: int = 8                   # items listed per pocket, in battle

    # A walking goal outlives the turn that set it (see Pursuit). This is how
    # long before one is assumed abandoned rather than forgotten - long enough
    # to survive a gym, short enough that a hunt given up on twenty minutes ago
    # is not still being nagged about.
    pursuitTimeout: int = 60

    objectivesPath: Path = HERE / "objectives.json"
    memoriesPath: Path = HERE / "memories.json"
    useObjectives: bool = True
    # Doing the same thing this many times with the same result is the loop the
    # objectives are meant to break; say so in the prompt when it happens.
    repeatAlert: int = 3
    # The same game words this many times in this many turns, whatever the
    # commands: a search whose every answer is the same (sameAnswer).
    answerRepeats: int = 4
    answerWindow: int = 20

    # Text-box handling, from RAM (ramBox). dialogTrustTurns: presses of A at a
    # frozen tile before the stuck guess warns it may not be a box at all.
    detectDialog: bool = True
    dialogTrustTurns: int = 3
    moveBudget: int = 300               # navigator step budget per goal
    parseRetries: int = 2               # re-asks before falling back
    turnDelay: float = 0.4              # pause between turns, seconds

    goal: str = ""
    logPath: Path | None = None


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def _norm(text: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace, for matching."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text).lower()).split())


def _menuWords(text: str) -> str:
    """A menu line or a `pick` argument for matching: POKéMON is pokemon."""
    return _norm(str(text).replace("é", "e").replace("É", "E"))


def _tokens(text: str) -> tuple:
    """The words of `text`, with letter runs and digit runs split apart.

    'Route22' and 'Route 22' both come out as ('route', '22'), which matters in
    both directions. The map files write one and a model writes the other, so
    splitting the boundary is what lets them meet; and once they are separate
    tokens, 'Route 2' and 'Route 22' are compared as '2' against '22' instead
    of as one string sitting inside the other.

    That second half is not hypothetical. `goto Rival - Route 22` used to walk
    to Route 2 - forty-three steps the wrong way, every time - because the
    characters "route 2" really are inside "rival route 22", and a substring
    test cannot see that it has stopped in the middle of a number.

    A dot after a lone letter goes, so a model's 'S.S. Anne' meets the map's 'SS Anne'.
    """
    text = re.sub(r"\b([a-z])\.", r"\1", str(text).lower())
    return tuple(re.findall(r"[a-z]+|[0-9]+", text))


def _spans(haystack: tuple, needle: tuple) -> bool:
    """Does `needle` appear in `haystack` as a run of whole tokens?"""
    if not needle or len(needle) > len(haystack):
        return False
    return any(haystack[i:i + len(needle)] == needle
               for i in range(len(haystack) - len(needle) + 1))


def _numbersClash(want: tuple, key: tuple) -> bool:
    """True if both names carry numbers and the numbers disagree.

    Kanto is full of names that differ only by a digit - Route 2 and Route 22,
    Route 1 and Route 11 - and they are nowhere near each other. Everything
    else in here is tuned to forgive a typo because guessing wrong costs a
    turn, but guessing wrong between two of these costs a long walk to the
    wrong end of the map and no clue that anything went astray. So a number
    has to be right: it is the part of a name a model gets right or not at all.
    """
    a = [t for t in want if t.isdigit()]
    b = [t for t in key if t.isdigit()]
    return bool(a) and bool(b) and a != b


LOOSE_MATCH = 0.55  # difflib cutoff for a name that is no exact place


def _bestMatch(needle: str, candidates: list, cutoff: float = LOOSE_MATCH):
    """Fuzzy-pick one of `candidates` (list of (label, payload)).

    Tried in order of how much we trust it: exact, whole-word containment, then
    difflib. The model rarely reproduces a name exactly ("pokemon center" for
    "Pokemon Center 1F", "ember!" for "Ember"), and refusing those would waste a
    whole turn on a typo. All three work on tokens rather than characters - see
    _tokens for what that is worth.
    """
    want = _tokens(needle)
    if not want or not candidates:
        return None
    table = [(_tokens(label), label, payload) for label, payload in candidates]

    for key, label, payload in table:
        if key == want:
            return label, payload

    # Either direction: the model naming part of a place ("pokemon center" for
    # "Pokemon Center 1F"), or naming more than the place ("super potion" when
    # all you have is a POTION).
    hits = [(key, label, payload) for key, label, payload in table
            if not _numbersClash(want, key)
            and (_spans(key, want) or _spans(want, key))]
    if hits:
        hits.sort(key=lambda h: abs(len(h[0]) - len(want)))
        return hits[0][1], hits[0][2]

    pool = [(" ".join(k), label, payload) for k, label, payload in table
            if not _numbersClash(want, k)]
    close = difflib.get_close_matches(" ".join(want), [k for k, _l, _p in pool],
                                      n=1, cutoff=cutoff)
    if close:
        for key, label, payload in pool:
            if key == close[0]:
                return label, payload
    return None


def _sharingAWord(asked: str, candidates: list) -> list:
    """The (label, payload) candidates whose name shares a whole word with `asked`, for goto. Off this, difflib
    walked "trash can" to a RARE CANDY and "gym entrance" to GENTLEMAN TUCKER: a typo keeps a word, a guess does not.
    An exact or whole-word match always shares one, so only the loose stage loses names."""
    want = set(_tokens(asked))
    return [(label, payload) for label, payload in candidates if want & set(_tokens(label))]


_OFFSET = re.compile(r"(\d+)\s+(up|down|left|right)\b", re.IGNORECASE)


def _fromPlayer(tile: tuple, ram: tuple) -> tuple:
    return tile[0] - ram[2], tile[1] - ram[3]


def _pickNear(words: str, near: list, cutoff: float = LOOSE_MATCH, needName: bool = False):
    """One of `near` ((label, (dc, dr) from the player, payload), nearest first) as (label, payload), by name and
    by the offset its report line prints ('1 down, 2 right'). Things and people on screen share names: by name
    alone, Vermilion Gym's 15 trash cans all meant the nearest. A shared name's label carries its offset, so the
    result shows which one was picked. None when the name matches nothing, or with needName when there is none."""
    want = [(int(n), tiles.STEP[way.capitalize()]) for n, way in _OFFSET.findall(words)]
    dc, dr = sum(n * sx for n, (sx, _) in want), sum(n * sy for n, (_, sy) in want)
    name = _OFFSET.sub(" ", words).replace(",", " ").strip()
    pool = near
    if name:
        hit = _bestMatch(name, [(label, label) for label, _, _ in near], cutoff)
        if hit is None:
            return None
        pool = [n for n in near if n[0] == hit[0]]
    elif needName or not near:
        return None
    label, (x, y), payload = min(pool, key=lambda n: abs(n[1][0] - dc) + abs(n[1][1] - dr)) if want else pool[0]
    shared = sum(n[0] == label for n in near) > 1
    return (f"{label} ({npcs._offset(x, y)})" if shared else label), payload


def friendlyMapName(mapName: str) -> str:
    """'3-19-Route1' -> 'Route 1'. Map ids are for the tools, not the player."""
    name = re.sub(r"^\d+-\d+-", "", str(mapName))
    name = name.replace("_", " ")
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)      # PalletTown -> Pallet Town
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)  # SSAnne -> SS Anne
    name = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", name)      # Route1 -> Route 1
    return " ".join(name.split())


def _parts(pf, mapName: str, landings: list, caps) -> list:
    """`landings` on mapName in groups, two in one group when each can walk to the other."""
    parts = []
    for tile in landings:
        reach = pf._reachableFrom(mapName, tile, caps)
        for part in parts:
            other = pf._reachableFrom(mapName, part[0], caps)
            if reach is None or other is None or (part[0] in reach and tile in other):
                part.append(tile)
                break
        else:
            parts.append([tile])
    return parts


def _compass(width: int, height: int, tile: tuple) -> str:
    """The ninth of a map `tile` is in, as one word: 'north', 'southeast', 'middle'."""
    col, row = tile
    ns = ("north", "", "south")[min(3 * row // max(height, 1), 2)]
    ew = ("west", "", "east")[min(3 * col // max(width, 1), 2)]
    return ns + ew or "middle"


def _nameParts(pf, entries: list) -> None:
    """Name exits to one map that land in different parts of it apart: 'Route 10, south part'. Words, not
    tiles: a tile's digits clash with the route's in _bestMatch. Parts in the same ninth add a word each."""
    grid = pf._mapGrid(entries[0]["map"])
    width, height = (grid[1], grid[2]) if grid else (1, 1)
    words = [_compass(width, height, e["tile"]) for e in entries]
    for e, word in zip(entries, words):
        same = [x for x, w in zip(entries, words) if w == word]
        if len(same) > 1:
            rank = sorted(same, key=lambda x: (x["tile"][1], x["tile"][0])).index(e)
            word = f"{ORDINALS[rank]} {word}"
        e["name"], e["part"] = f"{e['name']}, {word} part", True


ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")


class _CachedState:
    """Hands live_calc's Snapshot the GAME_STATE we already fetched this turn.

    Snapshot.capture() wants a client so it can call game_state(); giving it one
    that just replays a dict keeps the battle report free of a second round trip
    without forking any of live_calc's reshaping logic.
    """

    def __init__(self, raw: dict):
        self._raw = raw

    def game_state(self) -> dict:
        return self._raw


def _captureText(fn, *args, **kwargs) -> str:
    """Run a print-based renderer and return what it printed.

    live_calc's print_matchup() is the exact battle table a human reads at the
    REPL, tuned over a lot of real fights. Reimplementing it to return a string
    would mean maintaining two copies that slowly disagree.
    """
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        fn(*args, **kwargs)
    return sink.getvalue().rstrip()


# --------------------------------------------------------------------------
# The tool surface
# --------------------------------------------------------------------------


class ActionError(RuntimeError):
    """The command was understood but can't be run (bad argument, wrong screen)."""


@dataclass
class Command:
    name: str
    usage: str
    help: str
    aliases: tuple = ()
    context: str = "any"          # 'any' | 'battle' | 'overworld' | ... | 'listmenu': while a list menu is up


COMMANDS = (
    Command("press", "press <button> [times]",
            "Tap a button: a, b, up, down, left, right, start, select. "
            "Use this for dialog, menus and anything the other commands can't do.",
            aliases=("tap", "button", "hit")),
    Command("move", "move <up|down|left|right> [steps]",
            "Walk that way, one verified tile at a time. Stops early if blocked.",
            aliases=("walk", "step", "go"), context="overworld"),
    Command("goto", "goto <place>",
            "Walk all the way to one of the places listed above. Handles doors, "
            "routes and pathfinding for you.",
            aliases=("travel", "goto_place", "navigate"), context="overworld"),
    Command("talk", "talk [person]",
            "Walk up to someone on screen and talk to them, even while they move: `talk` picks the nearest, "
            "`talk <name>` the one named in PEOPLE NEAR YOU, e.g. `talk scientist`. When several share a name, add "
            "where its line says they stand, e.g. `talk youngster 2 up, 1 left`.",
            aliases=("speak",), context="overworld"),
    Command("examine", "examine [thing]",
            "Walk up to a thing on screen, face it and press A: `examine` picks the nearest, `examine <thing>` "
            "the one named in THINGS NEAR YOU, e.g. `examine sign`. When several share a name, add where its line "
            "says it is, e.g. `examine sign 1 down, 2 right`.",
            aliases=("inspect", "look"), context="overworld"),
    Command("heal", "heal",
            "Walk to the nearest Pokemon Center and step up to the nurse. "
            "Only worth it when the HEALING block above lists a reason.",
            aliases=("pc", "center"), context="overworld"),
    Command("train", "train",
            "Walk to the nearest wild grass and pace until something attacks. "
            "Use this to level up - you do not have to name a species, and "
            "nothing is expected to be caught.",
            # Deliberately not "fight": that is `use`'s, and it means the FIGHT
            # button in a battle, which is the more urgent of the two readings.
            aliases=("grind", "level", "levelup"), context="overworld"),
    Command("catch", "catch <species>",
            "Walk to grass where that species lives and pace until one appears, "
            "so you can throw a ball at it. Only for when you actually want to "
            "own one - to level up, use `train`.",
            context="overworld"),
    Command("collect", "collect <item>",
            "Walk to the nearest uncollected item ball of that name and pick it up.",
            aliases=("pickup", "grab"), context="overworld"),
    Command("teach", "teach <move> <party number or name> [forget <move>]",
            "Teach the move in a TM or HM from your bag to one party member, e.g. `teach cut 3`. A party member "
            "who knows four moves needs `forget <move>`, e.g. `teach cut 1 forget growl`. An HM move cannot be "
            "forgotten later, and a TM is used up.",
            context="overworld"),
    Command("use", "use <move name>",
            "Attack with one of your moves. Name the move, e.g. `use ember`.",
            aliases=("attack", "fight", "move_use"), context="battle"),
    Command("switch", "switch <pokemon>",
            "Send out a different Pokemon from your party.",
            aliases=("swap", "sub"), context="battle"),
    Command("bag", "bag [item name]",
            "Use an item from your bag, e.g. `bag poke ball` or `bag potion` - "
            "it finds the right pocket and the right line for you. Plain `bag` "
            "just opens it and leaves you to press the directions yourself.",
            aliases=("item", "items", "use_item", "throw"), context="battle"),
    Command("run", "run",
            "Try to flee the battle. Only works against wild Pokemon.",
            aliases=("flee", "escape"), context="battle"),
    Command("note", "note <something worth remembering>",
            "Write one short fact into your memory so you still have it in a "
            "hundred turns: where a door was, what an NPC told you, what did "
            "not work.",
            aliases=("remember", "write")),
    Command("unnote", "unnote <words from a note>",
            "Drop a note you wrote that is no longer true, named by words from it, e.g. `unnote the gym door`. "
            "Every note containing those words goes."),
    Command("check", "check <trainer>",
            "Ask the damage calculator whether your party could beat a trainer "
            "you have already met, and what to train.",
            aliases=("assess", "readiness", "scout")),
    Command("forget", "forget <move name>",
            "Pick which of the four old moves to delete so the new one can be "
            "learned, e.g. `forget growl`. The harness aims the cursor and "
            "confirms. This cannot be undone.",
            aliases=("delete", "replace", "overwrite"), context="learn"),
    Command("keep", "keep",
            "Turn the new move down and keep the current four. Backs out of "
            "the move list.",
            aliases=("skip", "refuse_move"), context="learn"),
    Command("name", "name <a short name>",
            "Type a name on the keyboard screen and confirm it. Give a cute or "
            "silly name of 1-10 letters, e.g. `name noodle`; the harness "
            "presses the keys.",
            aliases=("nickname", "call", "type"), context="naming"),
    Command("yes", "yes",
            "Answer YES to the YES/NO question on screen. Moves the cursor to "
            "YES and confirms it.",
            aliases=("confirm", "accept", "ok", "yeah", "yep", "sure"),
            context="choice"),
    Command("no", "no",
            "Answer NO to the YES/NO question on screen. Moves the cursor to NO "
            "and confirms it. Only pick this if you have read the question and "
            "mean it.",
            aliases=("decline", "refuse", "cancel", "nope"), context="choice"),
    Command("pick", "pick <line>",
            "Pick a line in the menu on screen by its words or its number from the top, e.g. `pick deposit` "
            "or `pick 2`. Moves the cursor there and presses A.",
            aliases=("choose",), context="listmenu"),
    Command("wait", "wait [seconds]",
            "Do nothing and let an animation or cutscene finish.",
            aliases=("idle", "nothing", "pass")),
)

# Verbs the parser will not spell-correct *into*. Everything else in here is
# worth guessing at, because guessing wrong costs a turn: a misread `goto` walks
# somewhere silly and the next turn walks back. An answer to a yes/no question
# is the one thing that cannot be taken back - the question is gone either way
# - so these two have to be spelled. See _parseLine.
NO_FUZZY = ("yes", "no")

# Why a command was refused, by the context we are actually in. Written as the
# reason plus what to do instead: "you can't do that" spends a turn, "you can't
# do that, here is the thing that works" spends a turn and buys a recovery.
CONTEXT_REFUSALS = {
    "naming": ("an on-screen keyboard is up, and every button press types a "
               "letter into the name - which is how a Pokemon ends up called "
               "FFFF. Answer with `name <what to call it>` and the keyboard is "
               "typed and confirmed for you. Whatever else was happening is "
               "waiting behind this screen and will still be there"),
    "choice": ("the game is asking you a yes/no question and nothing else can "
               "happen until you answer it. Use `yes` or `no`"),
    "learn": ("a move list is open, waiting for you to say which move to "
              "delete so a new one can be learned. Nothing else can happen "
              "until you answer. Use `forget <move name>`, or `keep` to turn "
              "the new move down"),
    "dialog": ("there is a text box on screen, and the game ignores every "
               "button except A and B until it is cleared. `press a` to "
               "advance it"),
    "battle": "you are in a battle, and that only works out on the map",
    "safari": ("this is a Safari Zone battle: your Pokemon do not fight, and its menu is BALL, BAIT, ROCK and "
               "RUN. Use `bag safari ball`, `bag bait`, `bag rock` or `run`"),
    "menu": ("a full screen is open over the map (the report's first block "
             "says which), and walking, talking and battle commands do nothing "
             "in it. Use `press`"),
    "overworld": "that only works during a battle, and you are not in one",
}

VERB_LOOKUP = {}
for _c in COMMANDS:
    VERB_LOOKUP[_c.name] = _c.name
    for _a in _c.aliases:
        # Two commands claiming one word is a silent bug: the table is built in
        # order, so the loser just quietly stops being reachable by that name,
        # and nothing about the command list shows it. Say so at import instead
        # of letting `fight` mean whichever command happens to be defined last.
        if _a in VERB_LOOKUP:
            raise ValueError(f"alias {_a!r} is claimed by both "
                             f"{VERB_LOOKUP[_a]!r} and {_c.name!r}")
        VERB_LOOKUP[_a] = _c.name

FUZZY_POOL = [_w for _w, _v in VERB_LOOKUP.items() if _v not in NO_FUZZY]


def _isPlaceholder(verb: str, words: str) -> bool:
    """`talk person` copies the usage line's `[person]`: it means no name, not a turn lost to "nobody is called person".

    Read from the usage text so the two stay in step when the help changes.
    """
    usage = next(c.usage for c in COMMANDS if c.name == verb)
    return bool(words) and _tokens(words) == _tokens(usage.split(" ", 1)[1])


class Actions:
    """Executes one parsed command against the game.

    Every method returns a short string describing what happened; that string is
    what the model sees next turn, so it is written for the model, not for a log
    file - it says whether the thing worked and what changed.
    """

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
        # Likewise for `bag <item>`: what it took out, and how many there were
        # before it did, so the next turn can check one actually left the bag.
        self.lastItem: dict | None = None
        self.itemEffects: dict | None = None  # readItemEffects, on the first bag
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
        self.looked = npcs.Looked(cfg.memoriesPath.parent / "looked.json", self.client)  # on this visit
        self.boxes = dialog.Conversation()  # what boxes said
        self.names = offmap.GivenNames()    # no name given twice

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
            return {"screen": client.screen().get("callback2"),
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
                    menu = battleMenu(self.client.screen().get("callback2"))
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
            if menu == "" and shown is not None and pages[shown].endswith("?"):
                raise ActionError(f'the battle is asking "{pages[shown]}" - answer that first; {NOTHING_USED}')
            if menu == "" and self._messageWaits():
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
            if not self.client.game_state().get("in_battle"):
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
                if not self.client.game_state().get("in_battle"):
                    return
                if battleMenu(self.client.screen().get("callback2")) != "" or battleText(self.client).startswith(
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

    def _messageWaits(self) -> bool:
        """A battle message waits for A: its page is up and asks nothing (a YES/NO question ends in "?")."""
        pages, shown = battlePages(self.client)
        return shown is not None and not pages[shown].endswith("?")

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
        button = DIR_ALIASES.get(args[0].lower(), args[0]).upper()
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
            state = self.client.game_state()
        except (MGBAError, ValueError):
            return None
        player = state.get("player", {}) or {}
        dialog = False
        if self.cfg.detectDialog and not state.get("in_battle"):
            try:
                callback2 = self.client.screen().get("callback2") if self.client is not None else None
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
        inBattle = bool(state.get("in_battle"))
        menu = None
        if inBattle:
            try:
                menu = battleMenu(self.client.screen().get("callback2"))
            except (MGBAError, ValueError):
                menu = None
        cursor = None
        if inBattle:
            try:
                raw = self.client.peek(BATTLE_CURSORS, 8)
                cursor = (raw[0], raw[4])
            except (MGBAError, ValueError, IndexError):
                cursor = None
        return {"battle": inBattle,
                "dialog": dialog,
                # a direction press can turn the player without a step; GAME_STATE has no facing
                "facing": None if inBattle else npcs.playerFacing(self.client),
                "menu": menu,
                "cursor": cursor,
                "text": battleText(self.client) if inBattle else "",
                "pages": battlePages(self.client) if inBattle else ([], None),
                "ram": (player.get("map_bank"), player.get("map_number"),
                        player.get("x"), player.get("y"))}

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
            if submenu := partySubmenu(self.client, PARTY_SCREEN if after["menu"] == "party menu" else None):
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
            start = self.client.screen().get("callback2") or ""
            expired = self._gameDeadline(MENU_CLOSE)
            while self.client.screen().get("callback2") == start and not expired():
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
            cb = self.client.screen().get("callback2") or ""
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
        side = EDGE_WORDS.get(before.get("pressed"))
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
                if not self.client.game_state().get("in_battle"):
                    return {**mark, "battle": False}
                menu = battleMenu(self.client.screen().get("callback2"))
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
                if not self.client.game_state().get("in_battle"):
                    return True
            except (MGBAError, ValueError):
                return False
        return False

    def _boxEffect(self) -> str:
        ram = self.nav._ramPos()
        people = npcs.read(self.client, ram)
        try:  # the lock alone also holds the player for a menu with no box (START)
            boxUp = bool(ramBox(self.client, self.client.screen().get("callback2"), False))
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
            return (f"walked {walked} of {steps} tile(s) {direction}, then "
                    f"{self.nav.blockedBy(direction)}. {where}")
        return f"walked {walked} tile(s) {direction}. {where}"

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
        maps = {friendlyMapName(m) for m in self.nav.pf.connections}
        named = next((m for m in maps if _tokens(m) == _tokens(name)), None)
        here = obs.fix["mapName"] if obs is not None and obs.fix else None
        if named is not None and here is not None and named == friendlyMapName(here):
            raise ActionError(f"you are already on {named}")
        cutoff = 1.0 if named is not None else LOOSE_MATCH
        listed = _sharingAWord(name, [(e["name"], e) for e in (obs.destinations if obs else [])])
        hit = _bestMatch(name, listed, cutoff=cutoff)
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
        hit = _bestMatch(name, _sharingAWord(name, landmarks + objects), cutoff=cutoff)
        if hit is None and named is not None:
            raise ActionError(f"{named} is not one of the places listed this turn. Pick one of "
                              f"the places listed in the report.")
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

    def _indexed(self, name: str) -> list:
        """Each place nav.goTo(name) plans to (Pathfinder.planToLandmark), as {map, tile, interact} for _blockedBy."""
        pf = self.nav.pf
        if name in pf.landmarks:
            return [{"map": pf.landmarks[name]["map"], "tile": pf.landmarks[name]["tile"], "interact": False}]
        return [{"map": m, "tile": (c, r), "interact": category not in WALK_THROUGH_OBJECT_CATEGORIES}
                for category, entries in pf.objectIndex.items()
                for m, c, r, entryName in entries if entryName.lower() == name.lower()]

    def _blockedBy(self, entry: dict) -> str:
        """"the way is blocked by a fossil at (13, 7)" when only object walls shut the way to entry
        (RomMaps.blockers), else "". States the fact only, never what to do about it (decided 2026-10-24)."""
        obs = self.observation
        if obs is None or obs.fix is None:
            return ""
        curMap = obs.fix["mapName"]
        found = rommaps.need().blockers(self.nav.pf, curMap, tuple(obs.fix["tile"]), entry["map"], tuple(entry["tile"]),
                                   capabilities=self.nav.inferCapabilities(obs.state),
                                   warpStack=self.nav.warpStack, interact=entry["interact"])
        return "the way is blocked by " + " and ".join(
            f"{label} at {tile}" + ("" if m == curMap else f" on {friendlyMapName(m)}")
            for m, tile, label in found) if found else ""

    def _onScreen(self):
        """follow.onScreen, each person named as this turn's PEOPLE NEAR YOU names them."""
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
        near = follow.things(self.nav)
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
        return self._describeRun(self.nav.goTrain(maxSteps=self.cfg.moveBudget))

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
            raise ActionError(f"no grass is tagged with {' '.join(args)!r}. "
                              f"Known species: {', '.join(s for s, _ in known[:20])}")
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
        owned = self._inParty(hit[1])
        if owned:
            outcome += (f" You already have a {hit[1].upper()} ({owned}), so "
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
        state = client.game_state()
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
        after = (client.game_state().get("party") or [])[slot]
        if not any(m.get("id") == move["id"] for m in after.get("moves") or []):
            return (f"went through {itemName} for {entry['label']}, but the party does not show {move['name']}: "
                    f"check the screenshot")
        gone = f", forgetting {known[forget]}" if forget is not None else ""
        return f"taught {move['name']} from {itemName} to {entry['label']}{gone}"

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
        if not args:
            raise ActionError("collect needs an item name")
        known = [(k, k) for k in self.nav.pf.itemIndex]
        hit = _bestMatch(" ".join(args), known)
        if hit is None:
            raise ActionError(f"no item ball called {' '.join(args)!r} is mapped")
        self.lastTarget = hit[1]
        return self._describeRun(self.nav.collect(hit[1],
                                                  maxSteps=self.cfg.moveBudget))

    def _describeRun(self, result: dict) -> str:
        """Turn a navigator result dict into one line the model can act on.

        A run that arrived in 0 steps says the player was already there: "arrived
        after 0 step(s)" three turns running read as progress. A stuck run's
        "blocked Nx heading X" gains what the tile ahead is, unless it is a plain wall.
        """
        self.lastStatus = str(result.get("status") or "")
        if (result.get("status") == "arrived" and result.get("steps") == 0
                and result.get("reason") == "reached target"):
            return (f"{result['goal']}: you were already there, so nothing happened. Running it again does the same "
                    f"nothing: pick another place")
        said = (f"{result['goal']}: {result['status']} after "
                f"{result['steps']} step(s) - {result['reason']}")
        heading = re.search(r"blocked \d+x heading (\w+)", said)
        ram = heading and self.nav._ramPos()
        what = ram and tiles.blockedBy(ram, heading.group(1))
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
                    "of the damage it does. Heal at a Pokemon Center after "
                    "the battle to refill the PP")
        names = ", ".join(m for m, _i in obs.moveSlots)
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

        self._chooseAction(ACTION_FIGHT)
        self._resetCursor()          # the move cursor remembers last turn too
        self._cursorTo(slot)
        self._menuTap("A")
        return f"attacking with {name} (move slot {slot + 1})"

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
        out = slotOut(self.client)

        # The report prints "NOODLE (ZUBAT)", and two party members can share a
        # nickname: the whole label is listed so that an exact copy of it wins,
        # and the one already out goes last so a tie on the nickname alone
        # picks someone who can actually be sent out.
        table = []
        for i, pk in sorted(enumerate(party), key=lambda e: e[0] == out):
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
        if index == out:
            raise ActionError(f"{name} is already out - name another party member")

        try:
            menu = battleMenu(self.client.screen().get("callback2"))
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
        self._menuTap("DOWN" if row > here else "UP", abs(row - here))
        self._menuTap("A")
        self._gameSleep(BAG_MENU_DELAY)
        self._menuTap("A")
        # The report taken right after showed the old Pokemon mid-animation and
        # read as a hung switch, so wait for the new one to be out.
        wanted, now = party[index], {}
        expired = self._gameDeadline(SWITCH_WAIT)
        while not expired():
            landed = False
            time.sleep(MENU_TAP_DELAY)
            try:
                state = self.client.game_state()
            except (MGBAError, ValueError):
                continue
            now = (state.get("battle") or {}).get("player_active") or {}
            with contextlib.suppress(MGBAError, ValueError, IndexError):
                landed = slotOut(self.client) == index
            if landed:
                label = f"{wanted.get('nickname') or wanted.get('species', '?')} ({wanted.get('species', '?')})"
                return f"switched: {label} (party slot {index + 1}) is out now"
            if not state.get("in_battle"):
                return f"the battle ended before {name} was sent out"
        return self._switchMissed(now.get("nickname") or now.get("species") or "nobody")

    def _switchMissed(self, out: str) -> str:
        """The result of a switch that did not land, with the menu or message left on screen."""
        try:
            menu = battleMenu(self.client.screen().get("callback2"))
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

        The taps are counted from GAME_STATE rather than described to the model:
        the cursor is parked on the first line of ITEMS, then the pocket is
        RIGHT x its index in BAG_POCKETS, and the item is DOWN x its index in
        the pocket's list, the order the game draws it in. Nothing is guessed.

        It deliberately does not try to work out whether the bag is already
        open, because it cannot: no address the harness knows reports the bag,
        and asking the screenshot is the question the model is already getting
        wrong. Instead it always opens from the action menu, after backing out
        to it (_requireActionMenu), and the quantity check next turn
        (PlayerAI._checkPendingItem) says plainly if the taps landed somewhere
        unexpected.
        """
        obs = self._requireBattle()
        if obs.safariBattle:
            return self._safariThrow(args)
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
        hit = _bestMatch(" ".join(args), table, cutoff=0.85)
        if hit is None:
            # Key items are left out of the list for the same reason the report
            # does not name them: offering one is offering a dead end.
            usable = [name for name, e in table if self._usableInBattle(e)]
            raise ActionError(f"you have no {' '.join(args)!r}. What you can "
                              f"use in here: {', '.join(usable[:12]) or 'nothing'}")
        name, entry = hit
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
        if self.itemEffects is None:
            try:
                self.itemEffects = readItemEffects(self.client)
            except (MGBAError, ValueError):
                pass  # tried again on the next bag
        effect = (self.itemEffects or {}).get(entry["id"])
        # Not battleOrder: it holds the last battle's order until the party menu opens. The menu then lists
        # the one out first and the rest in party order (pokefirered BufferBattlePartyOrder).
        party, out = obs.state.get("party") or [], slotOut(self.client)
        status2 = int.from_bytes(self.client.peek(BATTLER_STATUS2, 4), "little")
        targets = medicineTargets(effect, party, out, status2) if effect else None
        if effect and targets == []:
            raise ActionError(f"nobody in your party {medicineNeed(effect)}, "
                              f"so {name} would do nothing")
        if targets:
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
        # Recorded for the next observation to check against, the same way `use`
        # is checked against the PP that actually moved.
        self.lastItem = {"name": name, "pocket": entry["pocket"],
                         "quantity": entry["quantity"]}
        if target is not None:
            pk = (obs.state.get("party") or [])[target]
            return (f"took {name} out of the {entry['label']} pocket and used "
                    f"it on {pk.get('nickname') or pk.get('species', '?')} "
                    f"({pk.get('species', '?')}, party slot {target + 1}), "
                    f"who needed it. Check the next screenshot: a text box "
                    f"may need A.")
        return (f"took {name} out of the {entry['label']} pocket and used it "
                f"(pocket {entry['pocketIndex'] + 1}, item "
                f"{entry['itemIndex'] + 1} down the list). An item from the "
                f"ITEMS pocket goes to the Pokemon in battle. Check the next "
                f"screenshot: a text box may need A.")

    def _safariThrow(self, args: list) -> str:
        """A Safari battle has no bag: `bag` picks BALL, BAIT or ROCK off its menu."""
        hit = _bestMatch(" ".join(args), list(SAFARI_ACTIONS)) if args else None
        if hit is None:
            raise ActionError("a Safari battle has no bag, only BALL, BAIT, ROCK and RUN: `bag safari ball`, "
                              "`bag bait` or `bag rock`")
        name, slot = hit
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

    def check(self, args: list) -> str:
        if self.roster is None or self.data is None:
            raise ActionError("the battle calculator isn't loaded")
        known = [(t, t) for t in self.roster.ids()]
        if not known:
            raise ActionError("no trainer teams have been recorded yet")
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
        report = assess(self.data, party, team)
        entry = self.roster.get(trainerId) or {}
        levels = (levelsNeeded(self.data, party, team)
                  if report["verdict"] != "ready" else None)
        return describeReadiness(report, entry.get("name") or trainerId, levels)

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
                if self.client.screen().get("callback2") != SUMMARY_CALLBACK:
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

    def _readChoice(self) -> dict:
        """The YES/NO menu from RAM: menus.read on the map, the battle's own cursor in a battle."""
        if self.client is None:
            return {"open": False, "choice": None}
        try:
            if self.client.game_state().get("in_battle"):
                return battleChoice(self.client)
            menu = menus.read(self.client)
        except (MGBAError, ValueError, IndexError, struct.error):
            return {"open": False, "choice": None}
        if menu is None or menu["lines"] != YES_NO_LINES:
            return {"open": False, "choice": None}
        return {"open": True, "choice": ("yes", "no")[menu["cursor"]]}

    def _readMenu(self) -> dict | None:
        """The list menu up from RAM (menus.read), or None: none up, a battle (its menus are not sMenu's), or RAM unread."""
        try:
            return None if self.client.game_state().get("in_battle") else menus.read(self.client)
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
        method = getattr(self, verb, None)
        if method is None:
            raise ActionError(f"unknown command {verb!r}")
        self._requireContext(verb)
        self.lastTarget, self.lastStatus, self.lastItem = "", "", None
        self.lastForget, self.battleSaid, self.autoPresses = None, [], 0
        before, page, fought = self._battleText(), self._battlePage(), self._inBattle()
        try:
            out = method(args)
        except ActionError as exc:
            if self.battleSaid:
                raise ActionError(f"{exc}{self._battleSaidLine()}") from exc
            raise
        out = out + self._battleSaidLine() if self.battleSaid else out
        return self._watchBattle(self._throughChallenge(out), before, page, fought)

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
            player = client.game_state().get("player") or {}
            said = " ".join((client.screen().get("dialog_text") or "").split())
        except (MGBAError, ValueError):
            return ""
        maps, beaten = rommaps.load(), self.nav.beatenTrainers()
        if not said or maps is None or beaten is None:
            return ""
        intros = tiles.trainerIntros(maps.rom, player.get("map_bank"), player.get("map_number"))
        return said if any(text == said and trainer not in beaten for trainer, text in intros.items()) else ""

    def _battleSaidLine(self) -> str:
        said = " / ".join(f'"{t}"' for t in self.battleSaid)
        return f" (before that {BATTLE_SAID}{said})"

    def _inBattle(self) -> bool:
        try:
            return bool(self.client.game_state().get("in_battle"))
        except (MGBAError, ValueError, AttributeError):
            return False

    def _battleText(self) -> str:
        try:
            return battleText(self.client) if self.client.game_state().get("in_battle") else ""
        except (MGBAError, ValueError, AttributeError):
            return ""

    def _battlePage(self) -> str:
        """The battle page on screen, "" for none."""
        if not self._battleText():
            return ""
        pages, shown = battlePages(self.client)
        return pages[shown] if pages and shown is not None else ""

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
        expired, quiet, last, ended = self._gameDeadline(BATTLE_WATCH), None, None, False
        while not expired():
            try:
                if not self.client.game_state().get("in_battle"):
                    # the A on a challenge's last page returns before in_battle is set, while the battle fades in
                    if not fought and dialog.battleStarting(self.client):
                        time.sleep(MENU_TAP_DELAY)
                        continue
                    ended = True
                    break
                menu = battleMenu(self.client.screen().get("callback2"))
                text = battleText(self.client)
                raw = self.client.peek(BATTLE_TEXT, BATTLE_TEXT_LEN)
                pages, shown = battlePages(self.client)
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
                if shown is not None and (PAGE_BREAK in body or body.endswith(PAUSE_UNTIL_PRESS)
                                          or pages[-1].endswith("?")):
                    if said.endswith("?") or self.autoPresses >= AUTO_A_PRESSES:
                        break
                    if said and self._pagePrinted():  # empty: the moment right after a tap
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


# --------------------------------------------------------------------------
# Heal advice: is a trip to the nurse actually worth the walk?
# --------------------------------------------------------------------------

# A Pokemon Center trip costs nothing but turns, and turns are the only thing
# this harness is short of. So the advice is tied to the party as it actually
# is, and there are exactly three things a nurse fixes that the player cannot:
# a status condition, missing HP, and spent PP. Half is the threshold for the
# latter two because below half you are one bad fight from a whiteout, and
# above it a detour costs more than it buys.
HEAL_HP_FRACTION = 0.5
HEAL_PP_FRACTION = 0.5


class PPWatcher:
    """The highest PP ever seen for each move, which is the only maximum we get.

    GAME_STATE reports a move's current PP and its PP Up bonus, but never its
    maximum - that lives in a ROM table the emulator script doesn't read. The
    high-water mark is a lower bound on the real maximum, and an exact one from
    the first Pokemon Center visit onward, since a nurse fills every move.

    A lower bound is the right way to be wrong here. It can only make the
    harness quieter about PP than it should be; it can never invent a shortage
    and send the player across a route for a move that was already full.
    """

    def __init__(self):
        self._seen: dict[tuple, int] = {}

    @staticmethod
    def _key(mon: dict, move: dict) -> tuple:
        # PP Ups are part of the identity, not a correction to it: using one
        # raises the maximum, so the old mark is stale and deserves to be
        # rebuilt rather than trusted.
        return (mon.get("species_id"), mon.get("nickname"),
                move.get("name"), move.get("pp_up", 0))

    def observe(self, party: list):
        """Fold one turn's party into the marks. Safe to call every turn."""
        for mon in party or []:
            for move in mon.get("moves") or []:
                key = self._key(mon, move)
                pp = int(move.get("pp") or 0)
                if pp > self._seen.get(key, -1):
                    self._seen[key] = pp

    def maxFor(self, mon: dict, move: dict):
        """Best known maximum for this move, or None if it has never been seen
        at anything we can call full."""
        return self._seen.get(self._key(mon, move)) or None

    # ---- persistence ------------------------------------------------------
    # The marks are learned by watching, so a restart used to throw away every
    # maximum this run had earned - and a harness restarted in front of a spent
    # move would then read that move's shortage as its maximum and say nothing.
    # Saving them alongside the turn counter and the pursuit is the same bargain
    # those make: the things that took a run to learn survive one.

    def asDict(self) -> dict:
        """JSON-safe marks. The tuple key is stored as its own JSON text so a
        nickname can contain anything the naming screen allows."""
        return {json.dumps(list(key)): pp for key, pp in self._seen.items()}

    @classmethod
    def fromDict(cls, data) -> PPWatcher:
        """Rebuild from asDict(). Anything unreadable is dropped rather than
        raised on: a lost mark costs one silent turn, and observe() earns it
        back the moment the move is seen full again."""
        watcher = cls()
        for key, pp in (data or {}).items():
            try:
                watcher._seen[tuple(json.loads(key))] = int(pp)
            except (TypeError, ValueError):
                continue
        return watcher


def healReasons(party: list, watcher: PPWatcher | None = None) -> list:
    """Everything a nurse would fix right now, one short phrase each.

    An empty list is a real answer - the party is fine - and is reported as
    plainly as a full one, because "no reason to heal" is what stops the model
    walking back to the Center between every patch of grass.
    """
    reasons = []
    for mon in party or []:
        if mon.get("is_egg"):
            continue           # an egg has no HP, no status and no moves
        label = mon.get("nickname") or mon.get("species") or "?"

        status = (mon.get("status") or "OK").upper()
        if status not in ("OK", ""):
            reasons.append(f"{label} is {status}")

        maxHp = int(mon.get("max_hp") or 0)
        hp = int(mon.get("hp") or 0)
        if maxHp > 0 and hp < maxHp * HEAL_HP_FRACTION:
            where = "has fainted" if hp <= 0 else (
                f"is on {hp}/{maxHp} HP ({100 * hp / maxHp:.0f}%)")
            reasons.append(f"{label} {where}")

        for move in mon.get("moves") or []:
            if not move.get("name"):
                continue           # an empty slot is not a move with no PP
            full = watcher.maxFor(mon, move) if watcher else None
            pp = int(move.get("pp") or 0)
            # Zero is the one shortage that needs no maximum to recognise, and
            # it is the worst one: the move cannot be used at all. Reporting it
            # only when the high-water mark happens to be known is how a move
            # already spent when the harness started stayed invisible - the
            # mark was zero, so `full` was falsy, so the block below skipped it
            # and HEALING went on claiming every move was above half its PP.
            if pp <= 0:
                reasons.append(f"{label}'s {move.get('name')} is out of PP "
                               f"and cannot be used")
            elif full and pp < full * HEAL_PP_FRACTION:
                reasons.append(f"{label}'s {move.get('name')} is on "
                               f"{pp}/{full} PP")
    return reasons


# Commands that walk the player, for _stuckOnDialog below. A refusal raised
# before any of these ever reaches the navigator (wrong context, dialog
# already known to be open) does not count as evidence of anything - see
# where this is used.
# A press that turned the player in place: the controls answered, so _stuckOnDialog's streak clears.
TURNED = " - you turned to face "
WALK_VERBS = {"move", "goto", "talk", "examine", "heal", "train", "catch", "collect"}
# A walk that started where it was going (follow.py's talk and examine, _describeRun): it pressed A or did nothing,
# so no direction refused it.
ARRIVED_IN_PLACE = re.compile(r"^walked 0 step\(s\) to |: you were already there, so nothing happened")

def _frozenWay(entry: dict) -> str:
    """The direction a walk that went nowhere tried: move's own, a goto's "heading X", else its verb."""
    action = str(entry.get("action", "")).split()
    if len(action) > 1 and action[0].lower() == "move" and action[1].lower() in DIR_ALIASES:
        return DIR_ALIASES[action[1].lower()]
    heading = re.search(r"heading (\w+)", str(entry.get("result", "")))
    return heading.group(1) if heading else (action[0].lower() if action else "")


# How many turns in a row a walking command can fail to move the player at
# all before that is treated as an unskippable dialog or cutscene the box
# test missed, rather than a coincidence. One such turn happens on an
# ordinary wall; the same tile refusing every direction tried, turn after
# turn, is what the "trying to move instead of pressing A" symptom looks
# like from RAM.
STUCK_ALERT_TURNS = 2


def _ramTuple(state: dict) -> tuple | None:
    player = state.get("player") or {}
    values = (player.get("map_bank"), player.get("map_number"),
             player.get("x"), player.get("y"))
    return None if any(v is None for v in values) else values


def _partyWiped(state: dict) -> bool:
    """True once every non-egg party member is at 0 HP.

    The blackout's text is no field message box, and it can run with
    in_battle already back to False - so the box test can miss it and hand
    the model an ordinary overworld report while the game is ignoring
    everything except A. Party HP is the one signal that sequence cannot
    hide from, and it is self-clearing, since a blackout always ends with a
    full heal.
    """
    party = [m for m in (state.get("party") or []) if not m.get("is_egg")]
    return bool(party) and all(int(m.get("hp") or 0) <= 0 for m in party)


# How observe starts the sentences it writes into dialogText when the game shows none of its own, and what NOTE
# says instead (None: the sentence itself). Its "nothing else can happen" alone had the model `wait` a dozen turns.
HARNESS_BOX = {"Your Pokemon have all fainted.": "Your Pokemon have all fainted. Press A to move the game's messages on "
                                                  "until you are back at a Pokemon Center: waiting does not move them.",
               "Several turns of trying to walk": None}


def _boxToNote(obs) -> None:
    """The harness's own sentence goes to NOTE, so the box block's "It says:" quotes only the game."""
    start = next((s for s in HARNESS_BOX if obs.dialogText.startswith(s)), None)
    if start is not None:
        obs.note = " ".join(n for n in (HARNESS_BOX[start] or obs.dialogText, obs.note) if n)
        obs.dialogText, obs.dialogTextLive = "", False


def _ballCount(state: dict) -> int:
    """How many Poke Balls of any kind are in the bag.

    Counted rather than listed because the only decision it feeds is "can you
    catch anything at all", and a model told it has three balls behaves the
    same as one told it has three Great Balls and a Poke Ball.
    """
    pocket = ((state.get("bag") or {}).get("poke_balls")) or []
    return sum(int(item.get("quantity") or 0) for item in pocket
               if "ball" in str(item.get("name", "")).lower())


# --------------------------------------------------------------------------
# Pursuit: the walking goal that outlives the turn that set it
# --------------------------------------------------------------------------

# The commands that mean "I am going somewhere to do something", as opposed to
# "I am dealing with what is in front of me right now". Only these are worth
# remembering past their own turn.
INTENT_VERBS = ("catch", "train", "goto", "collect", "heal")

# The two that are not finished by arriving anywhere: both walk to grass and
# then wait to be attacked, so the battle that interrupts them is the point of
# them. Everything else is done when it gets where it was going.
PACING_VERBS = ("catch", "train")

# Navigator statuses that mean the goal was reached, so there is nothing left to
# remember. Everything else - interrupted, stuck, gave_up, no_encounter, and
# above all `encountered` - means the goal is alive and unfinished.
DONE_STATUSES = ("arrived", "healed")

# Navigator statuses _recordMove keeps as a failure. `interrupted` is not one: a battle or a box stopped the walk.
FAILED_STATUSES = ("stuck", "no_route", "gave_up")


def _moveKey(verb: str, target: str) -> str:
    """Memory.recordFail's key: the matched label, so "Route4" and "Route 4" are one command."""
    return f"{verb} {target}".lower()


@dataclass
class Pursuit:
    """A walking goal the model set, remembered until it is actually reached.

    The bug this exists for: the report is written from the present tense of the
    screen, and a battle replaces the whole screen. Six turns of `use ember`
    push the `catch pidgey` that started it all out of the history, so by the
    time the battle ends the only record that the player came out here for a
    reason is gone - and the model, reading a report that says nothing about
    catching, walks off to the next objective. Catching a Pokemon then only ever
    happens when a human asks for it in the same breath.

    `catch` is the sharp case, because it is the one command that *succeeds by
    being interrupted*: it paces the grass until something jumps out, so the
    battle is not an accident on the way to the goal, it is the goal. But the
    same forgetting happens to a `goto` cut short by a trainer halfway down a
    route, so everything in INTENT_VERBS gets remembered the same way. Small
    models especially do not infer "I was walking somewhere" from a map.

    It is stored in memories.json rather than in the process, because a hunt is
    exactly the sort of thing an operator restarts the harness in the middle of.
    """

    verb: str
    target: str = ""
    turn: int = 0

    @property
    def command(self) -> str:
        """The command that resumes it - which is the command that set it."""
        return f"{self.verb} {self.target}".strip()

    def asDict(self) -> dict:
        return {"verb": self.verb, "target": self.target, "turn": self.turn}

    @classmethod
    def fromDict(cls, raw) -> Pursuit | None:
        if not isinstance(raw, dict) or not raw.get("verb"):
            return None
        return cls(verb=str(raw["verb"]), target=str(raw.get("target") or ""),
                   turn=int(raw.get("turn") or 0))


# --------------------------------------------------------------------------
# Observation: everything the model gets to see this turn
# --------------------------------------------------------------------------


@dataclass
class Observation:
    turn: int
    state: dict                         # full GAME_STATE
    fix: dict | None                    # locationTracker fix, None if unknown
    screen: dict = field(default_factory=dict)
    inBattle: bool = False
    battleReport: str = ""
    battleMessage: str = ""             # the battle's text box (battlePages), "" at "What will X do?"
    recommendation: str = ""
    healReasons: list = field(default_factory=list)  # why a nurse would help
    moveSlots: list = field(default_factory=list)   # [(moveName, slotIndex)]
    destinations: list = field(default_factory=list)
    screenshotPath: Path | None = None
    note: str = ""                      # harness-level warnings for the model
    objectiveText: str = ""             # from objectives.renderObjective
    hiddenPlaces: list = field(default_factory=list)   # patterns this objective hides
    hiddenReason: str = ""              # why, told to the model if it asks anyway
    hidden: int = 0                     # how many destinations were filtered out
    visited: set | None = None          # Memory.visited keys; None marks no exit
    namingOpen: bool = False            # the keyboard screen is asking for a name
    namingSoFar: str = ""               # what is already typed into it
    menuScreen: str = ""                # callback2 of a full screen over the map (PlayerAI._menuScreen)
    held: bool = False                  # the game holds the player with no box drawn: a field menu (START, the PC's)
    menu: dict | None = None            # a list menu up, from RAM (menus.read): its lines and the cursor's line
    liveRequest: str = ""               # a short-term ask from the operator GUI
    requestBlock: str = ""              # how the report shows it (Watcher.requestBlock)
    dialogOpen: bool = False            # a message box is covering the screen
    dialogText: str = ""                # what it says, if gStringVar4 is known
    dialogTextLive: bool = False        # ...and that text is current, not stale
    choiceOpen: bool = False            # a YES/NO menu is waiting on an answer
    choiceCursor: str = ""              # which of the two it is currently on
    noDialogNotice: str = ""            # the button (A or B) last pressed at no box; say so outright
    lostOnMap: bool = False             # our tile is one nobody could stand on
    pursuit: Pursuit | None = None    # the walking goal still outstanding
    pursuitFailed: dict | None = None  # Memory.failedMove of that goal from this map
    foeSpecies: str = ""                # who is across from us, in battle
    trainerBattle: bool = False         # more than one enemy Pokemon: not wild
    foeFainted: bool = False            # in battle, the foe across from us is at 0 HP
    foeCount: int = 0                   # a trainer's Pokemon, the balls the game shows
    foeLeft: int = 0                    # ...of those, how many can still fight
    sendOut: bool = False               # the party menu up must send someone out (sendOutMenu)
    partyMenu: dict | None = None       # one Pokemon's menu open on the party list (partySubmenu)
    changeOffer: str = ""               # a trainer's offer to change Pokemon: "question", "list" (changeOffer) or ""
    nextFoe: str = ""                   # the Pokemon that trainer sends out next (nextFoe)
    balls: int = 0                      # Poke Balls in the bag, all kinds
    safari: dict | None = None          # Safari Balls and steps left in the Safari Zone (safariCounts)
    safariBattle: bool = False          # the battle's menu is BALL, BAIT, ROCK and RUN
    learn: object = None                # move_learn.Pending, if a prompt is up
    learnBlock: str = ""                # the ranked advice for that prompt
    teachBlock: str = ""                # teach.block: an HM nobody knows, and whom to teach it
    screenMap: str = ""                 # the screen as text (tiles.screenMap), out of battle
    people: str = ""                    # PEOPLE and THINGS NEAR YOU (npcs.report), out of battle
    toldBlock: str = ""                 # what the last closed box said (dialog.Conversation.update)
    lossBlock: str = ""                 # lossBlock: trainers lost to and not beaten since, out of battle

    # ---- rendering --------------------------------------------------------

    def render(self, cfg: Config, history: list) -> str:
        blocks = [f"=== TURN {self.turn} ==="]
        if cfg.goal:
            blocks.append(f"WHAT YOUR OPERATOR ASKED FOR: {cfg.goal}")
        if self.requestBlock:
            blocks.append(self.requestBlock)
        if self.objectiveText:
            blocks.append(self.objectiveText)
        if not self.inBattle:
            blocks.append(self.lossBlock)
        # Before anything else about the world: if a box or a keyboard is up,
        # none of the world matters this turn.
        if self.namingOpen:
            blocks.append(self._namingBlock())
        elif self.menuScreen:
            blocks.append(self._menuBlock())
        elif self.dialogOpen:
            blocks.append(self._dialogBlock())
            # After the box, not instead of it: the model still needs to know
            # it cannot walk, and this is the part it must not skim.
            if self.choiceOpen:
                blocks.append(self._choiceBlock())
            elif self.menu and not self.held:
                blocks.append(self._listMenuBlock())
        elif self.menu:
            blocks.append(self._listMenuBlock())
        elif self.noDialogNotice:
            blocks.append(self._noDialogBlock())
        blocks.append(self.toldBlock)  # right after the box block: what the closed box said goes in front
        blocks.append(self._situation())
        if self.learn is not None:
            # Deliberately instead of the battle report, not alongside it. The
            # game is still `in_battle` here, so everything the battle branch
            # below prints is true of the fight underneath and false of the
            # screen: a damage table invites `use ember`, `use` is four button
            # presses, and those presses go into a move list. The two blocks
            # cannot both be obeyed, so only one of them is shown.
            blocks.append(self.learnBlock)
        elif self.inBattle and self._screenCovered():
            # A battle is still running underneath a nickname keyboard - the
            # catch succeeded, the screen moved on, and in_battle stays set
            # until the naming is done. Everything the battle branch prints
            # below invites a battle command, and every battle command in here
            # is four or five button presses. Printed under "an on-screen
            # keyboard is up", that is a straight contradiction, and the model
            # settles it the way anyone would: by believing the bigger, more
            # concrete half and answering the battle. The presses then go into
            # the keyboard, and the Pokemon you just caught ends up called
            # TUNOIJDEXM. So while the screen is covered, the battle is not
            # asking you anything, and the report does not pretend otherwise.
            pass
        elif self.inBattle and self.safariBattle:
            # No damage table, party or bag: none of them takes part, and `use` would throw a ball.
            blocks.append(self._safariBlock())
        elif self.inBattle:
            blocks.append(self.battleReport)
            if self.trainerBattle:
                # Without it the model reads the first foe's faint as the
                # battle's end. The game shows these as balls, so a player knows.
                blocks.append(f"TRAINER BATTLE: the trainer has {self.foeCount} Pokemon, "
                              f"{self.foeLeft} still able to fight. You cannot run.")
            # A fainted foe leaves only text to press through, and a pick
            # below that line invites a move that cannot land.
            if self.recommendation and not self.foeFainted:
                blocks.append(self.recommendation)
            # Deliberately after the calculator's pick, because when the foe is
            # the one we came to catch the two blocks disagree - the calculator
            # is advice for winning a fight, and winning this one loses the
            # Pokemon. The one that has to be believed goes last and says so.
            blocks.append(self._pursuitBlock(cfg))
            # The party matters in battle too - `switch` is only a real option
            # if the model can see what else is alive and how healthy it is.
            blocks.append(self._party())
            blocks.append(self._bag(cfg.bagLimit))
        else:
            if not self._screenCovered():
                blocks += [self.screenMap, self.people]
            blocks.append(self._party())
            blocks.append(self.teachBlock)
            # `heal` is a walking command, so it belongs with the places for
            # exactly the same reason: offering it while a box is up would
            # contradict the block that just said you cannot walk.
            if not self._screenCovered():
                blocks.append(self._healing())
            # No point listing places to walk to in the same breath as
            # refusing to walk - that is the contradiction the model would
            # resolve by walking.
            if cfg.showDestinations and not self._screenCovered():
                blocks.append(self._places(cfg.destinationLimit))
            # Out here it is a reminder rather than a correction, so it sits
            # with the other things you could walk to and do.
            blocks.append(self._pursuitBlock(cfg))
        if self.note:
            blocks.append(f"NOTE: {self.note}")
        if history:
            blocks.append(self._history(history, cfg.historyLength))
            blocks.append(self._recall(history, cfg.recallLength))
        blocks.append(self._commandHelp())
        return "\n\n".join(b for b in blocks if b)

    def _screenCovered(self) -> bool:
        """Something has taken the pad: a keyboard, or a text box.

        Not "can I walk" - that was the only thing it used to gate, but it is
        the same question for a battle. Whatever is underneath, while one of
        these is up every button press belongs to it.
        """
        return (self.namingOpen or bool(self.menuScreen)
                or self.dialogOpen)

    def legalVerbs(self) -> set:
        """The commands this turn's report offers - the menu, as a set."""
        return {c.name for c in COMMANDS if self.offers(c)}

    def offers(self, command: Command) -> bool:
        """Whether this turn's report offers the command: its context, a list menu for a listmenu one, or switch at a
        trainer's change question."""
        return (command.context in ("any", self.context) or (command.context == "listmenu" and bool(self.menu))
                or (self.context == "safari" and command.name in SAFARI_VERBS)
                or (command.name == "switch" and self.changeOffer == "question"))

    @property
    def context(self) -> str:
        """Which slice of the command table is legal right now.

        One definition, used twice: to decide what the report offers (below)
        and to decide what Actions.execute will actually run. Those used to be
        the same list only by coincidence - the report would take `bag` off the
        menu during a naming screen and the harness would still happily run it,
        which is how the keyboard got typed into.
        """
        if self.namingOpen:
            return "naming"
        if self.menuScreen:
            return "menu"
        # Ahead of the battle branch, and ahead of `choice` only for the list
        # stage: the two message stages of a learn prompt really are yes/no
        # questions and are answered with the commands that answer those. The
        # list is its own thing, and every battle command is wrong while it is
        # up.
        if self.learn is not None and self.learn.stage == "list":
            return "learn"
        if self.choiceOpen:
            # A question is its own context, and a narrower one than dialog:
            # `press` stays available, but `yes` and `no` are the answers, and
            # listing them is what keeps the model from reaching for B.
            return "choice"
        if self.dialogOpen:
            return "dialog"
        if self.inBattle:
            return "safari" if self.safariBattle else "battle"
        return "overworld"

    def _safariBlock(self) -> str:
        balls = (self.safari or {}).get("balls", 0)
        foe = f"the wild {self.foeSpecies}" if self.foeSpecies else "the wild Pokemon"
        return "\n".join([
            "SAFARI ZONE BATTLE",
            "  Your Pokemon do not fight here. The battle menu is BALL, BAIT, ROCK and RUN.",
            f"  `bag safari ball` throws one of your {balls} Safari Balls at {foe}.",
            "  `bag bait`: it is less likely to run away, and harder to catch.",
            "  `bag rock`: it is easier to catch, and more likely to run away.",
            "  `run` leaves the battle. The foe may run away after any turn."])

    def _menuBlock(self) -> str:
        name, leave = FIELD_MENUS.get(self.menuScreen, ("", ""))
        if not name:
            return "\n".join([  # noqa: FLY002 - one prompt line per item
                "A FULL SCREEN IS UP, COVERING THE MAP.",
                ("  You are not on the map: walking, talking and `goto` do "
                 "nothing here. Look at the screenshot and use `press` for "
                 "what it asks.")])
        if self.partyMenu:
            leave = "B goes back to the party list, and B again closes that"
        return "\n".join([
            f"A FULL SCREEN IS OPEN OVER THE MAP: {name}.",
            *([f"  On it, {partyMenuLine(self.partyMenu)}."] if self.partyMenu else []),
            (f"  You are not on the map: walking, talking and `goto` do nothing "
             f"until it is closed. {leave[0].upper()}{leave[1:]}."),
            (f"  The arrows only move around inside it. Left open for "
             f"{MENU_ESCAPE_TURNS} turns, the harness closes it for you.")])

    def _namingBlock(self) -> str:
        if intro := offmap.namingBlock(self.state, self.namingSoFar):
            return intro
        lines = ["THE GAME IS ASKING YOU TO NAME SOMETHING.",
                 ("  An on-screen keyboard is up. Do NOT try to walk or to press "
                 "letters one at a time - that is how a Pokemon ends up called "
                 "FFFF.")]
        if self.namingSoFar:
            lines.append(f'  Typed so far (it will be cleared first): '
                         f'"{self.namingSoFar}"')
        lines.append("  Answer with `name <what to call it>`, using 1-10 "
                     "letters, and the keyboard will be typed and confirmed for "
                     "you.")
        # A nickname is the one thing in this whole run that is purely the
        # model's own, and it is stuck on that Pokemon for the rest of the
        # playthrough - so ask for something with a bit of character. It also
        # makes every later report easier to read: SPARKY and PEBBLES are
        # easier to tell apart at a glance than PIKACHU and GEODUDE.
        lines.append("  Make it cute or silly - a pun on the species, a food, "
                     "a tiny joke. SPARKY, NOODLE, SIR LEAF and BONK are all "
                     "better than naming it after its own species. Letters and "
                     "spaces only, and pick something you have not used on "
                     "another Pokemon already.")
        return "\n".join(lines)

    def _dialogBlock(self) -> str:
        if self.held and self.menu:
            return self._listMenuBlock()
        if self.held:
            return "\n".join([  # noqa: FLY002 - one prompt line per item
                "THE GAME IS HOLDING YOU: A BOX, A MENU OR A SCENE IS UP.",
                ("  You cannot walk until it ends. Look at the screenshot to "
                 "see which it is."),
                ("  In a menu (the PC's, a shop's) the arrows move the cursor, "
                 "A picks the line it is on and B backs out. In text, A reads on.")])

        lines = ["A TEXT BOX IS OPEN ON SCREEN."]
        if self.dialogText:
            flat = " ".join(self.dialogText.split())
            lines.append(f'  It says: "{flat[:DIALOG_TEXT_CAP]}"')
            # Only hedge when the text is actually hedgeable. gStringVar4 keeps
            # the last message long after its box has gone, so the caveat is
            # honest there - but a battle message is read live out of its own
            # buffer, and warning the model that accurate text might be stale
            # teaches it to ignore the one line on screen that is certain.
            if not self.dialogTextLive:
                lines.append("  (That text is the last message the game wrote, "
                             "which it keeps after a box closes - so it may be "
                             "older than what is on screen.)")
        lines.append("  While text is on screen the game ignores every button "
                     "except A and B. You cannot walk anywhere, and no amount "
                     "of moving will change that.")
        # With a menu up these two buttons stop being "advance" and "also
        # advance" and become two different answers, so the advice above it has
        # to be withdrawn rather than added to.
        if self.choiceOpen:
            lines.append("  This box is NOT waiting to be advanced - see the "
                         "question below it.")
        else:
            lines.append("  Press A to advance the text. Long conversations take "
                         "several presses; keep going until the box is gone.")
        if self.dialogText:
            lines.append(dialog.READ_IT)
        return "\n".join(lines)

    def _listMenuBlock(self) -> str:
        says = [f'  The text box says: "{" ".join(self.dialogText.split())[:DIALOG_TEXT_CAP]}"'] if self.dialogText else []
        return "\n".join([
            "THE GAME IS HOLDING YOU: A MENU IS UP. YOU CANNOT WALK UNTIL IT CLOSES.",
            f"  {menus.describe(self.menu)}",
            *says,
            ("  `pick <line>` picks a line by its words or number, e.g. `pick 2`. Up and down move the cursor, "
            "A picks the line it is on, B backs out.")])

    def _choiceBlock(self) -> str:
        """Say that the box is a question, and that B is one of the answers.

        This is the block that stops a starter going unnamed. Every other piece
        of the report treats a message box as something to get through: "press A
        to advance", "keep going until the box is gone", "the game ignores every
        button except A and B". All of that is true of a wall of text and all of
        it is wrong here, because B is not a faster A - it is NO. A model that
        has been told twice that B is safe will use it, the question is answered
        no, and the one naming screen in the run is gone for good with nothing on
        screen to suggest anything was missed.

        So the question is quoted on its own, the two buttons are given their
        real meanings, and `yes`/`no` are offered so the answer never has to be
        assembled out of cursor moves.
        """
        lines = ["THE BOX IS ASKING YOU A QUESTION - YES or NO."]
        if self.dialogText:
            flat = " ".join(self.dialogText.split())
            lines.append(f'  The question: "{flat[:200]}"')
        if self.choiceCursor:
            lines.append(f"  The cursor is on {self.choiceCursor.upper()} right "
                         f"now. A picks whatever it is on.")
        lines.append("  B does NOT skip this and it does NOT advance the text. "
                     "B answers NO. So does walking away from it - there is no "
                     "neutral button here, and no way to come back and answer "
                     "again later.")
        lines.append("  Answer with `yes` or `no`, which moves the cursor and "
                     "confirms for you. Decide which one you actually want "
                     "before you answer.")
        # The question that costs the most to get wrong, and the one the model
        # is most likely to reflex past, because it arrives in the middle of a
        # long unskippable conversation where B really had been harmless.
        if "nickname" in self.dialogText.lower():
            lines.append("  This one is the nickname prompt. YES opens the "
                         "keyboard and lets you name it; NO leaves it called "
                         "after its own species forever. You want YES.")
        return "\n".join(lines)

    def _noDialogBlock(self) -> str:
        """Contradict the hallucination outright, once it has started.

        Saying nothing about dialog is not the same as saying there is none.
        The model is looking at a 240x160 screenshot with a strong prior that
        a gym contains a trainer who talks, and silence in the report leaves
        that prior unopposed - it will narrate a conversation nobody is
        having and press A at it indefinitely. Only shown once the pressing
        has actually started, so an ordinary turn is not cluttered with a
        denial of something nobody suggested.
        """
        button = self.noDialogNotice
        again = f"  Pressing {button} again will do the same nothing."
        if button == "A":  # only A talks to someone
            again += (" To talk to someone you have to be standing next to them and facing "
                      "them - use `goto` to walk to them by name, which handles that for you.")
        return "\n".join([
            "THERE IS NO TEXT BOX ON SCREEN.",
            (f"  You pressed {button} and nothing answered. Whatever the screenshot "
            "looks like, nobody is talking to you: there is no conversation "
            "to advance and no menu waiting on you."),
            again])

    def _situation(self) -> str:
        p = self.state.get("player", {})
        lines = ["WHERE YOU ARE"]
        if self.inBattle:
            lines.append("  You are in a BATTLE. The overworld map is not visible.")
            menu = BATTLE_MENUS.get(self.screen.get("callback2"), "")
            active = (self.state.get("battle") or {}).get("player_active") or {}
            out = f"{active.get('nickname') or active.get('species', '?')} ({active.get('species', '?')})"
            if menu and self.learn is None and self.sendOut:
                lines.append(f"  The {menu} is open over the battle: {SEND_OUT_HINT}.")
            elif menu and self.learn is None and self.changeOffer == "list":
                lines.append(f"  The {menu} is open over the battle: you are choosing who faces {self.nextFoe}. "
                             f"`switch <name>` sends that one in, B keeps {out} in. {self.nextFoe} comes out "
                             f"either way.")
            elif menu and self.learn is None:
                lines.append(f"  The {menu} is open over the battle." + (
                    "" if self.partyMenu else " Press B to back out to the battle menu."))
            elif self.battleMessage:
                lines.append(f'  The battle\'s text box says: "{self.battleMessage}"')
            if menu and self.learn is None and self.partyMenu:
                lines.append(f"  On it, {partyMenuLine(self.partyMenu)}.")
            if self.changeOffer == "question" and not menu:
                lines.append(f"  The trainer is about to send out {self.nextFoe}, and you may change Pokemon "
                             f"before it does. `no` keeps {out} in, `switch <name>` sends that one in instead, "
                             f"and A answers YES and opens the party list.")
            # A menu's own line says how to leave it: an A here would open what the cursor is on
            elif self.foeFainted and not menu:
                # A model reads 0 HP as the battle being over and reaches for
                # map commands while the EXP and prize text still has to play.
                # Not "the battle is ending": a trainer may send out another.
                if self.trainerBattle and self.foeLeft:
                    lines.append(f"  The foe has fainted, but the trainer has {self.foeLeft} more "
                                 "Pokemon to send out. Press A to move the text on.")
                else:
                    lines.append("  The foe has fainted, but the battle is not over yet: "
                                 "the game still has text to show. Press A to move it on. "
                                 "This report will say when you are back on the map.")
        elif self.menuScreen:
            lines.append("  Map:   behind the screen above; you are back on it "
                         "once that closes.")
        elif self.fix is not None:
            lines.append(f"  Map:   {self.fix['mapName']}  "
                         f"tile {tuple(self.fix['tile'])}")
        else:
            lines.append("  Map:   unknown - a dialog box, a cutscene or a "
                         "screen transition is covering the map.")
        lines.append(f"  RAM:   position ({p.get('x')}, {p.get('y')})  "
                     f"map id ({p.get('map_bank')}, {p.get('map_number')})")
        lines.append(f"  Money: ${p.get('money', 0):,}   Badges: {p.get('badges', 0)}")
        if self.safari:
            lines.append(f"  Safari Zone: {self.safari['steps']} steps and {self.safari['balls']} Safari Balls left. "
                         "When either runs out, the game sends you back to the gate.")

        # The message text deliberately isn't repeated here: gStringVar4 keeps
        # the last thing said long after its box has closed, so quoting it
        # unconditionally would put words on screen that aren't there. When a
        # box really is up, the block above has already shown them.
        return "\n".join(lines)

    def _party(self) -> str:
        party = self.state.get("party") or []
        if not party:
            return "YOUR PARTY\n  (empty)"
        lines = ["YOUR PARTY"]
        for i, pk in enumerate(party, 1):
            status = "" if pk.get("status") == "OK" else f" [{pk.get('status')}]"
            pct = 100 * pk.get("hp", 0) / max(1, pk.get("max_hp", 1))
            types = pk.get("type1", "?")
            if pk.get("type2") and pk["type2"] != pk.get("type1"):
                types += f"/{pk['type2']}"
            moves = ", ".join(f"{m['name']}({m['pp']}pp)" for m in pk.get("moves", []))
            lines.append(f"  {i}. {pk.get('nickname')} ({pk.get('species')}) "
                         f"Lv{pk.get('level')}  HP {pk.get('hp')}/{pk.get('max_hp')} "
                         f"({pct:.0f}%)  {types}{status}")
            if moves:
                lines.append(f"     moves: {moves}")
        return "\n".join(lines)

    def _bag(self, limit: int) -> str:
        """What you are carrying, by name, so an item can be asked for by name.

        The bag is the one part of the save that appeared nowhere in this report
        before, which left the model choosing items it could not know it had -
        and the only way to find out was to open the bag and go looking, which
        is the wandering this block exists to stop. Listing it also makes `bag
        <item>` usable the first time: a name copied off the report always
        matches.

        Key items are counted rather than named on purpose. Naming them invites
        trying one, and nothing in that pocket does anything in a battle.
        """
        bag = self.state.get("bag") or {}
        lines = ["WHAT IS IN YOUR BAG  (command: bag <item name>)"]
        usable = 0
        for key, label in BAG_POCKETS:
            entries = bag.get(key) or []
            if key == "key_items":
                if entries:
                    lines.append(f"  {label}: {len(entries)} of them, and none "
                                 f"of them does anything in a battle. There is "
                                 f"no reason to open this pocket.")
                continue
            # Named items the game refuses in a battle get tried over and over
            # (an Escape Rope against a trainer), so they are only counted.
            unusable = sum(1 for e in entries if e.get("battle_usage") == 0)
            entries = [e for e in entries if e.get("battle_usage") != 0]
            if not entries:
                lines.append(f"  {label}: " + (f"{unusable} item(s), none usable "
                             f"in a battle." if unusable else "empty."))
                continue
            usable += len(entries)
            names = ", ".join(f"{e.get('name')} x{e.get('quantity')}"
                              for e in entries[:limit])
            if len(entries) > limit:
                names += f", and {len(entries) - limit} more"
            if unusable:
                names += (f" (and {unusable} that "
                          f"{'does' if unusable == 1 else 'do'} nothing in a battle)")
            lines.append(f"  {label}: {names}")
        if not usable:
            return ("WHAT IS IN YOUR BAG\n  Nothing you could use in a battle. "
                    "Fight, switch or run.")
        lines.append("  Name the item and the pocket is handled for you: `bag "
                     "poke ball`, `bag potion`. You never need to press left or "
                     "right to change pocket yourself.")
        return "\n".join(lines)

    def _healing(self) -> str:
        """Say whether the nurse has anything to do, and name it if she does.

        The reasons are listed rather than summarised because a model told
        "your party is hurt" heals and moves on, while a model told "BULBY is
        on 6/23 HP" can also decide that a Potion, or one more fight, is the
        better answer.
        """
        if not (self.state.get("party") or []):
            return ""
        if not self.healReasons:
            return ("HEALING\n"
                    "  Nothing here needs a Pokemon Center: nobody is statused, "
                    "everyone is above half HP, and every move has more than "
                    "half its PP. Walking back to a nurse now would only cost "
                    "you turns.")
        lines = ["HEALING  (command: heal)",
                 "  A Pokemon Center would fix:"]
        for reason in self.healReasons:
            lines.append(f"    - {reason}")
        lines.append("  Heal before anything risky - a trainer, a cave, or a "
                     "long route. If you are already somewhere safe and only "
                     "one thing above is wrong, a Potion or one more fight may "
                     "be cheaper than the walk.")
        return "\n".join(lines)

    def _places(self, limit: int) -> str:
        # A lost fix has to be named as one. "Nowhere is reachable" is a
        # statement about the map; "I don't know where you are" is a statement
        # about the harness, and only the second one suggests the fix, which is
        # to walk a few tiles somewhere the map can be recognised from.
        if self.lostOnMap:
            return ("PLACES YOU CAN WALK TO\n"
                    "  I have lost track of exactly where you are on this map, "
                    "so I can't route you anywhere yet.\n"
                    "  Use `move` a few tiles - away from doorways and the edge "
                    "of the map - and it should sort itself out. `goto` will "
                    "work again once it does.")

        reachable = [e for e in self.destinations if e["found"]]
        if not reachable:
            body = ("PLACES YOU CAN WALK TO\n  (none reachable from here - use "
                    "`move` to explore)")
        else:
            lines = ["PLACES YOU CAN WALK TO  (command: goto <name>)"]
            for e in reachable[:max(limit, sum(1 for x in reachable if x.get("own")))]:
                back = ", the way you came in" if e.get("back") else ""
                new = (NOT_BEEN if self.visited is not None and e["category"] == EXIT_CATEGORY
                       and mapKey(e["map"]) not in self.visited else "")  # never in name: goto matches it
                lines.append(f"  {e['steps']:>4} steps  {e['name']}  "
                             f"[{e['category']}{back}] on {e['map']}{new}")
            body = "\n".join(lines)
        # Say that something was withheld and why. Silently shortening the list
        # would leave the model wondering where the lab went and arguing with
        # its own memory; one sentence turns a missing option into information.
        if self.hidden and self.hiddenReason:
            body += f"\n  Not listed right now: {self.hiddenReason}"
        beyond = sum(1 for e in self.destinations if e.get("beyondSafari"))
        if beyond and self.safari:
            body += (f"\n  Not listed: {beyond} place(s) farther than the {self.safari['steps']} steps the Safari "
                     "Zone has left.")
        return body

    @staticmethod
    def _lineCap(result: str) -> int | None:
        """How many characters of a result the history keeps: a box's words need more room, battle quotes all of it."""
        if BATTLE_SAID in result or BATTLE_MOVED in result:
            return None
        return 260 if dialog.SAYS in result or dialog.SAID in result else 180

    @staticmethod
    def _line(entry: dict) -> str:
        # `check` answers with a whole report; the history only needs the
        # gist of it, and the full text was already shown the turn it ran.
        result = " ".join(str(entry["result"]).split())
        cap = Observation._lineCap(result)
        if cap is not None and len(result) > cap:
            result = result[:cap - 3] + "..."
        return f"  turn {entry['turn']}: {entry['action']} -> {result}"

    def _history(self, history: list, limit: int) -> str:
        """The last few turns *of the situation we are in now*.

        Split by context, because one unbroken list is two conversations
        interleaved and the model answers the one it can see. Six turns of
        battle menus shove the walk that led into the battle off the end of the
        list; six turns of walking do the same to the fight you were in a
        minute ago. Each half is only noise to the other half's decision - what
        the other half is *for* is _recall(), which keeps a few lines of it.
        """
        if self.inBattle:
            # Only the battle going on now. Training battles come back to back,
            # one `train` turn apart, and the last one's "fainted" and "the
            # battle is over" read as this foe's.
            mine = history[self._battleStart(history):]
        else:
            mine = [e for e in history if not e.get("inBattle")]
        lines = [self._line(e) for e in mine[-limit:]]
        # The battle turns are hidden out here, but the jump in the turn numbers
        # is not. Name the gap rather than leave the model to explain it.
        if not self.inBattle and history and history[-1].get("inBattle"):
            fought = 0
            for entry in reversed(history):
                if not entry.get("inBattle"):
                    break
                fought += 1
            lines.append(f"  (then you fought a battle for {fought} turn(s). "
                         f"It is over now - you are back on the map.)")
        if not lines:
            return ""
        header = ("WHAT YOU HAVE DONE IN THIS BATTLE" if self.inBattle
                  else "WHAT YOU JUST DID")
        return "\n".join([header] + lines)

    @staticmethod
    def _battleStart(history: list) -> int:
        """Where the battle going on now begins in the history: its turns and the command before them that started
        it, logged out of battle since an entry holds the state its command began in."""
        start = len(history)
        while start and history[start - 1].get("inBattle"):
            start -= 1
        return max(0, start - 1)

    def _recall(self, history: list, limit: int) -> str:
        """In battle, the last few overworld turns: why you are standing here.

        Only in that direction. Walking away from a fight you have already won
        needs no reminder of how you won it, but fighting is something that
        *happens to* a plan, and the plan is off-screen for the duration.
        """
        if not self.inBattle or limit <= 0:
            return ""
        before = [e for e in history[:self._battleStart(history)] if not e.get("inBattle")][-limit:]
        if not before:
            return ""
        lines = ["WHAT YOU WERE DOING BEFORE THE BATTLE STARTED"]
        lines += [self._line(e) for e in before]
        # Only spell out the moral when no pursuit block already has. With one
        # up there this would be a second, vaguer version of the same sentence -
        # and in the catch case it would contradict it, since then the battle is
        # not an interruption of the plan, it is the plan.
        if self.pursuit is None:
            lines.append("  The battle interrupted that, and finishing the "
                         "battle does not finish it.")
        return "\n".join(lines)

    # ---- the goal you walked here for -------------------------------------

    def _pursuitBlock(self, cfg: Config) -> str:
        """Say out loud what the model came here to do, every turn until it is done."""
        p = self.pursuit
        if p is None:
            return ""
        age = max(0, self.turn - p.turn)
        when = "this turn" if age <= 0 else f"{age} turn(s) ago"
        if p.verb == "catch":
            return self._catchBlock(p, when, age, cfg)
        if p.verb == "train":
            return self._trainBlock()
        if self.pursuitFailed is not None:
            # A walk that ran out of steps here before: "run it again" would push the retry the record warns of.
            f = self.pursuitFailed
            return "\n".join([
                f"UNFINISHED: `{p.command}`",
                (f"  You started that {when}. It has failed {f['n']} time(s) from this map, "
                 f"the last at turn {f['turn']}: {f['why']}")])
        if not self.inBattle:
            return "\n".join([
                f"UNFINISHED: `{p.command}`",
                (f"  You started that {when} and were interrupted before you got "
                f"there. Run `{p.command}` again to carry on - it picks up from "
                f"wherever you are standing now - or choose a different goal on "
                f"purpose. Do not just drift off it.")])
        return "\n".join([
            f"YOU WERE PART-WAY THROUGH `{p.command}` WHEN THIS BATTLE STARTED",
            (f"  You set that {when}. The battle comes first, but winning it does "
            f"not finish it: run `{p.command}` again once you are back on the map.")])

    def _trainBlock(self) -> str:
        """The training reminder - deliberately the quietest block in here.

        A training battle needs no instructions: the damage table and the
        calculator's pick already say exactly what to do, and they are right,
        which is the whole difference between this and a catch. So in a battle
        this says one thing the other blocks cannot - that winning is the point
        and no ball is wanted - and out of one it answers the only question
        training actually raises, which is "what now?" after the battle ends.
        """
        if self.inBattle and self.liveRequest:
            # An ask from the operator outranks the training plan, and it may
            # be the ball this block would otherwise forbid.
            return ("YOU CAME OUT HERE TO TRAIN, BUT WHAT JUST CAME IN COMES "
                    "FIRST.\n  If it asks for something in this fight, do it; "
                    "otherwise win it.")
        if self.inBattle:
            return ("YOU CAME OUT HERE TO TRAIN, AND THIS IS THE FIGHT.\n"
                    "  Win it - the experience is the point, and nothing here "
                    "is worth a Poke Ball.")
        return ("YOU ARE TRAINING IN THE GRASS\n"
                "  `train` again to walk back and find the next wild battle. "
                "Keep going until the readiness line at the top of the report "
                "says you are ready, and `heal` when the party needs it - "
                "healing does not lose your place.")

    def _catchBlock(self, p: Pursuit, when: str, age: int,
                    cfg: Config) -> str:
        """The catch reminder, which is the whole reason any of this is here.

        A wild Pokemon is caught by *not* winning the fight, and every other
        block in a battle report is pointed at winning it - the damage table is
        sorted by how much it kills, and the calculator's pick is phrased as
        advice you need a reason to refuse. Reminding the model of the hunt in
        general terms loses to that. So this block contradicts it in the
        specific, in order, in the imperative.
        """
        want = (p.target or "it").upper()
        if not self.inBattle:
            lines = [
                f"YOU ARE STILL HUNTING A {want}",
                (f"  You decided to catch one {when} and you have not got it yet. "
                f"`catch {p.target}` walks to the grass it lives in and paces "
                f"there until one appears; run it again, and keep running it "
                f"after each wild battle, until a {want} is in your party."),
                "  Make sure you have Poke Balls first - the bag is only "
                "openable in battle, so buy them at a Poke Mart before the hunt "
                "if you are not sure." if not self.balls else
                f"  You are carrying {self.balls} Poke Ball(s)."]
            # Halfway to the timeout, stop asserting the goal and ask about it.
            # A reminder that only ever insists is one the model cannot answer,
            # and a hunt it has quietly stopped wanting still costs it a block
            # of contradiction in every wild battle until it expires.
            if age >= cfg.pursuitTimeout // 2:
                lines.append(
                    f"  That is a long time to be looking. Do you still want a "
                    f"{want}? If not, just do something else - any `goto`, "
                    f"`catch` or `collect` takes its place and this stops being "
                    f"mentioned. It is dropped on its own at "
                    f"{cfg.pursuitTimeout} turns.")
            return "\n".join(lines)

        if not self._foeIsHunted():
            foe = (self.foeSpecies or "this one").upper()
            return "\n".join([
                f"THIS IS NOT THE {want} YOU CAME FOR - it is a {foe}.",
                (f"  Beating it and running from it are both fine; save the balls. "
                f"Either way the hunt is not over, so `catch {p.target}` again "
                f"once you are back on the map.")])

        if self.trainerBattle:
            return "\n".join([
                f"THAT {want} BELONGS TO A TRAINER - YOU CANNOT CATCH IT",
                ("  Balls do not work on another trainer's Pokemon; the game will "
                "refuse and waste your turn. Win this fight normally, then "
                f"`catch {p.target}` again to find a wild one in the grass.")])

        if self.foeFainted:
            # The hunt ends only when the species reaches the party, not
            # when this one is lost.
            return "\n".join([
                f"THE {want} YOU CAME FOR HAS FAINTED - IT CANNOT BE CAUGHT NOW.",
                (f"  The hunt is not over. Once you are back on the map, "
                f"`catch {p.target}` again to find another.")])

        lines = [
            f"THIS IS THE {want} YOU CAME FOR. CATCH IT - DO NOT KNOCK IT OUT.",
            ("  A fainted Pokemon cannot be caught. The CALCULATOR'S PICK above "
            "is advice for winning a fight, and winning this one is how you "
            "lose the Pokemon - this is the reason not to take it."),
            ("  1. Attack with your WEAKEST move until its HP bar is low, and "
            "stop the moment it is. If it is already low, do not attack at all."),
            ("  2. `bag poke ball` to throw one. That one command opens the bag, "
            "finds the right pocket and throws it - do not steer the menu "
            "yourself."),
            ("  3. If the ball breaks, throw another. Putting it to sleep or "
            "paralysing it first makes them stick far better."),
        ]
        lines.append(f"  You are carrying {self.balls} Poke Ball(s)." if self.balls
                     else "  WARNING: you have no Poke Balls. You cannot catch "
                          "anything until you buy some, so just win or `run`.")
        return "\n".join(lines)

    def _foeIsHunted(self) -> bool:
        p = self.pursuit
        if p is None or not self.foeSpecies or not p.target:
            return False
        return _norm(self.foeSpecies) == _norm(p.target)

    def _commandHelp(self) -> str:
        # With a box up, the only legal context is the one every command shares
        # ('any'), which leaves press/wait/note/check and takes walking off the
        # menu entirely. Telling a model not to walk is weaker than not
        # offering it - the same reason objectives hide misleading places. The
        # same `context` now also gates execution, so this list is a promise
        # rather than a suggestion.
        lines = ["COMMANDS YOU CAN USE RIGHT NOW"]
        for cmd in COMMANDS:
            if self.offers(cmd):
                lines.append(f"  {cmd.usage:<34} {cmd.help}")
        return "\n".join(lines)


# --------------------------------------------------------------------------
# Brain: the ollama side, and the parser that makes text into a command
# --------------------------------------------------------------------------

SYSTEM_PROMPT = """You are playing Pokemon Leaf Green on a Game Boy Advance.

Each turn you get a screenshot and a written report of the game state, and you
choose exactly ONE action. Tools handle the hard parts for you: `goto` walks
whole routes, `bag <item>` finds an item in the right pocket and uses it, and
the battle table already tells you what each move will do. Prefer those over
pressing buttons one at a time - menus in particular are much harder to read
off a screenshot than they look, so name what you want and let the tool steer.

You are always working towards the objective at the top of the report. It is
marked done automatically when the game says so, so you never need to claim it
is finished - just work on it. If you have tried the same thing several times
and the report has not changed, that approach is not working: try a different
one, and `note` what you learned so you do not repeat it.

A battle is an interruption, not a new plan. Whatever you were walking towards
when it started is still waiting for you afterwards, and the report will keep
telling you what it was - finish the fight, then pick it back up. The one case
where the battle IS the plan is catching: if the report says the Pokemon in
front of you is one you came to catch, weaken it and throw a ball, and do not
knock it out.

Answer in exactly this format and nothing else:

THINK: <one short sentence about what you are doing and why>
ACTION: <one command from the list you were given>

Examples of well-formed answers:

THINK: The nurse can heal my hurt party, so I will walk to the Pokemon Center.
ACTION: goto pokemon center

THINK: I need four more levels before the rival, so I will go find a wild fight.
ACTION: train

THINK: Ember is super effective and should knock it out this turn.
ACTION: use ember

THINK: The wild Pidgey I came for is nearly out of HP, so it is ball time.
ACTION: bag poke ball

THINK: The clerk's box says the bridge north is closed until noon, so I will take the east road.
ACTION: press a

THINK: The keyboard is up for my new Charmander, and TOASTY suits it.
ACTION: name toasty

THINK: Growl is the weakest of the four and dropping it keeps both my attacks.
ACTION: forget growl
"""

# Anchored on the ACTION: line, but tolerant of the wrappers small models add
# around it (**ACTION:**, "action -", a bullet, a trailing period).
ACTION_RE = re.compile(r"^[\s>*\-•]*action\s*[:\-]?\s*(.+)$",
                       re.IGNORECASE | re.MULTILINE)
CLEAN_RE = re.compile(r"^[\s`*_\"'\[(]+|[\s`*_\"'.!\])]+$")


def parseCommand(reply: str):
    """Pull (verb, args) out of a model reply, or return None.

    Three passes, most trustworthy first: the ACTION: line the format asks for,
    a JSON object in case the model reached for tool-calling on its own, then
    any line whose first word is a verb we know - which catches the very common
    "it just answered `press a`" case.
    """
    if not reply:
        return None

    matches = ACTION_RE.findall(reply)
    for raw in reversed(matches):
        parsed = _parseLine(raw)
        if parsed:
            return parsed

    for blob in re.findall(r"\{[^{}]*\}", reply):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        verb = data.get("action") or data.get("command") or data.get("name")
        if verb:
            argument = data.get("argument") or data.get("arg") or data.get("target") or ""
            parsed = _parseLine(f"{verb} {argument}")
            if parsed:
                return parsed

    for line in reversed([ln for ln in reply.splitlines() if ln.strip()]):
        parsed = _parseLine(line)
        if parsed:
            return parsed
    return None


def _parseLine(line: str):
    """One candidate line -> (verb, args), if it starts with a command we know."""
    text = CLEAN_RE.sub("", line.strip())
    text = re.sub(r"^(?:think|reasoning|thought)\s*[:\-].*$", "", text,
                  flags=re.IGNORECASE).strip()
    if not text:
        return None
    tokens = [t for t in re.split(r"[\s,]+", text) if t]
    if not tokens:
        return None

    head = _norm(tokens[0])
    verb = VERB_LOOKUP.get(head)

    # A bare button or direction is an action even without a verb, and models
    # answer that way constantly.
    if verb is None and head in DIR_ALIASES:
        return "move", [DIR_ALIASES[head]] + tokens[1:]
    if verb is None and head.upper() in BUTTONS:
        return "press", tokens
    if verb is None:
        # Note the pool: difflib scores "now" against "no" at exactly the 0.8
        # cutoff, so a stray word of prose was being read as an answer to a
        # yes/no question. Those two are spelled or not meant.
        close = difflib.get_close_matches(head, FUZZY_POOL, n=1, cutoff=0.8)
        verb = VERB_LOOKUP[close[0]] if close else None
    if verb is None:
        return None

    args = [CLEAN_RE.sub("", t) for t in tokens[1:]]
    args = [a for a in args if a and _norm(a) not in ("to", "the", "at", "with")]

    # `move`/`go` reads as `goto` when what follows is a place, not a direction.
    if verb == "move" and args and _norm(args[0]) not in DIR_ALIASES:
        verb = "goto"
    return verb, args


class Brain:
    """One model call per turn, plus the retries that get a parseable answer."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = ollama.Client(host=cfg.ollamaHost) if cfg.ollamaHost else ollama
        self.lastReply = ""
        self.asks = []  # what Ollama said about each ask of this turn's decide, for the run log
        # Cleared the first time the server rejects `think` - not every model
        # accepts the parameter, and the harness is meant to be model-agnostic.
        self._supportsThink = True

    def preload(self):
        """Pay the model's load time once, at startup, not on turn one."""
        print(f"Loading {self.cfg.model} ...")
        started = time.time()
        reply = self._chat([{"role": "user", "content":
                             "Reply with exactly: ready"}])
        print(f"  model says: {reply.strip()[:60]}  ({time.time() - started:.1f}s)")

    def decide(self, report: str, imagePath: Path | None, legal: set | None = None):
        """Ask for a command. Returns (verb, args, rawReply) - verb may be None.

        `legal` is the set of verbs the report offered this turn. A command
        outside it is treated exactly like an unparseable reply - re-asked here
        and now, with the reason - rather than passed on to be refused by the
        harness. Both end in a correction; the difference is that this one costs
        a second or two and that one costs a whole turn of the game, and a model
        that has settled on the wrong command tends to settle on it repeatedly.
        """
        user = {"role": "user",
                "content": report + "\n\nWhat is your next action?"}
        if imagePath is not None and self.cfg.sendImage and imagePath.exists():
            user["images"] = [str(imagePath)]

        messages = [{"role": "system", "content": SYSTEM_PROMPT}, user]
        self.asks = []
        for attempt in range(self.cfg.parseRetries + 1):
            reply = self._chat(messages)
            self.lastReply = reply
            parsed = parseCommand(reply)
            if parsed is not None and (not legal or parsed[0] in legal):
                return parsed[0], parsed[1], reply
            if attempt < self.cfg.parseRetries:
                if parsed is None:
                    print("  (reply had no usable ACTION line, re-asking)")
                    correction = ("That reply had no usable ACTION line. Answer "
                                  "with only one line, in the form:\n"
                                  "ACTION: <command>")
                else:
                    print(f"  (`{parsed[0]}` isn't available this turn, re-asking)")
                    correction = (
                        f"`{parsed[0]}` is not one of the commands available "
                        f"this turn - the game is on a screen that does not "
                        f"accept it, and pressing its buttons anyway would go "
                        f"somewhere you don't want them to. Choose one of: "
                        f"{', '.join(sorted(legal))}. Answer with only one "
                        f"line:\nACTION: <command>")
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": correction},
                ]
        return None, [], self.lastReply

    def _chat(self, messages: list) -> str:
        kwargs = {
            "model": self.cfg.model,
            "messages": messages,
            "keep_alive": self.cfg.keepAlive,
            "options": {"temperature": self.cfg.temperature,
                        "num_predict": self.cfg.numPredict},
        }
        if self._supportsThink:
            kwargs["think"] = self.cfg.think

        try:
            response = self.client.chat(**kwargs)
        except (ollama.ResponseError, TypeError) as exc:
            if not self._supportsThink or "think" not in str(exc).lower():
                raise
            print("  (this model doesn't take a `think` setting; continuing "
                  "without it)")
            self._supportsThink = False
            kwargs.pop("think")
            response = self.client.chat(**kwargs)
        # a think-fallback calls client.chat twice: one ask, the last answer
        self.asks.append({key: response.get(key) for key in ("done_reason", "prompt_eval_count", "eval_count")})
        message = response["message"]

        content = (message.get("content") or "").strip()
        # A thinking model that runs out of budget mid-thought answers with an
        # empty content field. The command is usually sitting in the reasoning
        # anyway, so read that rather than throw the turn away.
        return content or (message.get("thinking") or "")


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------

class Watcher:
    """What PlayerAI tells whoever drives it, at fixed points of a turn.

    These defaults do nothing; run.py's Runner passes its own
    (PlayerAI.watcher) to show the turn on the page and age the request.
    """

    def turnStarted(self):
        """step() begins."""

    def turnEnded(self):
        """step() is over, also when it raised."""

    def moving(self, verb: str, args: list):
        """_perform is about to play the command."""

    def observing(self):
        """observe() begins, before it reads the inbox."""

    def observed(self, obs):
        """observe() is done; obs is what the report is rendered from."""

    def requestBlock(self, text: str) -> str:
        """The report's block for the operator's request."""
        return "\n".join([
            "SOMETHING JUST CAME IN",
            f'  "{text}"',
            ("  This is more urgent than the objective below - work on it now. "
            "If it isn't possible from where you are, say why with `note` and "
            "go back to the objective.")])



# The game's words in a result: a box up now, or pages a press read. Not battle text: a battle repeats its lines.
_ANSWER = re.compile(f'(?:{re.escape(dialog.SAYS)}|{re.escape(dialog.SAID)})("[^"]*"(?: / "[^"]*")*)')


def sameAnswer(history: list, window: int, repeats: int) -> str:
    """The fact that the game gave the same words repeats times or more in the last window turns, out of battle.

    The other alerts need the same command again, but each can in Vermilion Gym was a different command with the
    same answer, for 228 turns. Fact only, never what to do: fair information."""
    recent = history[-window:]
    said = [(e["action"], m.group(1)) for e in recent
            if not e.get("inBattle") and (m := _ANSWER.search(e.get("result") or ""))]
    if not said:
        return ""
    words, count = max(((w, sum(q == w for _, q in said)) for _, w in said), key=lambda wc: wc[1])
    if count < repeats:
        return ""
    commands = len({a for a, q in said if q == words})
    by = "the same command" if commands == 1 else f"{commands} different commands"
    return f"The game has answered {words} {count} times in your last {len(recent)} turns, to {by}."


# The game's own line at a trainer battle's end (LeafGreen v1.1), kept whole in the result by the battle quote.
_LOST = re.compile(r'"Player lost against ([^"]+?)!"')
_WON = re.compile(r'"Player defeated ([^"]+?)!"')


def recordLosses(losses: dict, result: str, turn: int, party: list) -> None:
    """Count the losses to each trainer until the player beats them, with the party's levels at the last one."""
    for name in _WON.findall(result or ""):
        losses.pop(name, None)
    for name in _LOST.findall(result or ""):
        entry = losses.setdefault(name, {"n": 0})
        entry.update(n=entry["n"] + 1, turn=turn, levels=[p.get("level") or 0 for p in party])


def lossBlock(losses: dict, party: list) -> str:
    """Out of battle, every trainer not yet beaten since a loss, louder with each loss.

    The model healed and walked straight back to Erika at the same levels, and the READINESS line still said READY:
    nothing in the report said it had just lost."""
    if not losses:
        return ""
    now = [p.get("level") or 0 for p in party]
    lines = ["LOST BATTLES"]
    for name, e in losses.items():
        then = e.get("levels") or []
        n = e["n"]
        fact = (f"You lost to {name} on turn {e['turn']}." if n == 1
                else f"You have lost to {name} {n} times, the last on turn {e['turn']}.")
        levels = f"Your party's levels then: {', '.join(map(str, then))}. Now: {', '.join(map(str, now))}."
        if sum(now) <= sum(then):
            levels += " No levels gained since."
        if n == 1:
            push = ("The same party will most likely lose the same way. Train with `train` before you go back. "
                    "A READINESS line is the calculator's guess, and this loss is what happened.")
        elif n == 2:
            push = (f"Do not challenge {name} again yet. Train with `train` until every Pokemon is clearly "
                    f"higher than at the last loss.")
        else:
            push = (f"STOP GOING BACK TO {name}. {n} tries at these levels have all failed. Train with `train` "
                    f"for several levels per Pokemon, or catch something stronger, before you fight {name} again.")
        lines.append(f"  {fact} {levels}\n  {push}")
    return "\n".join(lines)


class PlayerAI:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        print(f"Connecting to mGBA at {cfg.mgbaHost}:{cfg.mgbaPort} ...")
        self.client = MGBAClient(host=cfg.mgbaHost, port=cfg.mgbaPort)
        self.client.ping()

        # One client, shared by everything: the navigator's step verification,
        # the battle snapshot and our own screenshots all talk over the same
        # socket, so nothing can observe a different frame than anything else.
        self.nav = Navigator(client=self.client)
        self.maps = rommaps.need()
        self._lastHideFlag = self.maps.lastFlag
        self.battle = Session(data=GameData.load())
        self.roster = Roster.load()
        self.brain = Brain(cfg)

        self.book = (ObjectiveBook.load(cfg.objectivesPath)
                     if cfg.useObjectives else ObjectiveBook())
        self.memory = Memory.load(cfg.memoriesPath)
        self.actions = Actions(self.nav, cfg, memory=self.memory,
                               roster=self.roster, data=self.battle.data)

        # Turns continue across runs, so "you have been on this objective for
        # 40 turns" survives a restart - which is exactly when it matters.
        self.turn = int(self.memory.data.get("turns_played") or 0)
        # Same reasoning as the turn counter: a hunt is exactly the sort of
        # thing an operator restarts the harness in the middle of, and coming
        # back with no idea why the player is standing in a field of grass is
        # the bug this whole mechanism exists to fix.
        self.pursuit = Pursuit.fromDict(self.memory.data.get("pursuit"))
        self.history = []
        self._readinessCache = {}
        # PP maxima are learned by watching, not read - see PPWatcher. It only
        # ever grows, so folding every turn's party into it is the whole job,
        # and the marks ride in memory so a restart doesn't unlearn them.
        self._pp = PPWatcher.fromDict(self.memory.data.get("pp_seen"))
        self._menuTurns = 0         # observations in a row on a full screen over the map
        # See _stuckOnDialog: RAM position from the previous observation, and
        # how many turns in a row a walking command has failed to move it at
        # all despite trying.
        self._lastRam = None
        self._immobileStreak = 0
        self._stuckOverrideTurns = 0
        self._stuckNote = ""
        self._failNote = ""         # _recordMove: this turn's command has failed here before
        # Set after a `use`, checked on the next observation: the battle cursor
        # trick is the one assumption in here the game could still surprise us
        # on, so it gets verified against the PP that actually moved.
        self._pendingMove = None
        # Same idea for `bag <item>`, checked against the quantity that actually
        # left the bag. The pocket row is blind in the same way the move cursor
        # is, and one honest "that did not happen" beats a model rereading a
        # screenshot for evidence of a ball it never threw.
        self._pendingItem = None
        # And for `forget`, which has no undo at all - see _checkPendingForget.
        self._pendingForget = None
        # The ROM's move table and learnsets, for the level-up prompt. Optional
        # on purpose: it is one `python battle/rom_dump.py` away, and a run that
        # has not done that should still play, just without the advice.
        try:
            self.moveBook = MoveBook.load()
        except (LearnError, OSError, ValueError) as exc:
            self.moveBook = None
            print(f"move-learn advice disabled: {exc}")
        self.actions.moveBook = self.moveBook
        self._loadAddresses()

        # Set by main() when running in `gui` mode: an operator_inbox.OperatorInbox
        # shared with the Tkinter console. None everywhere else, so run()/observe()
        # behave exactly as before when nothing is watching.
        self.inbox = None
        self.watcher = Watcher()
        # The last report rendered in step(), so the feasibility worker can
        # judge a request against real game state without touching the mGBA
        # socket from its own thread (that socket belongs to this one).
        self.lastReport = ""

    def close(self):
        self.nav.close()

    def __enter__(self):
        return self

    def __exit__(self, excType, exc, tb):
        self.close()
        return False

    def _loadAddresses(self):
        """Register gStringVar4/gTasks if discover.py has found them before.

        Optional: without them SCREEN just omits dialog_text, and the box's
        words come only from the page drawn in it (menus.boxText).
        """
        path = HERE / "mGBA" / "addresses.json"
        if not path.exists():
            print("No mGBA/addresses.json - dialog text won't be in the report. "
                  "Run `python mGBA/discover.py` to add it.")
            return
        try:
            self.client.load_addrs(json.loads(path.read_text(encoding="utf-8")))
            print(f"Registered saved addresses from {path.name}")
        except (ValueError, MGBAError, OSError) as exc:
            print(f"Could not register saved addresses: {exc}")

    # ---- observation ------------------------------------------------------

    def observe(self) -> Observation:
        """Screenshot, game state, location, and the battle table if we're in one."""
        self.watcher.observing()
        # once a turn, before places: hide flags change by script (a pickup, an event), not mid-walk
        try:
            client = self.nav.client
            flags = {int(f, 16) for f in client.flags(0, self._lastHideFlag).get("set", [])}
            saveBlock = int.from_bytes(client.peek(offmap.SAVE_BLOCK1_PTR, 4), "little")
            raw = client.peek(saveBlock + rommaps.VARS_AT, 0x200)
            self.maps.show(self.nav.pf, flags, {0x4000 + i: v for i, v in enumerate(struct.unpack("<256H", raw))},
                           tiles.readLive(client, saveBlock, self.maps.rom))
        except (MGBAError, ConnectionError, ValueError, struct.error):
            pass  # unread flags or vars: keep the last view, as the planner did before
        self.client.screenshot(str(self.cfg.screenshotPath))
        state = self.client.game_state()

        screen = {}
        try:
            screen = self.client.screen()
        except MGBAError:
            pass   # SCREEN needs a GBA game loaded; not worth failing a turn over

        inBattle = bool(state.get("in_battle"))
        if inBattle:
            try:
                fieldOrderParty(self.client, state, battleMenu(screen.get("callback2")))
            except (MGBAError, ValueError):
                pass  # unread order: the party as read, as before
        obs = Observation(turn=self.turn, state=state, fix=None, screen=screen,
                          inBattle=inBattle,
                          screenshotPath=self.cfg.screenshotPath)
        try:
            obs.safari = safariCounts(self.client)
            obs.safariBattle = inBattle and safariBattle(self.client)
        except (MGBAError, ValueError, IndexError):
            pass  # unread: an ordinary battle and no Safari, as before
        obs.sendOut = inBattle and sendOutMenu(self.client, battleMenu(screen.get("callback2")))
        # The keyboard screen has its own callback2.
        obs.namingOpen = namingScreenOpen(screen)
        if obs.namingOpen:
            obs.namingSoFar = currentName(self.client) or ""
        obs.menuScreen = self._menuScreen(screen, state, inBattle, obs.namingOpen)
        self._checkDialog(obs, state, screen, inBattle)
        if inBattle:
            obs.changeOffer = changeOffer(self.client, battleMenu(screen.get("callback2")))
            if obs.changeOffer == "question" and not obs.choiceOpen:
                obs.changeOffer = ""  # still printing: no YES/NO to answer yet
            obs.nextFoe = nextFoe(self.client) if obs.changeOffer else ""
        if obs.menuScreen:
            # A full screen's own menus (its YES/NO too) are no text box.
            obs.dialogOpen = obs.choiceOpen = False
            obs.noDialogNotice = ""
        elif not inBattle and not obs.namingOpen and self.nav.controlsLocked():
            # The lock holds the player with no box drawn while a field menu is up (START, the PC's).
            obs.held = not obs.dialogOpen
            obs.dialogOpen = True
            obs.noDialogNotice = ""
            if obs.held:  # gStringVar4 is no box's words here, but a menu's help may be drawn in the box
                obs.dialogText, obs.dialogTextLive = dialog.drawn(self.client), False
        # a box the game drew, before the overrides below guess one: a held menu and a guess are no talk
        boxDrawn = obs.dialogOpen and not obs.held
        if not inBattle and not obs.namingOpen and not obs.menuScreen:
            obs.menu = self.actions._readMenu()
        obs.partyMenu = partySubmenu(self.client, screen.get("callback2"))
        # Counted through the PC's own menu: the box and it hand the player back and forth.
        self._menuTurns = self._menuTurns + 1 if obs.menuScreen or obs.held or obs.menu else 0

        # Overrides whatever the box test and in_battle just decided - see
        # _partyWiped for why the box test cannot see this one.
        if _partyWiped(state):
            obs.dialogOpen = True
            if not obs.dialogText:
                obs.dialogText = ("Your Pokemon have all fainted. The game is "
                                  "ending the battle and carrying you back to "
                                  "a Pokemon Center - nothing else can happen "
                                  "until that finishes.")
                obs.dialogTextLive = True

        # Same kind of override, a safety net for any box or cutscene the box
        # test misses while the game accepts nothing but A (Mom's line after a
        # blackout once hid from the old pixel test). See _stuckOnDialog.
        if obs.dialogOpen:
            # Real detection - either the box test above, or _partyWiped -
            # already has an answer for this turn, so the immobility heuristic
            # stands down and resets rather than adding its own opinion. That
            # reset matters as much as the check itself: this override only
            # earns its keep by disproving itself the moment the player can
            # actually move again, and `move`/`goto` never get offered while
            # it is active, so it can only ever get that proof on a turn where
            # something else - here, the real detector agreeing there is
            # nothing on screen - hands control back long enough to try. Skip
            # the reset and a conversation that legitimately ends leaves the
            # streak sitting non-zero with no way to clear it, and the next
            # `press a` this turn re-triggers Mom's whole line by facing her -
            # forever, since the harness never let the model risk stepping
            # away to find out it could.
            self._standDownStuck(state)
        elif not obs.menuScreen and self._stuckOnDialog(state):
            obs.dialogOpen = True
            obs.dialogText = (
                "Several turns of trying to walk in different directions "
                "have not moved you at all. That is not an ordinary wall - "
                "it almost certainly means a text box or cutscene is on "
                "screen that the harness could not detect.")
            obs.dialogTextLive = True
            # This keeps re-firing every turn the tile stays frozen and
            # nothing else explains why, which is the right call while it is
            # really a box the harness cannot see. But if
            # pressing A for a long time hasn't budged the tile either, this
            # probably isn't a box at all, and a human should know that rather
            # than watch it press A in silence forever. Folded into the note
            # built below, rather than set here, since that assignment
            # overwrites whatever obs.note already holds.
            self._stuckOverrideTurns += 1
            if self._stuckOverrideTurns > self.cfg.dialogTrustTurns:
                self._stuckNote = (
                    f"You have been pressing A at a frozen tile for "
                    f"{self._stuckOverrideTurns} turns with no change at all. "
                    f"This may not be a text box - it could be a genuine stuck "
                    f"state. Keep pressing A a little longer, but if this "
                    f"continues, `note` exactly what is on screen so the "
                    f"operator can look.")
            else:
                self._stuckNote = ""
        else:
            self._stuckOverrideTurns = 0
            self._stuckNote = ""

        if self.inbox is not None:
            request = self.inbox.request
            obs.liveRequest = request.text if request is not None else ""
            obs.requestBlock = self.watcher.requestBlock(obs.liveRequest) if obs.liveRequest else ""

        # Objectives first: the current one decides which destinations are worth
        # showing, so it has to be settled before the survey is filtered.
        passed = self.nav.takeEntered()
        obs.objectiveText = self._objectiveBlock(state, passed)
        if self.memory is not None:  # after the sync, which drops the record on a new save
            self.memory.visit(n for n in passed if mapKey(n) != f"{INTRO_RAM[0]}-{INTRO_RAM[1]}")  # a real map too
            obs.visited = self.memory.visited()
        objective = (self.book.current(self.memory)
                     if self.cfg.useObjectives else None)

        # Before the battle table, because it decides whether there should be
        # one: a level-up prompt runs with in_battle still set, and the table is
        # advice for a fight that is not what the screen is asking about.
        self._checkLearn(obs, state, screen)
        if self.moveBook is not None and not obs.inBattle:
            obs.teachBlock = teaching.block(self.moveBook, state)
        if self.memory is not None:
            obs.lossBlock = lossBlock(self.memory.data.get("losses") or {}, state.get("party") or [])

        if inBattle:
            # RAM keeps the map and tile through a battle, so the log, the page
            # and notes keep the place. nav.observe() stays None in battle for
            # its step and walk callers.
            obs.fix = self.nav.tracker.locateFromState(self.nav._positionState())
            # The battle table is skipped while a learn prompt is up - see
            # render() - but who we are fighting is still worth knowing.
            if obs.learn is None and not obs.safariBattle:
                self._fillBattle(obs, state)
            pages, shown = battlePages(self.client)
            message = pages[shown] if shown is not None else ""
            obs.battleMessage = "" if message.startswith("What will") else message
            enemy = (state.get("battle") or {}).get("enemy_active") or {}
            obs.foeSpecies = str(enemy.get("species") or "")
            obs.foeFainted = bool(enemy) and int(enemy.get("hp") or 0) <= 0
            # Only ever used to *withhold* catching advice, so a one-Pokemon
            # trainer reading as wild is the harmless direction to be wrong in:
            # the ball fails once and the model learns what it is fighting.
            obs.trainerBattle = int(state.get("enemy_party_count") or 0) > 1
            foes = state.get("enemy_party") or []
            obs.foeCount = len(foes)
            obs.foeLeft = sum(1 for pk in foes if int(pk.get("hp") or 0) > 0)
        else:
            # observe() is the navigator's own fix, from RAM alone: None on a
            # map the tracker doesn't know.
            obs.fix, _pos = self.nav.observe()
            obs.lostOnMap = self._lostOnMap(obs.fix)
            if (obs.fix is not None and self.cfg.showDestinations
                    and not obs._screenCovered()):
                found = self.nav.nearby(fix=obs.fix, gameState=state)
                found += self._exits(obs.fix, state, found)
                self._markWayBack(found, obs.fix["mapName"], self.nav.inferCapabilities(state))
                if obs.safari:
                    beyondSafariSteps(found, obs.safari["steps"])
                found.sort(key=lambda e: (not e["found"],
                                          e["steps"] if e["found"] else 0,
                                          e["name"].lower()))
                if objective is not None:
                    kept = [e for e in found
                            if not objective.hides(e["name"], e["category"])]
                    obs.hidden = len(found) - len(kept)
                    found = kept
                obs.destinations = self._keepOwnExits(found, obs.fix["mapName"])
            ram = self.nav._ramPos(state)
            people = npcs.read(self.nav.client, ram)
            met = self.actions.met
            met.check(self.nav.client, self.memory, people, ram, boxDrawn)
            if ram:
                obs.people = npcs.report(people, ram, npcs.names(self.nav, people, ram, obs.fix),
                                         met.ids(self.memory, ram), follow.signs(ram),
                                         self.actions.looked.ids(ram))
                obs.screenMap = tiles.screenMap(ram, {p.tile for p in people})

        if objective is not None:
            obs.hiddenPlaces = objective.hidden
            obs.hiddenReason = objective.hiddenReason

        # Healing advice is about the party, not the screen, so it is computed
        # whatever else is going on - but it is only rendered out of battle,
        # where walking to a nurse is a thing the player can actually do.
        self._pp.observe(state.get("party") or [])
        obs.healReasons = healReasons(state.get("party") or [], self._pp)

        # The hunt ends when the party says it ended, the same way objectives do
        # - the model is never asked whether it caught the thing.
        self._retirePursuit(state)
        obs.pursuit = self.pursuit
        ram = _ramTuple(state)
        if self.pursuit is not None and ram is not None and self.memory is not None:
            obs.pursuitFailed = self.memory.failedMove(f"{ram[0]}-{ram[1]}", _moveKey(
                self.pursuit.verb, self.pursuit.target), self.turn)
        obs.balls = _ballCount(state)

        obs.note = " ".join(n for n in (self._checkPendingMove(state, inBattle),
                                        self._checkPendingItem(state, inBattle),
                                        self._checkPendingForget(state),
                                        self._repeatAlert(),
                                        self._stuckNote,
                                        self._failNote) if n)
        _boxToNote(obs)
        offmap.markOffMap(obs, state)  # title and intro are not the map
        self.actions.boxes.update(obs)  # after markOffMap, which can open a box
        if self.memory is not None:  # after the objective block has advanced the walkthrough
            mapName = friendlyMapName(obs.fix["mapName"]) if obs.fix else ""
            self.memory.place = notes.where(mapName, self.book.current(self.memory))
        self.watcher.observed(obs)
        return obs

    # ---- what is on screen ------------------------------------------------

    def _menuScreen(self, screen: dict, state: dict, inBattle: bool, naming: bool) -> str:
        """callback2 of a full screen over the map, "" on the map, in a battle or before the map.
        An id FIELD_MENUS does not name counts only if it holds through a fade."""
        cb = screen.get("callback2") or ""
        if not cb or cb in FIELD_SCREENS or inBattle or naming or ramOf(state) == INTRO_RAM:
            return ""
        if cb in FIELD_MENUS:
            return cb
        self.actions._gameSleep(BAG_FADE)
        try:
            return cb if self.client.screen().get("callback2") == cb else ""
        except MGBAError:
            return ""

    def _resetImmobile(self):
        """No walk has gone nowhere any more: the count and the ways tried start over together."""
        self._immobileStreak = 0
        vars(self).setdefault("_frozenTried", set()).clear()

    def _standDownStuck(self, state: dict):
        """A box is known to be up (not guessed), so the frozen-tile check starts over and drops its note."""
        self._resetImmobile()
        self._stuckOverrideTurns = 0
        self._stuckNote = ""
        self._lastRam = _ramTuple(state)

    def _stuckOnDialog(self, state: dict) -> bool:
        """True once walking commands have moved the player exactly nowhere
        for STUCK_ALERT_TURNS turns in a row, in two different directions.

        A real wall or a mismapped connection tile blocks one direction; it
        does not block every direction a `goto` plans through, turn after
        turn, while the RAM tile never once changes. That pattern is what an
        unskippable dialog looks like from here: the harness keeps tapping,
        the game keeps ignoring everything but A, and every attempt reads
        back as "blocked" because nothing moved - not because a wall was
        found. Refusals that never reached the navigator (wrong context, a
        dialog already known to be open) do not count; those already got the
        right answer.
        """
        ram = _ramTuple(state)
        lastEntry = self.history[-1] if self.history else None
        last = lastEntry or {}
        lastResult = str(last.get("result", ""))
        # An A that found nothing, a turn in place, a battle (the game answering, not a box the
        # picture missed) or a run that walked steps (train ending where it
        # began) clears the streak. A stuck run counts its bumps as steps, so
        # it does not.
        moved = (re.search(r"after [1-9]\d* step|walked [1-9]", lastResult)
                 and not re.search(r": stuck after", lastResult))
        if "nothing responded" in lastResult or TURNED in lastResult or moved or state.get("in_battle"):
            self._resetImmobile()
        before = self._immobileStreak
        fired = self._frozenStreak(ram, lastEntry)
        # One wall bumped again is not a hidden box: it fires only once walks
        # went nowhere in two different directions.
        tried = vars(self).setdefault("_frozenTried", set())
        if self._immobileStreak > before:  # only a walk that went nowhere names a way tried
            tried.add(_frozenWay(last))
        return fired and len(tried) > 1

    def _frozenStreak(self, ram, lastEntry) -> bool:
        """Count the turns in a row a walking command left the RAM tile as it was."""
        walked = False
        if lastEntry is not None:
            verb = str(lastEntry.get("action", "")).split()[:1]
            result = str(lastEntry.get("result", ""))
            walked = (bool(verb) and verb[0].lower() in WALK_VERBS
                     and not result.startswith("that didn't work")
                     and not result.startswith("the emulator refused that")
                     and not ARRIVED_IN_PLACE.search(result))

        if ram is None:
            # No position feed to compare with; leave the streak as it was
            # rather than guess.
            return self._immobileStreak >= STUCK_ALERT_TURNS

        if ram == self._lastRam and walked:
            self._immobileStreak += 1
        elif ram != self._lastRam:
            self._resetImmobile()
        # else: unchanged position but nothing tried to walk (`note`, `check`,
        # `wait`) - leaves the streak exactly where it was, neither growing
        # nor being cleared by a turn that was never going to move anyone.
        self._lastRam = ram
        return self._immobileStreak >= STUCK_ALERT_TURNS

    def _checkDialog(self, obs: Observation, state: dict, screen: dict,
                     inBattle: bool):
        """Decide from RAM (ramBox) whether a message box is up, and whether a YES/NO waits on it.

        gStringVar4 says what the last message *was*, and keeps saying it long
        after the box has closed - so the text is only reported while RAM says
        a box is drawn. A battle's box is skipped: its own report describes the screen.
        Its YES/NO still counts, so the model gets `yes` and `no` there too.
        """
        if obs.namingOpen or not self.cfg.detectDialog:
            return
        choice = self.actions._readChoice()
        if inBattle:
            obs.choiceOpen, obs.choiceCursor = choice["open"], choice["choice"] or ""
            return
        obs.dialogOpen = bool(ramBox(self.client, (screen or {}).get("callback2"), inBattle)) or choice["open"]
        obs.choiceOpen, obs.choiceCursor = choice["open"], choice["choice"] or ""
        if not obs.dialogOpen:
            # No box, and the last thing we did was press A at one anyway. The
            # model is arguing with the screenshot, so answer it directly.
            obs.noDialogNotice = self._lastActionWasAdvance()
            return
        obs.dialogText = dialog.words(self.client, (screen or {}).get("dialog_text", "") or "")

    def _lastActionWasAdvance(self) -> str:
        """Which of the two buttons a text box listens to last turn pressed, or ""."""
        if not self.history:
            return ""
        parts = str(self.history[-1].get("action", "")).lower().split()
        return parts[1].upper() if len(parts) >= 2 and parts[0] == "press" and parts[1] in ("a", "b") else ""

    def _lostOnMap(self, fix) -> bool:
        """Is the tile we think we're on one the player could not be standing on?

        Off the edge of the map rip, or inside a wall. Both mean the same thing:
        the RAM->image offset for this map is wrong, so every tile the planner
        reasons about is displaced. Routing quietly stops working - `nearby`
        finds nothing walkable, `goto` has nowhere to start - and from the
        outside that is indistinguishable from standing in a dead end, which is
        a thing a model will happily accept and keep pressing buttons about.
        """
        if fix is None:
            return False
        info = self.nav.pf.tileData.get(fix["mapName"])
        if not info:
            return False
        col, row = fix["tile"]
        if not (0 <= row < info["heightTiles"] and 0 <= col < info["widthTiles"]):
            return True
        # a ladder or warp pad is painted as wall so routes never cross it, yet arriving leaves you on it
        return info["tiles"][row][col] == BLOCKED and (fix["mapName"], col, row) not in self.maps.landings

    # ---- destinations -----------------------------------------------------

    def _exits(self, fix: dict, state: dict, existing: list) -> list:
        """The ways out of here, named after where they lead.

        nearby() ranks things that live *on* a map - people, items, doors worth
        interacting with. What it cannot offer is "leave", because the edge of
        Pallet Town is not an object. That gap is why a player told to go north
        to Route 1 walks to Professor Oak's lab instead: the lab was the only
        thing on the menu with a familiar name. Reading the exits out of the
        connection graph puts "Route 1" on the menu, one hop at a time.
        """
        pf = self.nav.pf
        curMap, curTile = fix["mapName"], tuple(fix["tile"])
        caps = self.nav.inferCapabilities(state)

        # Owner map -> the exits it owns. The current map first, then the maps
        # it opens onto, so a bedroom can still offer the town outside.
        owners, frontier = [curMap], [curMap]
        for _hop in range(EXIT_HOPS):
            nextHop = []
            for mapName in frontier:
                for conn in pf.connections.get(mapName, []):
                    target = conn.get("toMap")
                    if target and target != RETURN_TARGET and target not in owners:
                        owners.append(target)
                        nextHop.append(target)
            frontier = nextHop

        taken = {_norm(e["name"]) for e in existing}
        candidates = {}
        for owner in owners:
            for conn in pf.connections.get(owner, []):
                toMap = conn.get("toMap")
                landing = conn.get("toTile")
                if not toMap or not landing or toMap in (RETURN_TARGET, curMap):
                    continue
                if _norm(friendlyMapName(toMap)) in taken:
                    continue
                # Aim at where the door comes *out*, not at the door itself.
                # A goal on this side of a threshold is reached by standing on
                # the mat, which is not what "go to Pallet Town" means and
                # leaves the walk loop with nothing left to do; a goal on the
                # far side makes the crossing part of the route.
                # Every landing counts: a long edge lands on many tiles, and
                # when the first had no route Cerulean never offered Route 24.
                candidates.setdefault(toMap, []).append(tuple(landing))

        results = []
        sink = io.StringIO()
        for target, landings in candidates.items():
            # One entry per part of the target a walk can't cross: with one entry, aimed at the nearest
            # landing, Rock Tunnel B1F offered only the ladder back and the Route 10 the model came in by.
            entries = []
            for part in _parts(pf, target, landings, caps):
                with contextlib.redirect_stdout(sink):
                    plan = pf.planToTiles(curMap, curTile, target, part,
                                          capabilities=caps,
                                          warpStack=self.nav.warpStack)
                path = plan.get("path") or []
                cross = next((i for i, step in enumerate(path) if step[0] != curMap), None)
                entries.append({
                    "kind": "exit", "category": EXIT_CATEGORY, "name": friendlyMapName(target),
                    "map": target, "tile": tuple(plan["target"]["tile"]), "interact": False,
                    "found": plan["found"],
                    "steps": pf.surveySteps(plan) if plan["found"] else None,
                    "reason": plan["reason"],
                    # the last tile here and the map the walk first steps onto, for _markWayBack
                    "via": (tuple(path[cross - 1][1:]), path[cross][0]) if cross else None,
                })
            found = [e for e in entries if e["found"]]
            if len(found) > 1:
                _nameParts(pf, found)
            results += found or entries[:1]
        return results

    def _markWayBack(self, found: list, curMap: str, caps) -> None:
        """Mark the exits that lead back: their walk leaves by the warp the player came in by, or they land in the
        part of the last map the player left. Down a Rock Tunnel ladder, the ladder back up was the nearest exit,
        and the model took it as the way on (run turn 11821). The part covers a room's second door."""
        came = self.nav.cameIn
        if not came or came["map"] != curMap:
            return
        tile, left = came["tile"], came.get("left")
        for e in found:
            via = e.get("via")
            leaves = bool(via) and via[1] == came["from"] and abs(via[0][0] - tile[0]) + abs(via[0][1] - tile[1]) <= 1
            lands = (left is not None and e.get("category") == EXIT_CATEGORY and e["map"] == came["from"]
                     and len(_parts(self.nav.pf, e["map"], [tuple(left), tuple(e["tile"])], caps)) == 1)
            if leaves or lands:
                e["back"] = True

    def _keepOwnExits(self, found: list, curMap: str) -> list:
        """Put this map's own exits first and mark them "own", which _places lists past destinationLimit: nearer
        houses pushed Route 4 off Route 3's list and the S.S. Anne off Vermilion's. Every door counts, dead ends
        too: keeping only the doors that lead on dropped the S.S. Anne captain's office. Nothing is dropped.
        Every part of a split exit is kept too: Rock Tunnel B1F listed Route 10's north part and cut its south part."""
        conns = [c for c in self.nav.pf.connections.get(curMap, [])
                 if c.get("toTile") and c.get("toMap") not in (None, curMap, RETURN_TARGET)]
        own = {c["toMap"] for c in conns}
        reach = [e for e in found if e["found"]]
        keep = [e for e in reach if e["category"] == EXIT_CATEGORY and (e["map"] in own or e.get("part"))]
        for e in keep:
            e["own"] = True
        rest = [e for e in reach if not any(e is k for k in keep)]
        room = max(self.cfg.destinationLimit - len(keep), 0)
        head = sorted(keep + rest[:room], key=lambda e: (e["steps"], e["name"].lower()))
        return head + rest[room:] + [e for e in found if not e["found"]]

    # ---- objectives -------------------------------------------------------

    def _objectiveBlock(self, state: dict, passed=()) -> str:
        """Advance the walkthrough if it's earned, then render where we are. passed: Navigator.takeEntered."""
        if not self.cfg.useObjectives or not len(self.book):
            return ""
        self.book.sync(state, self.memory, turn=self.turn,
                       trainerReady=lambda tid: self._ready(state, tid),
                       setFlags=lambda: readSetFlags(self.client), passed=passed)
        objective = self.book.current(self.memory)

        readiness = ""
        if objective is not None and objective.trainer:
            readiness = self._readinessLine(state, objective.trainer)
        return renderObjective(self.book, self.memory, self.turn,
                               readiness=readiness,
                               noteLimit=self.cfg.noteLimit)

    def _readiness(self, state: dict, trainerId: str):
        """assess() for a trainer, cached until the party actually changes.

        Cheap enough to run every turn, but it is a few hundred damage rolls
        and the answer cannot change while you stand still.
        """
        starter = self.memory.starter
        team = self.roster.team(trainerId, variant=starter)
        if not team:
            return None
        party = state.get("party") or []
        # The starter is in the key even though it cannot change within a run:
        # it can go from unknown to known on the turn you pick one, and that
        # swaps the rival's whole team under an otherwise identical signature.
        signature = (trainerId, starter, tuple(
            (p.get("species"), p.get("level"), p.get("max_hp"),
             tuple(m.get("name") for m in p.get("moves", [])))
            for p in party))
        if signature not in self._readinessCache:
            report = assess(self.battle.data, party, team)
            levels = (levelsNeeded(self.battle.data, party, team)
                      if report["verdict"] != "ready" else None)
            self._readinessCache = {signature: (report, levels)}   # one entry
        return self._readinessCache[signature]

    def _readinessLine(self, state: dict, trainerId: str) -> str:
        cached = self._readiness(state, trainerId)
        if cached is None:
            starter = self.memory.starter
            extra = (f" --starter {starter}"
                     if starter and self.roster.varies(trainerId) else "")
            return (f"(no team recorded for {trainerId} yet - fight them once, "
                    f"then run `python battle/matchup.py capture {trainerId}"
                    f"{extra}`)")
        report, levels = cached
        entry = self.roster.get(trainerId) or {}
        return summarizeReadiness(report, entry.get("name") or trainerId, levels)

    def _ready(self, state: dict, trainerId: str) -> bool:
        cached = self._readiness(state, trainerId)
        return bool(cached and cached[0]["verdict"] == "ready")

    def _repeatAlert(self) -> str:
        """Call out a loop, since the model can't feel itself repeating."""
        recent = self.history[-self.cfg.repeatAlert:]
        if len(recent) < self.cfg.repeatAlert:
            return ""
        first = recent[0]
        if all(e["action"] == first["action"] and e["result"] == first["result"]
               for e in recent):
            return (f"you have done `{first['action']}` {len(recent)} times in a "
                    f"row and nothing changed. Do something different - a "
                    f"different direction, a different command, or `note` what "
                    f"is blocking you.")
        return self._oscillationAlert() or sameAnswer(self.history, self.cfg.answerWindow, self.cfg.answerRepeats)

    def _oscillationAlert(self) -> str:
        """Call out two commands undoing each other, turn after turn.

        The plain repeat check cannot see this: every turn has a different
        action from the one before it, and every turn *succeeds*. A model
        walking to Route 22 and then walking back to Route 2 is told "arrived"
        both times, and nothing in the report contradicts it - so it can spend
        a hundred turns crossing the same town, which is exactly what it did.

        Two distinct actions alternating is the whole signal. It does not say
        which one is wrong, because the harness does not know - only that the
        pair is going nowhere and the model should break the tie itself.
        """
        recent = self.history[-(2 * self.cfg.repeatAlert):]
        if len(recent) < 4:
            return ""
        steps = [(e["action"], e["result"]) for e in recent]
        distinct = {a for a, _r in steps}
        if len(distinct) != 2:
            return ""
        # Strictly alternating: every step differs from the one before it, and
        # matches the one before that.
        if any(steps[i][0] == steps[i - 1][0] for i in range(1, len(steps))):
            return ""
        one, two = steps[-2][0], steps[-1][0]
        return (f"you have been alternating between `{one}` and `{two}` for "
                f"{len(steps)} turns, and you are back where you started each "
                f"time - they are undoing each other. Whatever you are trying "
                f"to reach, these two commands are not getting you there: pick "
                f"a different one, `move` the last stretch yourself, or `note` "
                f"what is going wrong.")

    # ---- the goal you walked here for -------------------------------------

    def _setPursuit(self, verb: str, args: list, result: str, state: dict):
        """Remember a walking goal, unless the command already finished it.

        Called after the command ran, so the navigator's own verdict is
        available: a `goto` that arrived is nothing to remember, and a `catch`
        that ended in a battle is everything to remember.
        """
        if verb not in INTENT_VERBS:
            return
        if result.startswith(("that didn't work", "the emulator refused")):
            return          # refused before it walked a step; nothing was set
        target = self.actions.lastTarget or " ".join(args)
        status = self.actions.lastStatus

        # Healing is a detour, not a change of mind - and it is something a hunt
        # makes *more* likely, so letting it overwrite one would lose the goal
        # exactly when the model was pursuing it properly. Everything else names
        # a destination out loud, and that is a decision: it replaces whatever
        # was standing, which is also the only way for the model to put a hunt
        # down without waiting out the timeout.
        if verb == "heal" and self.pursuit is not None:
            return

        # The map could not route there at all, or the walk ran into something
        # it could not pass, so there is nothing to come back to. Nagging the
        # model to retry a walk that has already failed is how a reminder
        # becomes a loop. A gave_up only ran out of steps: it stays (_pursuitBlock).
        if status in ("no_route", "stuck"):
            self._clearPursuit()
            return

        # A hunt is for a Pokemon you do not have. Asking to catch one already
        # in the party is not a second hunt - it is the objective's own advice
        # being followed ("`catch <species>` walks to grass holding that species
        # and paces until something appears" is how the training objectives tell
        # the model to go find a wild battle). Reading that as a commitment is
        # what left a caught Caterpie being hunted for another two hundred
        # turns, with every unrelated wild battle interrupted to say so. The
        # walk still happens - it is a good way to find a fight - but nothing is
        # remembered, so nothing nags.
        if verb == "catch" and self._countInParty(state, target):
            self._clearPursuit()
            return

        # The pacing verbs are the exception to "done means done": their success
        # condition is a battle, not an arrival, so reaching the grass is the
        # start of the job rather than the end of it (see _retirePursuit).
        if verb not in PACING_VERBS and status in DONE_STATUSES:
            self._clearPursuit()
            return
        self.pursuit = Pursuit(verb=verb, target=target, turn=self.turn)
        self._savePursuit()

    def _recordMove(self, verb: str, args: list, result: str, state: dict):
        """Keep a walk command that failed from this map, and say so once it has failed here before.

        The model retried one failing walk hundreds of times, spread over so many
        turns that neither the history nor _repeatAlert could see it. The note
        states the count. Whether to try again is the model's call.
        state: from before the command, so the map is the one it started on.
        """
        self._failNote = ""
        ram = _ramTuple(state)
        if verb not in WALK_VERBS or verb == "move" or ram is None or self.memory is None:
            return
        where, target = f"{ram[0]}-{ram[1]}", self.actions.lastTarget or " ".join(args)
        status = self.actions.lastStatus
        if status in DONE_STATUSES:
            self.memory.clearFail(where, _moveKey(verb, target))
        elif status in FAILED_STATUSES:
            entry = self.memory.recordFail(where, _moveKey(verb, target), self.turn, result)
            if entry["n"] >= 2:
                self._failNote = f"`{verb} {target}` has now failed {entry['n']} times from this map."

    def _clearPursuit(self):
        self.pursuit = None
        self._savePursuit()

    def _savePursuit(self):
        # Written through immediately rather than left for step()'s save, so a
        # hunt started from the manual console survives a Ctrl-C too.
        self.memory.data["pursuit"] = (self.pursuit.asDict()
                                       if self.pursuit is not None else None)
        self.memory.save()

    def _retirePursuit(self, state: dict):
        """Drop a pursuit that has been achieved, or that nobody is pursuing.

        The timeout is the important half. A reminder that cannot expire stops
        being a reminder and becomes furniture - the model reads past it, and
        worse, an operator request that moved the player somewhere else entirely
        would be argued with by a block still insisting on a hunt from an hour
        ago.
        """
        if self.pursuit is None:
            return
        # One is enough. A hunt cannot be for a second copy of something,
        # because nothing tells a second copy apart from a training run through
        # the same grass - and if the model really does want another, `bag poke
        # ball` is right there in the battle it is already standing in.
        #
        # Only the party is checked, because only the party is in GAME_STATE. A
        # Pokemon caught with six already in the party goes to the PC and never
        # shows up here, which leaves the hunt running until it times out.
        if (self.pursuit.verb == "catch"
                and self._countInParty(state, self.pursuit.target)):
            print(f"pursuit: a {self.pursuit.target} is in the party - "
                  f"hunt complete.")
            self.memory.note(f"caught a {self.pursuit.target}", self.turn)
            self._clearPursuit()
            return
        if self.turn - self.pursuit.turn > self.cfg.pursuitTimeout:
            print(f"pursuit: giving up on `{self.pursuit.command}` after "
                  f"{self.cfg.pursuitTimeout} turns.")
            self._clearPursuit()

    @staticmethod
    def _countInParty(state: dict, species: str) -> int:
        if not species:
            return 0
        want = _norm(species)
        return sum(1 for mon in (state.get("party") or [])
                   if _norm(mon.get("species", "")) == want)

    def _fillBattle(self, obs: Observation, state: dict):
        snap = Snapshot.capture(_CachedState(state))
        obs.battleReport = _captureText(print_matchup, self.battle, snap)
        if not snap.ready:
            return

        names = move_names(snap.you_raw)
        obs.moveSlots = [(name, i) for i, name in enumerate(names)]

        rows = build_rows(self.battle, snap.you, snap.foe, names, snap.you_raw)
        # PP is a precondition, not a tiebreak. The rows are sorted by expected
        # damage alone, so the old pick would name a move at zero PP whenever it
        # was the strongest one - and this block is the most prescriptive line
        # in the whole report ("you need a reason not to"), so the model took
        # the advice, the game refused the move, and the turn was spent finding
        # that out. A move that cannot be picked is not the best move.
        best = next((r for r in rows if r.is_damaging and r.is_usable), None)
        spent = next((r for r in rows if r.is_damaging and not r.is_usable), None)
        if best is not None:
            obs.recommendation = (
                f"CALCULATOR'S PICK: {best.move.name} - highest expected damage "
                f"of the moves you can still use ({best.expected:.0f} per turn, "
                f"{ko_text(best, snap.foe)}, {best.accuracy:.0%} accurate). You "
                f"do not have to take this advice, but you need a reason not to.")
            # Named rather than silently skipped: a model that can see the
            # stronger move in the table and no mention of it in the pick reads
            # the pick as broken and argues with it.
            if spent is not None and spent.expected > best.expected:
                obs.recommendation += (
                    f" {spent.move.name} would hit harder but is out of PP - a "
                    f"Pokemon Center refills it.")
        elif rows and not any(r.is_usable for r in rows):
            obs.recommendation = (
                "CALCULATOR'S PICK: Struggle - every move is out of PP. `use` "
                "with any move name picks FIGHT and the game struggles; it "
                "hurts you by a quarter of the damage it does. Switch first "
                "if another Pokemon still has PP.")
        elif spent is not None:
            obs.recommendation = (
                f"CALCULATOR'S PICK: none - the only moves that damage this foe "
                f"are out of PP ({spent.move.name}). Switch, use an item, or run; "
                f"attacking now means Struggle, which hurts you too.")
        elif rows:
            obs.recommendation = ("CALCULATOR'S PICK: none of your moves damage "
                                  "this foe. Consider switching or running.")

    def _checkLearn(self, obs: Observation, state: dict, screen: dict):
        """Is the game asking which move to delete, and what should it be?

        Failing quietly is the right failure here. If the move book was never
        dumped, or the emulator refuses a read, the worst outcome is the report
        the harness produced before any of this existed - which is bad, but it
        is bad in the way it already was, and a turn that raises instead takes
        the whole run down over a prompt that appears twice an hour.
        """
        if self.moveBook is None:
            return
        try:
            pending = pendingLearn(self.moveBook, self.client, screen, state)
        except (MGBAError, ValueError, LearnError, KeyError):
            return
        if pending is None:
            return

        obs.learn = pending
        try:
            obs.learnBlock = learnReport(self.moveBook, pending,
                                         rankLearn(self.moveBook, pending))
        except (LearnError, KeyError, ValueError):
            obs.learn = None
            return

        # The two message stages really are yes/no questions, so they borrow the
        # machinery that answers those rather than growing a second pair of
        # verbs that mean the same thing.
        if pending.stage in ("question", "giveup"):
            menu = self.actions._readChoice()
            obs.choiceOpen = True
            obs.choiceCursor = menu.get("choice") or ""
        elif pending.stage == "intro":
            # The messages before the question are an ordinary text box, and A
            # is the only thing that moves them along - so they get the dialog
            # context, which takes the battle commands off the menu. Saying
            # nothing here would leave the model with `use` and `switch` during
            # the two turns that lead into the decision.
            obs.dialogOpen = True
            # And it gets the real text, which gStringVar4 does not have: in a
            # battle that buffer is still showing the last thing an NPC said.
            obs.dialogText = pending.text
            obs.dialogTextLive = True

    def _checkPendingForget(self, state: dict) -> str:
        """Did the move we deleted actually go, and did the new one arrive?

        The one action with no undo gets the most direct check in the harness:
        not PP, not a quantity, but the move list itself. A cursor that landed
        one row off deletes the wrong move and looks exactly like success from
        the outside, and this is the turn to say so - while the model still has
        the context to understand what happened.
        """
        pending, self._pendingForget = self._pendingForget, None
        if not pending:
            return ""

        mon = next((m for m in (state.get("party") or [])
                    if m.get("species") == pending["species"]), None)
        if mon is None:
            return ""
        names = {_norm(m.get("name", "")) for m in (mon.get("moves") or [])}
        if not names:
            return ""
        gone = _norm(pending["forgot"]) not in names
        arrived = _norm(pending["learned"]) in names
        if gone and arrived:
            return ""       # exactly what was asked for
        if not arrived and not gone:
            return (f"{pending['species']} still knows {pending['forgot']} and "
                    f"did not learn {pending['learned']} - nothing was deleted, "
                    f"so the prompt was probably answered some other way. Check "
                    f"the screen before trying again.")
        if arrived and not gone:
            return (f"{pending['species']} learned {pending['learned']}, but "
                    f"{pending['forgot']} is still there - a different move was "
                    f"deleted instead. Its moves are now "
                    f"{', '.join(m['name'] for m in mon.get('moves') or [])}.")
        return (f"{pending['forgot']} is gone but {pending['learned']} was not "
                f"learned. Its moves are now "
                f"{', '.join(m['name'] for m in mon.get('moves') or [])}.")

    def _checkPendingMove(self, state: dict, inBattle: bool) -> str:
        """Confirm the move we selected is the move whose PP went down.

        Selecting a move means navigating a cursor we can't read, so this is the
        cheapest honest check available: if a different move's PP dropped, the
        cursor was somewhere we didn't expect and the model deserves to be told
        rather than left wondering why it never used Ember.
        """
        pending, self._pendingMove = self._pendingMove, None
        if not pending or not inBattle:
            return ""

        battle = state.get("battle") or {}
        active = battle.get("player_active") or {}
        if active.get("species") != pending["species"]:
            return ""
        current = {m["name"]: m["pp"] for m in active.get("moves", [])}
        if pending["name"] not in current:
            return ""

        spent = [name for name, pp in current.items()
                 if pp < pending["pp"].get(name, pp)]
        if not spent:
            return ""     # the turn hasn't resolved yet; nothing to judge
        if pending["name"] in spent:
            return ""
        return (f"the game used {spent[0]}, not {pending['name']} - the battle "
                f"menu cursor was not where the harness expected. Re-check the "
                f"move list before attacking again.")

    def _checkPendingItem(self, state: dict, inBattle: bool) -> str:
        """Confirm an item we picked out of the bag actually left the bag.

        Every item worth using in a battle is spent by using it - a thrown ball
        is gone whether or not it caught anything, a drunk Potion is gone - so
        the quantity is the one witness to whether those taps did what they
        looked like they did. Only checked while the battle is still running:
        if it ended, something obviously happened, and the likeliest something
        is that the ball worked.
        """
        pending, self._pendingItem = self._pendingItem, None
        if not pending or not inBattle:
            return ""
        pocket = ((state.get("bag") or {}).get(pending["pocket"])) or []
        now = next((int(e.get("quantity") or 0) for e in pocket
                    if e.get("name") == pending["name"]), 0)
        if now < pending["quantity"]:
            return ""      # one of them is gone: it was used
        return (f"you still have {now} {pending['name']} - none was used, so "
                f"those taps did not land where the harness expected and the "
                f"bag may still be open on screen. `press b` to close it, then "
                f"try again.")

    # ---- one turn ---------------------------------------------------------

    def step(self) -> dict:
        self.watcher.turnStarted()
        try:
            return self._turn()
        finally:
            self.watcher.turnEnded()

    def _turn(self) -> dict:
        self.turn += 1
        self.actions.turn = self.turn
        obs = self.observe()
        self.actions.observation = obs

        report = obs.render(self.cfg, self.history)
        self.lastReport = report
        print(f"\n{'=' * 72}")
        print(report)
        print("-" * 72)

        if obs.menuScreen in FIELD_MENUS and self._menuTurns > MENU_ESCAPE_TURNS:
            # A safety net, not the model's turn: it saw the menu block for MENU_ESCAPE_TURNS turns.
            command, reply, think = "(harness) press b", "", ""
            result = self.actions.leaveMenu(obs.menuScreen, self._menuTurns - 1)
            self._menuTurns = 0  # a menu B could not close gets the model's turns again first
            print(f"ACTION: {command}\nRESULT: {result}")
            entry = {"turn": self.turn, "action": command, "result": result,
                     "think": think, "inBattle": False}
            self.history.append(entry)
            self.memory.data["turns_played"] = self.turn
            self.memory.save()
            self._log(obs, report, reply, entry)
            return entry

        verb, args, reply = self.brain.decide(report, obs.screenshotPath,
                                              obs.legalVerbs())
        think = self._extractThought(reply)
        if think:
            print(f"MODEL: {think}")

        if verb is None:
            verb, args = self._fallback(obs)
            print(f"MODEL gave no usable command; falling back to `{verb}"
                  f"{' ' + ' '.join(args) if args else ''}`")
            print(f"  raw reply: {reply.strip()[:200]}")

        command = f"{verb} {' '.join(args)}".strip()
        print(f"ACTION: {command}")

        result = self._perform(verb, args, obs)
        print(f"RESULT: {result}")

        self._setPursuit(verb, args, result, obs.state)
        self._recordMove(verb, args, result, obs.state)
        if self.memory is not None:  # outside Memory.DEFAULTS: kept across a restart, dropped with a new save
            recordLosses(self.memory.data.setdefault("losses", {}), result, self.turn, obs.state.get("party") or [])

        # Tagged with the context it was chosen in, not the one it produced: a
        # `catch` that ends in a battle is still a thing you did on the map, and
        # filing it under the battle is how it disappears from the overworld
        # story it belongs to.
        entry = {"turn": self.turn, "action": command, "result": result,
                 "think": think, "inBattle": obs.inBattle}
        self.history.append(entry)
        self.memory.data["turns_played"] = self.turn
        self.memory.data["last_action"] = command
        self.memory.data["pp_seen"] = self._pp.asDict()
        self.memory.save()
        self._log(obs, report, reply, entry)
        return entry

    def _perform(self, verb: str, args: list, obs: Observation) -> str:
        self.watcher.moving(verb, args)
        try:
            if verb == "use" and obs.inBattle:
                # Snapshot the PP before the taps so _checkPendingMove has a
                # baseline to compare against next turn.
                active = (obs.state.get("battle") or {}).get("player_active") or {}
                hit = _bestMatch(" ".join(args), obs.moveSlots) if args else None
                if hit is not None:
                    self._pendingMove = {
                        "name": hit[0],
                        "species": active.get("species"),
                        "pp": {m["name"]: m["pp"] for m in active.get("moves", [])},
                    }
            outcome = self.actions.execute(verb, args)
            # `bag` works out the item and its quantity itself while matching
            # the name, so it hands the baseline back rather than being asked
            # to compute it twice.
            self._pendingItem = self.actions.lastItem
            # Same arrangement for `forget`: the action knows which move it
            # aimed at, and next turn checks the party rather than trusting it.
            self._pendingForget = self.actions.lastForget
            return outcome
        except ActionError as exc:
            self._pendingMove = None
            return f"that didn't work: {exc}"
        except (MGBAError, ValueError) as exc:
            self._pendingMove = None
            return f"the emulator refused that: {exc}"

    def _fallback(self, obs: Observation):
        """What to do when the model produced nothing we could parse.

        With the map covered (dialog, cutscene) the only useful move is to
        advance the text; anywhere else, do nothing rather than press a button
        we didn't choose.
        """
        if obs.namingOpen:
            # Never a blind A here: on the keyboard screen the cursor may be
            # sitting on OK, and pressing it accepts whatever is typed.
            return "wait", ["1"]
        if not obs.inBattle and obs.fix is None:
            return "press", ["a"]
        return "wait", ["1"]

    @staticmethod
    def _extractThought(reply: str) -> str:
        match = re.search(r"^[\s>*\-]*think\s*[:\-]\s*(.+)$", reply or "",
                          re.IGNORECASE | re.MULTILINE)
        return match.group(1).strip().strip("*") if match else ""

    def _log(self, obs, report, reply, entry):
        if not self.cfg.logPath:
            return
        record = self._record(obs, report, reply, entry)
        with self.cfg.logPath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    def _record(self, obs, report, reply, entry) -> dict:
        asks = [] if entry["action"].startswith("(harness)") else list(self.brain.asks)  # the safety net asks nothing
        return {
            "time": datetime.now().isoformat(timespec="seconds"),
            "turn": entry["turn"], "in_battle": obs.inBattle,
            "map": obs.fix["mapName"] if obs.fix else None,
            "tile": list(obs.fix["tile"]) if obs.fix else None,
            "report": report, "reply": reply,
            "action": entry["action"], "result": entry["result"],
            "asks": asks, "reasks": max(len(asks) - 1, 0),
        }

    # ---- run modes --------------------------------------------------------

    def run(self, maxTurns: int | None = None):
        print("\nPlaying. Ctrl-C to stop.")
        # Counted for this run, not since the save began: self.turn continues
        # across restarts so the objective clock survives them, which would
        # make `--turns 3` mean "stop at turn 3, i.e. immediately".
        taken = 0
        wasPaused = False
        try:
            while maxTurns is None or taken < maxTurns:
                if self.inbox is not None and self.inbox.stopped:
                    break
                if self.inbox is not None and self.inbox.paused:
                    if not wasPaused:
                        print("\n-- paused by operator --")
                        wasPaused = True
                    time.sleep(0.2)
                    continue
                if wasPaused:
                    print("-- resumed --")
                    wasPaused = False
                try:
                    self.step()
                    taken += 1
                except (MGBAError, ValueError) as exc:
                    print(f"Turn failed: {exc}")
                except ConnectionError as exc:
                    print(f"Lost the emulator: {exc}")
                    break
                except ollama.ResponseError as exc:
                    print(f"Ollama refused the request: {exc}")
                    break
                time.sleep(self.cfg.turnDelay)
        except KeyboardInterrupt:
            print("\nStopped.")
        print(f"Played {taken} turn(s) this run ({self.turn} on this save).")

    def dryRun(self):
        """One turn that asks the model and prints its choice, executing nothing."""
        self.turn += 1
        obs = self.observe()
        self.actions.observation = obs
        report = obs.render(self.cfg, self.history)
        print(report)
        print("-" * 72)
        verb, args, reply = self.brain.decide(report, obs.screenshotPath,
                                              obs.legalVerbs())
        print(f"RAW REPLY:\n{reply}")
        print(f"\nPARSED: {verb} {args}  (not executed)")


# --------------------------------------------------------------------------
# Manual console — the same tool layer, driven by a human
# --------------------------------------------------------------------------

MANUAL_HELP = """Commands (the same grammar the model uses):
  <any game command>   press a / move up 3 / goto pokemon center / use ember ...
                       note <text> / check brock
  obs                  build and print this turn's report
  ask                  run one full model turn
  raw                  print the model's last raw reply
  memory               print memories.json as the harness sees it
  drop <text|all>      drop remembered notes matching that text
  help / quit

`forget` is a game command now - it deletes a move at a level-up prompt - so
the memory version is spelled `drop`.
"""


def manual(player: PlayerAI):
    print("=== player_ai manual console ===")
    print(MANUAL_HELP)
    player.actions.turn = player.turn
    obs = player.observe()
    player.actions.observation = obs
    print(obs.render(player.cfg, player.history))

    while True:
        try:
            line = input("\nplay> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        low = line.lower()

        try:
            if low in ("q", "quit", "exit"):
                break
            if low in ("help", "?"):
                print(MANUAL_HELP)
                continue
            if low in ("obs", "state", "report"):
                obs = player.observe()
                player.actions.observation = obs
                print(obs.render(player.cfg, player.history))
                continue
            if low == "ask":
                player.step()
                continue
            if low == "raw":
                print(player.brain.lastReply or "(nothing asked yet)")
                continue
            if low == "memory":
                print(json.dumps(player.memory.data, indent=2))
                continue
            # `forget` used to live here and mean "drop a memory". It is a game
            # command now - the one that deletes a move at a level-up prompt -
            # and two meanings for a word that destroys something in both
            # senses is not a collision worth keeping. The memory version moved
            # to `drop`; anyone reaching for the old spelling gets told so
            # rather than silently deleting notes about Growl.
            if low.startswith("drop"):
                target = line[len("drop"):].strip()
                if not target:
                    print("Usage: drop <text|all>")
                else:
                    print(f"dropped {player.memory.forget(target)} note(s)")
                continue

            parsed = parseCommand(line)
            if parsed is None:
                print(f"Not a command I know: {line!r}")
                continue
            obs = player.observe()
            player.actions.observation = obs
            outcome = player._perform(parsed[0], parsed[1], obs)
            # An operator typing `catch pidgey` in here means it just as much as
            # the model does, and the reminder is the same one either way.
            player._setPursuit(parsed[0], parsed[1], outcome, obs.state)
            print(outcome)
        except ConnectionError as exc:
            print(f"Lost the emulator: {exc}")
            break

    print("Disconnected.")


# --------------------------------------------------------------------------
# GUI mode — an operator console next to the terminal
# --------------------------------------------------------------------------


def runGui(player: PlayerAI, maxTurns: int | None):
    """Play with a Tkinter console alongside it: pause, resume, and hand the
    model a short-term request. All the usual THINK/ACTION/RESULT printing
    still happens in the terminal - the window only owns pause and input.

    Every submitted request is judged before the model ever sees it: a free
    instant filter, then a separate model call that reviews it against the
    current game state (see feasibility.py). That runs on its own thread too,
    so a slow judgment never stalls a turn or freezes the window.

    Tkinter needs the main thread, so the play loop runs on a background
    thread instead; every side only ever touches the shared OperatorInbox.
    """
    from feasibility import FeasibilityWorker, Referee
    from operator_gui import OperatorGui
    from operator_inbox import OperatorInbox

    inbox = OperatorInbox()
    player.inbox = inbox

    playThread = threading.Thread(target=lambda: player.run(maxTurns=maxTurns),
                                  daemon=True)
    playThread.start()

    referee = Referee(player.cfg.model, ollamaHost=player.cfg.ollamaHost)
    worker = FeasibilityWorker(inbox, referee,
                               getSituationReport=lambda: player.lastReport)
    worker.start()

    OperatorGui(inbox).run()   # blocks until the window is closed

    inbox.stop()
    playThread.join(timeout=5)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def buildConfig(args) -> Config:
    cfg = Config(model=args.model, ollamaHost=args.ollama_host,
                 mgbaHost=args.host, mgbaPort=args.port,
                 goal=args.goal or "", logPath=args.log)
    cfg.sendImage = not args.no_image
    cfg.showDestinations = not args.no_places
    cfg.temperature = args.temperature
    cfg.turnDelay = args.delay
    cfg.objectivesPath = Path(args.objectives).resolve()
    cfg.memoriesPath = Path(args.memories).resolve()
    cfg.useObjectives = not args.no_objectives
    cfg.think = args.think
    if args.think:
        cfg.numPredict = max(cfg.numPredict, 1024)   # room to think AND answer
    if args.screenshot:
        cfg.screenshotPath = Path(args.screenshot).resolve()
    return cfg


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("mode", nargs="?", default="play",
                        choices=("play", "once", "manual", "dry-run", "gui"))
    parser.add_argument("--model", default=Config.model)
    parser.add_argument("--ollama-host", default=None,
                        help="e.g. http://192.168.1.20:11434")
    parser.add_argument("--host", default=Config.mgbaHost)
    parser.add_argument("--port", type=int, default=Config.mgbaPort)
    parser.add_argument("--goal", default=None,
                        help="one line of intent shown to the model every turn")
    parser.add_argument("--turns", type=int, default=None,
                        help="stop after this many turns")
    parser.add_argument("--temperature", type=float, default=Config.temperature)
    parser.add_argument("--delay", type=float, default=Config.turnDelay,
                        help="seconds between turns")
    parser.add_argument("--screenshot", default=None,
                        help="where to write the frame the model sees")
    parser.add_argument("--think", action="store_true",
                        help="let a thinking model reason before answering "
                             "(slower, and it may never reach the ACTION line)")
    parser.add_argument("--no-image", action="store_true",
                        help="text-only prompts (for models without vision)")
    parser.add_argument("--no-places", action="store_true",
                        help="skip the walkable-destination survey each turn")
    parser.add_argument("--objectives", type=Path, default=Config.objectivesPath,
                        help="walkthrough to follow (objectives.json)")
    parser.add_argument("--memories", type=Path, default=Config.memoriesPath,
                        help="where progress and notes are stored")
    parser.add_argument("--no-objectives", action="store_true",
                        help="play with no walkthrough (notes still work)")
    parser.add_argument("--log", type=Path, default=None,
                        help="append every turn to this JSONL file")
    args = parser.parse_args()

    cfg = buildConfig(args)

    try:
        player = PlayerAI(cfg)
    except OSError as exc:
        print(f"Could not connect to mGBA on {cfg.mgbaHost}:{cfg.mgbaPort} - {exc}")
        print("Load mGBA/mgba_server.lua in mGBA (Tools > Scripting) and retry.")
        return 1

    with player:
        if args.mode != "manual":
            player.brain.preload()
        if args.mode == "manual":
            manual(player)
        elif args.mode == "dry-run":
            player.dryRun()
        elif args.mode == "once":
            player.step()
        elif args.mode == "gui":
            runGui(player, args.turns)
        else:
            player.run(maxTurns=args.turns)
    return 0


if __name__ == "__main__":
    sys.exit(main())
