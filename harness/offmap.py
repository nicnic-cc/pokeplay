"""Before the game reaches the map (title, menus, Oak's speech) RAM reads map 0,0 at tile 0,0; after a blackout, a black screen.

Upstream took that for a real map and offered walking; player_ai calls these functions to tell the model it is not on the map yet.
Map 0,0 is a link-battle room no single-player game can be in, so the test needs no per-ROM screen ids.
"""

import functools
import struct
import time
from collections.abc import Sequence

import game
import naming_screen
from mgba_client import gen3_decode
from rommaps import RomReader

from rom import bytes as romBytes

INTRO_RAM = (0, 0, 0, 0)

# After a blackout, Task_RushInjuredPokemonToCenter prints "scurried to a POKéMON CENTER" on black (LeafGreen v1.1).
G_TASKS, TASK_SIZE, SCURRY_TASK = 0x03005090, 40, 0x0807F445
SCURRY_SETUP = 0  # tState while it makes the text window: up to ~80 ms, and a tap then is dropped too
SCURRY_PRINTING = (1, 4)  # tState while the text (Center, or home to Mom) prints and waits on its closing \p
WHITEOUT_CB2 = "080566B9"  # callback2 while the screen is black before the warp
SCURRY_WAIT = 6.0  # game seconds (Actions._gameDeadline): black before the warp (~1 s) plus the print (~2 s), with room to spare

NOT_ON_MAP = ("The game has not reached the map yet: this is the title screen, a menu or the opening "
              "speech. There is nowhere to walk. Look at the screenshot and press A to move it on. "
              "Your objective starts once you are on the map.")


def ramOf(state: dict) -> tuple:
    p = state.get("player") or {}
    return (p.get("map_bank"), p.get("map_number"), p.get("x"), p.get("y"))


def beforeMap(state: dict) -> bool:
    """Whether the game is on the title, a menu or the intro: no map loaded yet."""
    return not state.get("in_battle") and ramOf(state) == INTRO_RAM


def markOffMap(obs, state: dict):
    """Turn an off-map observation into a text-box turn: press and note only, no map, places or objective.

    Same move upstream makes for a wiped party (see _partyWiped). The naming keyboard keeps its own context.
    """
    if not beforeMap(state):
        return
    obs.dialogOpen, obs.choiceOpen = True, False
    obs.dialogText, obs.dialogTextLive = "", False  # NOTE carries the harness's words; "It says:" quotes only the game
    obs.note = " ".join(n for n in (NOT_ON_MAP, obs.note) if n)
    obs.noDialogNotice, obs.lostOnMap = "", False
    obs.fix, obs.destinations, obs.hidden = None, [], 0
    obs.objectiveText = ""


def scurryState(client) -> int | None:
    """The blackout task's tState, or None when it is not running."""
    raw = bytes(client.peek(G_TASKS, TASK_SIZE * 16))
    for i in range(16):
        func, active = struct.unpack_from("<IB", raw, i * TASK_SIZE)
        if active == 1 and func == SCURRY_TASK:
            return struct.unpack_from("<h", raw, i * TASK_SIZE + 8)[0]
    return None


def throughScurry(actions, button: str) -> dict | None:
    """Tap until the black screen after a blackout takes the press; the world mark from just before that tap.

    It drops every button until its text has printed, so one A read "nothing responded". None: not that screen.
    Waits through the task's setup state, and stops once it leaves its print state, so no tap lands on the
    nurse's first line.
    """
    if button not in ("A", "B"):
        return None
    client, mark, black = actions.client, None, False
    expired = actions._gameDeadline(SCURRY_WAIT)
    while not expired():
        state = scurryState(client)
        if state is None:
            # CB2_WhiteOut: black before the warp (a battle's or field poison's); the task starts ~0.1 s after it
            black = black or game.screen(client).get("callback2") == WHITEOUT_CB2
            if not black or mark is not None:
                return mark
        elif state == SCURRY_SETUP:
            pass
        elif state not in SCURRY_PRINTING:
            return mark
        else:
            mark = actions._worldMark()
            actions._menuTap(button, 1)
            continue
        time.sleep(0.05)
    return mark


def pressEffect(before: tuple, after: tuple) -> str:
    """What a button press did while off the map; "" when neither side was, so upstream's own answer stands.

    Upstream judges a press by a text box or a moved tile; in the intro neither shows, and it says "walk instead".
    """
    if after == INTRO_RAM:
        return " - the game is still before the map; look at the screenshot to see what changed"
    if before == INTRO_RAM:
        return " - the game has reached the map; you can walk now"
    return ""


def namingBlock(state: dict, soFar: str) -> str:
    """The report's naming block for the intro keyboards; "" leaves upstream's Pokemon-nickname block in place.

    Upstream's text is written for a nickname, and the model named itself SPARKY. Which person: the screen says.
    """
    if ramOf(state) != INTRO_RAM:
        return ""
    lines = [("THE GAME IS ASKING FOR A PERSON'S NAME, NOT A POKEMON'S: first your own (the player), "
              "then your rival's. The top of the screenshot says which: \"YOUR NAME?\" or \"RIVAL's NAME?\"."),
             "  An on-screen keyboard is up. Do not press letters one at a time."]
    if soFar:
        lines.append(f'  Typed so far (it will be cleared first): "{soFar}"')
    lines.append("  Make one up with some wit: a pun, a food, a tiny joke. Not the word PLAYER or RIVAL, "
                 "not your role, not a name from the Pokemon games, and not the name you gave the other person.")
    lines.append("  Answer with `name <name>`, 1-7 letters, and the keyboard will be typed and confirmed for you.")
    return "\n".join(lines)


# Names the game holds (LeafGreen v1.1), via pointers as the blocks move between saves: the player's opens SaveBlock2,
# the rival's is in SaveBlock1, and PokemonStorage keeps 14 boxes of 30 after a currentBox byte (padded to 4).
# NAMING_DEST: the slot the intro keyboard writes, the player's or the rival's (measured on both).
SAVE_BLOCK1_PTR, SAVE_BLOCK2_PTR, STORAGE_PTR, NAMING_DEST = 0x03005008, 0x0300500C, 0x03005010, 0x020079A0
RIVAL_NAME, PERSON_NAME_LEN = 0x3A4C, 8
BOXES_AT, BOX_SLOTS, BOX_MON_SIZE = 4, 14 * 30, 80
NICKNAME, NICKNAME_LEN, FLAGS = 8, 10, 19  # flags: bit 0 bad egg, bit 1 has a species, bit 2 egg
HAS_SPECIES, NOT_A_MON = 0x2, 0x5
# SaveBlock1's lastHealLocation (map group, number: the town a blackout sends you to, set on entering its Center),
# its game stat 15, the nurse's heals (a whiteout's heal leaves it), and SaveBlock2's key it is XORed with
# (both measured 2026-10-29: Mt Moon's respawn reads Route 4, and a heal at nurse_welcome took the count 6 to 7).
RESPAWN_AT, NURSE_HEALS_AT, STAT_KEY_AT = 0x1C, 0x123C, 0xF20


def respawnAndHeals(client) -> tuple | None:
    """((group, number) of the respawn town, the nurse's heals so far), or None before the save blocks are set."""
    ptr = lambda at: struct.unpack("<I", client.peek(at, 4))[0]
    sb1, sb2 = ptr(SAVE_BLOCK1_PTR), ptr(SAVE_BLOCK2_PTR)
    if not sb1 or not sb2:
        return None
    group, number = client.peek(sb1 + RESPAWN_AT, 2)
    return (group, number), ptr(sb1 + NURSE_HEALS_AT) ^ ptr(sb2 + STAT_KEY_AT)


@functools.cache
def speciesNames() -> frozenset:
    """Every species name, as a Pokemon nobody nicknamed is called."""
    rom = RomReader(romBytes())
    return frozenset(rom.speciesName(sid) for sid in range(1, 440))


def heldNames(client) -> list:
    """Names in use in the game's RAM that the party does not show: boxed nicknames, and the player's and the
    rival's but for the one this keyboard replaces (on the intro keyboards it holds a preset, KAZ or RED)."""
    ptr = lambda at: struct.unpack("<I", client.peek(at, 4))[0]
    dest = ptr(NAMING_DEST)
    people = (ptr(SAVE_BLOCK2_PTR), ptr(SAVE_BLOCK1_PTR) + RIVAL_NAME)
    names = [gen3_decode(client.read_range(at, PERSON_NAME_LEN)) for at in people if at != dest]
    boxes = client.read_range(ptr(STORAGE_PTR) + BOXES_AT, BOX_SLOTS * BOX_MON_SIZE)
    for at in range(0, len(boxes), BOX_MON_SIZE):
        mon = boxes[at:at + BOX_MON_SIZE]
        if mon[FLAGS] & HAS_SPECIES and not mon[FLAGS] & NOT_A_MON:
            names.append(gen3_decode(mon[NICKNAME:NICKNAME + NICKNAME_LEN]))
    return [n for n in names if n.strip() and n not in speciesNames()]


class GivenNames:
    """Names the model gave: a new one on any keyboard may not repeat one in use.

    The model once named both TOAST, and later a ZUBAT NOODLE beside its IVYSAUR NOODLE: the keyboard hides
    the party, and the prompt asked for a new name and it did not listen. In use means given since the last
    load, a party or boxed nickname that is not the species name, or the player's or rival's name (heldNames).
    """

    def __init__(self):
        self.given = []

    @staticmethod
    def norm(name: str) -> str:
        return naming_screen.sanitize(name)[0]  # compared as the keyboard will type it, not as asked

    def taken(self, state: dict, held: Sequence[str] = ()) -> list:
        party = [p.get("nickname") or "" for p in state.get("party") or [] if p.get("nickname") != p.get("species")]
        return list(dict.fromkeys(self.given + [self.norm(n) for n in [*party, *held] if n]))

    def clash(self, state: dict, wanted: str, held: Sequence[str] = ()) -> str:
        """Why `wanted` is refused on this keyboard, or "" to type it. `held`: heldNames."""
        if self.norm(wanted) not in self.taken(state, held):
            return ""
        if ramOf(state) == INTRO_RAM:
            return (f"{self.norm(wanted)} is taken: you gave that name on the other keyboard. This one wants a "
                    "different person's name (the top of the screen says whose), so make up another")
        return (f"{self.norm(wanted)} is taken: one of your Pokemon or a person already has that name. "
                f"Names in use: {', '.join(self.taken(state, held))}. Make up another")

    def add(self, name: str):
        self.given.append(self.norm(name))
