"""Battle and bag RAM reads: the battle's menus, cursors and screens, the party order, a trainer's change offer,
Safari counts, and what each medicine does."""

from __future__ import annotations

import functools
import re
import struct
import sys
from pathlib import Path

import dialog
import game
import menus

HERE = Path(__file__).resolve().parent
for _p in (HERE / "mGBA", HERE / "battle"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mgba_client import MGBAError
from move_learn import SUMMARY_CALLBACK, battlePages
from offmap import SAVE_BLOCK1_PTR, SAVE_BLOCK2_PTR, WHITEOUT_CB2
from rommaps import RomReader

from rom import bytes as romBytes

# a result that quotes the battle keeps all its words in the history: the model reads every page the harness passed
BATTLE_SAID = "the battle said: "
# EXT_CTRL_CODE_PAUSE_UNTIL_PRESS: a trainer's defeat line waits for A with it and no page break (LeafGreen v1.1)
PAUSE_UNTIL_PRESS = bytes([0xFC, 0x09])
BATTLE_MOVED = "the battle moved on: "
# a refused battle command read as its move missing, and the model pressed A and attacked a turn late
NOTHING_USED = "nothing was used: no move, item or switch"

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
SAFARI_NO_TRAINING = ("Battles here train nothing: your Pokemon never fight in the Safari Zone and earn no "
                      "experience, you can only catch.")
# gNumSafariBalls (u8), then gSafariZoneStepCounter (u16). The steps count down from 600 only while the Safari is
# on, and both drop to 0 as it ends (pokefirered src/safari_zone.c), so steps above 0 means the player is in it.
SAFARI_COUNTS = 0x02039994

# gActionSelectionCursor and gMoveSelectionCursor, 4 bytes each, one per battler
# (LeafGreen v1.1, measured live). Each keeps its slot while its menu is hidden,
# so the one that changed on a tap is the menu on screen.
BATTLE_CURSORS = 0x02023FF8

# Screens a battle opens over itself, by callback2 (LeafGreen v1.1). The battle
# message buffer does not change under them, so only the screen id shows them.
PARTY_SCREEN = "0811EBF1"  # the party menu's callback2, in battle and on the map
BATTLE_MENUS: dict[str | None, str] = {"08107F31": "bag", PARTY_SCREEN: "party menu",
                                       SUMMARY_CALLBACK: "summary screen"}
BATTLE_MAIN = "08011115"

# callback2 while the player is on the map or fading to or from it, and while a battle starts
# (LeafGreen v1.1, mGBA/screens.json). Any other id held through a fade, out of battle, is a
# full screen over the map, where walking does nothing and only buttons work.
FIELD_SCREENS = frozenset({
    "080565C9", "0805681D", "08056761", "08056731", "080C9BE5", "080567F1", "080568BD",
    "080568F5", "08056659", WHITEOUT_CB2,
    "080565BD", "0800FDB1", "0801051D", BATTLE_MAIN, "080777FD"})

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


# The party menu in battle lists the party in battle order, the one out first,
# while the state dict's party keeps the save's order. gBattlePartyCurrentOrder
# holds that order: 3 bytes, one party index per nibble, high nibble first
# (01 23 45 at the start of a battle, 10 23 45 after slot 1 and 2 swap).
BATTLE_PARTY_ORDER = 0x0203B0DC
# gBattlerPartyIndexes[0], u16: the party slot the player's battler is. gBattlePartyCurrentOrder is only
# brought up to date when the party menu opens (it still read 10 23 45 with slot 0 out, before the menu).
BATTLER_PARTY_INDEX = 0x02023BCE
# gBattleMons[0].status2, the player's battler: confusion and infatuation, which
# the state dict's status leaves out (pokefirered include/constants/battle.h).
BATTLER_STATUS2 = 0x02023BE4 + 0x50
STATUS2_CONFUSION, STATUS2_INFATUATION = 0x7, 0xF0000
# gStatuses3, u32 per battler (a single's foe is battler 1): Leech Seed is a volatile status kept here, not in the party's status byte.
STATUSES3, STATUS3_LEECHSEED = 0x02023DFC, 0x4
BATTLER_SIZE = 0x58  # gBattleMons


# gPartyMenu.action (LeafGreen v1.1, measured): PARTY_ACTION_SEND_OUT on the party menu a faint or
# Baton Pass opens, where B only buzzes (pokefirered HandleChooseMonCancel). It outlives the menu.
PARTY_MENU_ACTION, PARTY_ACTION_SEND_OUT, PARTY_ACTION_USE_ITEM = 0x0203B0A0 + 11, 1, 3
# gSpecialVar_ItemId (src/item_menu.c, LeafGreen v1.1, measured): the bag item being used. It outlives the use.
ITEM_IN_USE = 0x0203AD30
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


# Double battles (pokefirered battle_main.c, battle_controller_player.c). Our battlers are 0 (left) and 2 (right).
BATTLE_TYPE_DOUBLE = 0x01
# gBattleCommunication: each battler's input state while the game collects the turn. 3 and up: its choice is taken.
BATTLE_INPUT, INPUT_TAKEN = 0x02023E82, 3
# gBattlerControllerFuncs (IWRAM, u32 per battler) and the player's target pick, measured on LeafGreen v1.1:
# 0x14 above FireRed's symbol (HandleInputChooseAction 0x0802E44D, HandleInputChooseMove 0x0802EA25 read the same way).
BATTLER_FUNCS, CHOOSE_TARGET = 0x03004FE0, 0x0802E689
# gMultiUsePlayerCursor (IWRAM): the battler the target pick is on. 0xFF on the move list, 1 as the pick opened.
# Right steps to the next battler in the order 0, 2, 3, 1, wrapping and skipping the one choosing.
TARGET_CURSOR = 0x03004FF4


def doubleBattle(client) -> bool:
    """Whether the battle on screen is a double. gBattleTypeFlags outlives its battle: ask only in one."""
    return bool(client.peek(BATTLE_TYPE_FLAGS, 1)[0] & BATTLE_TYPE_DOUBLE)


def choiceTaken(client, battler: int) -> bool:
    return client.peek(BATTLE_INPUT + battler, 1)[0] >= INPUT_TAKEN


def choosingTarget(client, battler: int) -> bool:
    """The target pick a single-target move opens in a double, after its A: a cursor over the battlers, A confirms."""
    return int.from_bytes(client.peek(BATTLER_FUNCS + 4 * battler, 4), "little") == CHOOSE_TARGET


def targetCursor(client) -> int:
    return client.peek(TARGET_CURSOR, 1)[0]


# SaveBlock2's pokedex.owned and .seen (pokefirered include/global.h): a bit per national dex number. Owned is set by
# a catch, gift, trade or evolution and never cleared, so a Pokemon in the PC counts, which the party alone missed.
# Measured 2026-10-30: route3 reads 12 seen, 2 owned, as the game's POKéDEX screen does.
DEX_OWNED, DEX_SEEN, DEX_FLAGS_LEN = 0x28, 0x5C, 52
# The Kanto dex the game shows until the Hall of Fame, and FLAG_SYS_POKEDEX_GET in SaveBlock1's flags.
KANTO_DEX, FLAGS_AT, POKEDEX_FLAG = 151, 0xEE0, 0x829
# sSpeciesToNationalPokedexNum maps species 1-251 to themselves, a run the ROM holds once (LeafGreen v1.1).
NATIONAL_RUN, SPECIES_COUNT = struct.pack("<251H", *range(1, 252)), 411


@functools.cache
def _dexTable() -> tuple:
    """(species id, national dex number, name) for every species, from the ROM. Empty if the table is not found."""
    rom = RomReader(romBytes())
    at = rom.data.find(NATIONAL_RUN)
    if at < 0:
        return ()
    numbers = struct.unpack_from(f"<{SPECIES_COUNT}H", rom.data, at)
    return tuple((sid, n, rom.speciesName(sid)) for sid, n in enumerate(numbers, 1))


def _dexSpecies(client, at: int) -> dict:
    base = struct.unpack("<I", client.peek(SAVE_BLOCK2_PTR, 4))[0]
    flags = client.read_range(base + at, DEX_FLAGS_LEN)
    return {sid: name for sid, n, name in _dexTable() if flags[(n - 1) // 8] >> (n - 1) % 8 & 1}


def ownedSpecies(client) -> dict:
    """{species id: name} of every species the Pokedex marks caught."""
    return _dexSpecies(client, DEX_OWNED)


def seenSpecies(client) -> dict:
    """{species id: name} of every species the Pokedex marks seen: a foe is marked once it is sent out."""
    return _dexSpecies(client, DEX_SEEN)


def kantoCount(species: dict) -> int:
    """How many of species (ownedSpecies, seenSpecies) the game's Kanto Pokedex counts."""
    return sum(1 for sid, n, _ in _dexTable() if sid in species and n <= KANTO_DEX)


def hasPokedex(client) -> bool:
    """Oak has given the Pokedex: before it the player has no counts to read."""
    base = struct.unpack("<I", client.peek(SAVE_BLOCK1_PTR, 4))[0]
    return bool(client.peek(base + FLAGS_AT + POKEDEX_FLAG // 8, 1)[0] >> POKEDEX_FLAG % 8 & 1)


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


def fieldSlots(client, state: dict) -> set:
    """Our party slots on the field: a double has the partner on battler 2 too, which the game refuses to send in."""
    battle = state.get("battle") or {}
    if battle.get("double"):
        return {b.get("party_index") for b in battle.get("battlers") or () if b.get("battler") in (0, 2)}
    return {slotOut(client)}


def fieldOrderParty(client, state: dict, menu: str | None):
    """Put the state dict's party back in the save's order: the party menu and its summary screen hold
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


def itemInUse(client, callback2: str | None) -> int | None:
    """The id of the bag item the party screen up is choosing a Pokemon (or its move) for, else None."""
    if callback2 != PARTY_SCREEN:
        return None
    try:
        if client.peek(PARTY_MENU_ACTION, 1)[0] != PARTY_ACTION_USE_ITEM:
            return None
        return int.from_bytes(client.peek(ITEM_IN_USE, 2), "little") or None
    except (MGBAError, ValueError, IndexError):
        return None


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


PARTY_MESSAGE = 6  # the party screen's message box (pokefirered PartyMenuPrintText)


def itemUseLine(client, callback2: str | None, state: dict) -> str | None:
    """What the party screen asks while a bag item is in use, or None when none is. It never offers B: B drops
    the use, and a model told "B goes back" pressed it on an ETHER's move list until the turn ran out."""
    item = itemInUse(client, callback2)
    if item is None:
        return None
    # The item's result, or a miss, prints while both bytes itemInUse reads stay put, and the item may be gone.
    try:
        message = menus.placed(client, PARTY_MESSAGE)
        words = menus.boxText(client, PARTY_MESSAGE) if message else ""
    except (MGBAError, ValueError, IndexError, struct.error):
        message, words = False, ""
    if message:
        said = f'the game says: "{words}"' if words else "the game is printing a message about the item"
        return f"{said}, and `press a` moves it on"
    name = next((e.get("name") for pocket in (state.get("bag") or {}).values() if isinstance(pocket, list)
                 for e in pocket if e.get("id") == item), None) or "an item from the bag"
    if submenu := partySubmenu(client, callback2):
        return (f"you are using {name}, and the game asks which move it is for: {menus.describe(submenu)}. "
                f"`press down` moves the cursor, and `press a` uses {name} on the move the cursor is on")
    return (f"you are using {name}, and the game asks which Pokemon it is for. `press down` moves the cursor, "
            f"and `press a` picks the Pokemon it is on")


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
# sGpuBgConfigs2 (pokefirered bg.c: 16-byte entries, `tilemap` at +4), LeafGreen v1.1: the ROM loads this literal 35 times.
# BattleCreateYesNoCursorAt draws its cursor as tiles 1 over 2 in BG0's column 0x18, row 9 on YES and 11 on NO,
# for every battle-engine YES/NO and the evolution scene's alike, and the answer clears it.
BG_CONFIGS, YESNO_COLUMN, YESNO_ROWS, CURSOR_TILES = 0x030008E8, 0x18, (9, 11), (1, 2)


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


def yesNoWaiting(client) -> bool:
    """A battle-style YES/NO box has its cursor drawn. A page ending in "?" is no proof: a trainer's line can end in one.

    Read only where such a box is drawn (a battle, the evolution scene): another screen owns BG0 otherwise."""
    try:
        tilemap = int.from_bytes(client.peek(BG_CONFIGS + 4, 4), "little")
        if not 0x02000000 <= tilemap < 0x02040000:
            return False
        for row in YESNO_ROWS:
            cells = client.peek(tilemap + (row * 32 + YESNO_COLUMN) * 2, 66)
            if (cells[0] | cells[1] << 8) & 0x3FF == CURSOR_TILES[0] and (cells[64] | cells[65] << 8) & 0x3FF == CURSOR_TILES[1]:
                return True
        return False
    except (MGBAError, ValueError, IndexError):
        return False


def nextFoe(client) -> str:
    """The Pokemon a trainer is about to send out, from its "<trainer> is about to use <next>." page."""
    pages, _ = battlePages(client)
    found = re.search(r"about to use (.+?)\.?$", pages[0]) if pages else None
    return found.group(1) if found else "its next Pokemon"


def battleChoice(client) -> dict:
    """A battle's YES/NO: up once the script waits on its box and the page has printed. Its cursor is not sMenu's.

    The page outlives its answer: the party menu that YES opens is drawn over the same question."""
    # A learn-move YES/NO sits between screens, where battleMenu is None. Only a
    # named menu (bag, party, summary) covers the question.
    if battleMenu(game.screen(client).get("callback2")):
        return {"open": False, "choice": None}
    _, shown = battlePages(client)
    if shown is None or not yesNoWaiting(client) or client.peek(dialog.PRINTER_IDLE, 1)[0]:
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
# themselves key items - state dict reports them separately for that reason, and
# neither is reachable from this row.
#
# That row is the menu the model cannot play. A cursor on a 240x160 screenshot
# is a few pixels of highlight, so LEFT and RIGHT look identical in the
# aftermath, and a model that cannot see which pocket it is in oscillates
# between two of them indefinitely - the exact failure the move cursor above
# would have had if `use` made it press the directions itself. The fix is the
# same one: the harness knows the pocket and the row from state dict, so it
# counts the taps and the model names the item (`bag poke ball`).
BAG_POCKETS = (("items", "ITEMS"),
               ("key_items", "KEY ITEMS"),
               ("poke_balls", "POKE BALLS"))

# What a medicine does, from the ROM's item effect table (pokefirered
# gItemEffectTable, src/data/pokemon/item_effects.h): one pointer per item from
# POTION on, each to bytes whose bits say what it heals. the state dict's
# battle_usage says only "on a Pokemon", the same for a POTION and a REVIVE.
# The data opens with POTION, ANTIDOTE and BURN HEAL, whose bytes occur once in
# the ROM (POTION's alone occur 11 times), so they find it in every revision.
# The search stays in the 0x0824-0x0825 region, with the species and move tables.
ITEM_POTION = 13
ITEM_EFFECT_COUNT = 163                    # POTION .. ENIGMA BERRY
ITEM_EFFECT_SEARCH = (0x08240000, 0x20000)
POTION_EFFECT = bytes([0, 0, 0, 0, 0x04, 0, 20])
EFFECT_DATA_START = POTION_EFFECT + bytes([0, 0, 0, 0x10, 0, 0, 0, 0, 0, 0x08, 0, 0])
# The bits bag can judge from state dict, as PokemonUseItemEffects (pokemon.c)
# reads them: byte 3 cures a status, byte 4 heals HP, and with REVIVE only from
# 0 HP. Byte 5's friendship bits change nothing unless another effect landed.
EFFECT_CURES = {0x20: "asleep", 0x10: "poisoned", 0x08: "burned",
                0x04: "frozen", 0x02: "paralyzed"}
EFFECT_STATUS = {"SLP": 0x20, "PSN": 0x10, "TOX": 0x10, "BRN": 0x08,
                 "FRZ": 0x04, "PAR": 0x02}
EFFECT_HEAL_HP, EFFECT_REVIVE, EFFECT_FRIENDSHIP = 0x04, 0x40, 0xE0
# Byte 4's PP bits. PP_ONE (an ETHER, a LEPPA BERRY) makes the game ask which move after the Pokemon
# (ItemUseCB_TryRestorePP, party_menu.c); PP_ALL alone (an ELIXIR) fills every move.
EFFECT_PP_ALL, EFFECT_PP_ONE = 0x08, 0x10
# Only on the Pokemon in battle: byte 0 cures love, byte 3 confusion.
EFFECT_LOVE, EFFECT_CONFUSION = 0x80, 0x01
# The only battle items the game never takes out of the bag (IsItemFlute, party_menu.c: ItemUseCB_MedicineStep
# skips RemoveBagItem for them). Every other battleUsage item in items.json is spent: the balls, the stat boosters
# and the POKE DOLL in item_use.c, medicines and ethers in party_menu.c. The POKE FLUTE is a key item, so bag
# refuses it before this matters.
UNSPENT_ITEMS = frozenset({39, 40, 41})  # BLUE, YELLOW, RED FLUTE


def _readEffectTable(client, size: int) -> dict:
    """{item id: its first `size` effect bytes} for every item the ROM's table has, empty when it is not found."""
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
            effects[ITEM_POTION + i] = (blob[at:at + size] if 0 <= at <= len(blob) - size
                                        else client.peek(ptr, size))
    return effects


def readItemEffects(client) -> dict:
    """{item id: its first 6 effect bytes} for every item the ROM's table has.

    Empty when the table is not found, and bag then refuses nothing on effect.
    """
    return _readEffectTable(client, 6)


def readItemHeals(client) -> dict:
    """{item id: HP it heals, 255 for all of it} for the medicines that heal HP and do not revive."""
    return {item: effect[6] for item, effect in _readEffectTable(client, 7).items()
            if effect[4] & EFFECT_HEAL_HP and not effect[4] & EFFECT_REVIVE}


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


def fullPP(basePP: int, ppUp: int) -> int:
    """A move's most PP, as CalculatePPWithBonus (pokemon.c) adds each PP Up's fifth."""
    return basePP + basePP * 20 * ppUp // 100


def ppMoves(mon: dict, basePP) -> list:
    """The move slots of `mon` below their full PP, by `basePP(move name)`; a move it cannot price is left out."""
    slots = []
    for slot, move in enumerate(mon.get("moves") or []):
        base = basePP(move.get("name") or "")
        if base and int(move.get("pp") or 0) < fullPP(base, int(move.get("pp_up") or 0)):
            slots.append(slot)
    return slots


def ppTargets(effect: bytes, party: list, basePP) -> list | None:
    """The party slots a PP item would do something to; None when `effect` is not one, as medicineTargets."""
    if not effect[4] & (EFFECT_PP_ALL | EFFECT_PP_ONE) or effect[4] & ~(EFFECT_PP_ALL | EFFECT_PP_ONE):
        return None
    return [i for i, mon in enumerate(party or []) if not mon.get("is_egg") and ppMoves(mon, basePP)]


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
    if effect[4] & (EFFECT_PP_ALL | EFFECT_PP_ONE):
        needs.append("has a move below its full PP")
    return " or ".join(needs)


def foeSeeded(client, battler: int = 1) -> bool:
    return bool(int.from_bytes(client.peek(STATUSES3 + 4 * battler, 4), "little") & STATUS3_LEECHSEED)


def foeConfused(client, battler: int = 1) -> bool:
    return bool(int.from_bytes(client.peek(BATTLER_STATUS2 + BATTLER_SIZE * battler, 4), "little") & STATUS2_CONFUSION)
