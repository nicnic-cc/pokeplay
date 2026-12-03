"""The planner's map data for every map, built from the ROM in RAM tiles: the tileData grids and connections
upstream's Pathfinder otherwise loads from hand-made JSON.
"""

import functools
import json
import operator
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

for _dir in ("locationTracking", "mGBA"):
    if str(Path(__file__).resolve().parent / _dir) not in sys.path:
        sys.path.append(str(Path(__file__).resolve().parent / _dir))

import boulders
import pathfinder as pf
import tiles
from encounterExtractor import RomReader
from mgba_client import gen3_decode_text
from trainerExtractor import (
    _BATTLE_LEN,
    _CALL,
    _CALL_IF,
    _END,
    _FIXED_LEN,
    _GOTO,
    _GOTO_IF,
    _MAX_SCRIPT_STEPS,
    TrainerRom,
    _decode,
)

from rom import load as romLoad

ITEMS, ITEM_SIZE = 0x083DAED4, 44  # gItems in LeafGreen U v1.1; an entry starts with its name
FIND_ITEM = bytes([0x1A, 0x00, 0x80])  # setorcopyvar VAR_0x8000, item: how an item ball's finditem starts
DYNAMIC = 127  # MAP_DYNAMIC: the warp leads back to wherever you came from
COUNTER, PC = 0x80, 0x83  # behaviours: talk across a counter; a PC you use with A
ITEM_BALL = 92
# What a gift ball's script hands over (a starter, the dojo's, Electrode at the Power Plant, the Silph Scope).
SET_VAR, GIVE_ITEM_VAR = 0x16, 0x8000  # setvar; giveitem's setorcopyvar (FIND_ITEM's 0x1A) loads VAR_0x8000
SHOW_MON, GIVE_MON, WILD_BATTLE = 0x75, 0x79, 0xB6  # showmonpic, givemon, setwildbattle: species comes first
# FRLG's own commands past upstream's table (loadhelp .. setmonmetlocation): Cerulean's load script opens with
# setworldmapflag, and a walk that stops there never reads the policeman's setobjectxyperm.
SCRIPT_LEN = {**_FIXED_LEN, GIVE_MON: 15, 0xC8: 5, 0xC9: 1, 0xCA: 1, 0xCB: 1, 0xCD: 3, 0xCE: 3, 0xCF: 1, 0xD0: 3,
              0xD2: 4, 0xD3: 5}
BOULDER = 97  # OBJ_EVENT_GFX_PUSHABLE_BOULDER
OBSTACLES = {95: pf.CUTTABLE, 96: pf.SMASHABLE_ROCK, BOULDER: pf.STRENGTH_BOULDER, 109: pf.BLOCKED}  # Snorlax
SWITCH, HOLE = 0x20, 0x66  # MB_STRENGTH_BUTTON, MB_FALL_WARP
PEOPLE = {64: ("Nurse", "pokemon_center"), 88: ("Mom", "pokemon_center"), 68: ("Clerk", "mart"),
          71: ("Professor Oak", "npc"), 76: ("Daisy", "npc"), 72: ("Rival", "npc")}  # by OBJ_EVENT_GFX id
SPRITES = json.loads(Path(__file__).with_name("sprites.json").read_text())
THINGS = {int(k): label for k, label in SPRITES["things"].items()}

# How a warp fires (pokefirered field_control_avatar.c): a door by pressing Up into it from below
# (TryDoorWarp); arrows and stairs by pressing their way while standing on them (TryArrowWarp); the rest by
# stepping onto them (TryStartWarpEventScript). A warp event on any other tile only fires from a script.
DOOR = 0x69
CAVE_DOOR = 0x60  # a gate or cave mouth: arriving on one walks the player a tile south (Task_ExitNonAnimDoor)
PRESS_ON = {0x62: "Right", 0x63: "Left", 0x64: "Up", 0x65: "Down",
            0x6C: "Right", 0x6D: "Left", 0x6E: "Right", 0x6F: "Left"}
STEP_ON = {0x60, 0x61, 0x66, 0x67, 0x6A, 0x6B, 0x71}
STAIRS = {0x61, 0x6A, 0x6B, 0x6C, 0x6D, 0x6E, 0x6F}  # connection type "stairs"; the rest are "door"
LEDGE_TYPE = {"Down": pf.LEDGE_DOWN, "Left": pf.LEDGE_LEFT, "Right": pf.LEDGE_RIGHT}  # no map has an up ledge
TOWARD = {(0, -1): "Up", (0, 1): "Down", (-1, 0): "Left", (1, 0): "Right"}


def _tileType(collision: int, attr: int) -> int:
    behaviour = attr & 0x1FF
    if behaviour in tiles.LEDGES:
        return LEDGE_TYPE.get(tiles.LEDGES[behaviour], pf.BLOCKED)
    kind = tiles.KINDS.get(behaviour, ("", tiles.PLAIN))[1]
    if kind == tiles.WATERFALL and not collision:
        return pf.WATERFALL  # a surfer climbs it going up and is carried down going down
    if collision or kind == tiles.WATERFALL:
        return pf.BLOCKED  # water too: a sea's solid border is painted water, and the game refuses it surfing
    if kind == tiles.WATER:
        return pf.WATER
    return pf.TALL_GRASS if (attr >> 24) & 7 == 1 else pf.WALKABLE  # land encounters, caves included


def _warpType(behaviour: int) -> int | None:
    """The planner's type for a warp event's tile, or None when its behaviour never fires a warp by walking."""
    if behaviour in PRESS_ON:
        return pf.WARP
    # entered only on purpose: a route never walks across a hole or ladder
    return pf.BLOCKED if behaviour in STEP_ON else None


def _isWarp(behaviour: int) -> bool:
    return behaviour == DOOR or behaviour in PRESS_ON or behaviour in STEP_ON


CHECK_FLAG, COMPARE_VAR, SET_OBJECT_XY_PERM, SET_METATILE = 0x2B, 0x21, 0x63, 0xA2
CHECK_TRAINER_FLAG, TRAINER_FLAGS = 0x60, 0x500  # a beaten trainer's flag is TRAINER_FLAGS + its id
RETURN, ADD_VAR, SUB_VAR = 0x03, 0x17, 0x18
VAR_WRITES = {0x16, 0x17, 0x18, 0x19, 0x1A, 0x26}  # setvar addvar subvar copyvar setorcopyvar specialvar: var first
# The save's vars[] (SaveBlock1 + VARS_AT, var 0x4000 first). VAR_TEMP_0..F are cleared by a warp, and vars
# from 0x8000 on are a script's own (VAR_RESULT, the player's x), so a placement on those is not followed.
VARS_AT, SAVED_VARS, TEMP_VARS = 0x1000, range(0x4010, 0x4100), range(0x4000, 0x4010)
CONDITIONS = [operator.lt, operator.eq, operator.gt, operator.le, operator.ge, operator.ne]  # goto_if's byte
NEGATION = {0: 4, 4: 0, 1: 5, 5: 1, 2: 3, 3: 2}
TABLE_SCRIPTS = {2, 4}  # MAP_SCRIPT_ON_FRAME_TABLE, ON_WARP_INTO_MAP_TABLE: run on a var's value, not on load
STANDING = {0, 1, 7, 8, 9, 10} | set(range(0x0D, 0x19))  # MOVEMENT_TYPE_NONE, LOOK_AROUND, FACE_*, ROTATE_*
# For a sign's script, past SCRIPT_LEN: what a sign runs that a load script never does. Lengths from event.inc.
SIGN_SCRIPT_LEN = {**SCRIPT_LEN, 0x3F: 8, 0x78: 5, 0x89: 3, 0x94: 3, 0x95: 4}
TRAINER_BATTLE, BATTLE_POINTERS = 0x5C, {0: 2, 1: 3, 2: 3, 3: 1, 4: 3, 5: 2, 6: 4, 7: 3, 8: 4}  # by its type byte
COPY_VAR, SET_OR_COPY_VAR, COMPARE_VARS, SET_FLAG, CLEAR_FLAG = 0x19, 0x1A, 0x22, 0x29, 0x2A
TEMP_FLAGS = range(0x20)  # wiped with VAR_TEMP_0..F on every map load
CALL_STD, MSGBOX_YESNO = 0x09, 5
ASKS = {0x6E, 0x6F, 0x70, 0x71, 0x72}  # yesnobox, multichoice and its kinds
MAX_SIGN_STATES = 40000


def _loadWalk(rom: bytes, bank: int, number: int) -> tuple:
    """placements() and scriptTiles() before their whens are checked against written: (placements, tiles, vars the
    load scripts write, each write as (var, value, when)). Both in the order the walk meets them. A write that is not
    a plain setvar has value and when None."""
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    isPtr = lambda at: base <= at < base + len(rom)
    table, starts = u32(tiles._header(rom, bank, number) + 8), []
    while isPtr(table) and rom[table - base]:
        if rom[table - base] not in TABLE_SCRIPTS:
            starts.append(u32(table + 1))
        table += 5
    out, seen, steps, written, tiles_, writes = [], set(), 0, set(), [], []
    # a path: pc, its when, the vars it set to a value known here, and the calls run inline to return to.
    # Rocket Hideout B4F's barrier stands while a temp var, set to 0 and counted up per beaten door grunt, is not 2.
    queue: list[tuple] = [(start, (), (), ()) for start in starts if isPtr(start)]
    while queue and steps < _MAX_SCRIPT_STEPS:
        pc, when, known, stack = queue.pop(0)
        vars = dict(known)
        test: tuple | None = None  # ("flag", flag), ("var", var, value) the save decides, or ("known", left, right)
        while isPtr(pc) and steps < _MAX_SCRIPT_STEPS:
            at = (pc, when, tuple(sorted(vars.items())), stack)
            if at in seen:
                break
            seen.add(at)
            steps += 1
            op = rom[pc - base]
            if op == SET_OBJECT_XY_PERM:
                out.append((u16(pc + 1), (u16(pc + 3), u16(pc + 5)), when))
            if op == SET_METATILE:
                x, y, metatile, solid = (u16(pc + n) for n in (1, 3, 5, 7))
                # an argument from a var (VarGet) is read when the script runs: left to the live map
                tiles_.append(((x, y), metatile, solid, when if max(x, y, metatile, solid) < 0x4000 else None))
            if op == RETURN and stack:
                pc, stack, test = stack[-1], stack[:-1], None
                continue
            if op in _END:
                break
            if op in (_CALL, _GOTO, _GOTO_IF, _CALL_IF):
                branch = op in (_GOTO_IF, _CALL_IF)
                cond, target, after = rom[pc - base + 1], u32(pc + 1 + branch), pc + 5 + branch
                # a call that writes a var this path knows runs inline, so the rest of the path sees its write
                inline = op in (_CALL, _CALL_IF) and bool(vars.keys() & _writes(rom, target))
                goes = CONDITIONS[cond](test[1], test[2]) if branch and test and test[0] == "known" and cond in NEGATION else None
                if not branch or goes is not None:
                    if goes is False:
                        pc, test = after, None
                        continue
                    if op in (_GOTO, _GOTO_IF):
                        pc, test = target, None
                        continue
                    if inline:
                        pc, stack, test = target, stack + (after,), None
                        continue
                    queue.append((target, when, tuple(vars.items()), ()))
                    pc, test = after, None
                    continue
                # FALSE (0) after checkflag takes the branch while the flag is clear, TRUE (1) while it is set
                if when is None or test is None or cond not in (NEGATION if test[0] == "var" else (0, 1)):
                    taken = stays = None
                elif test[0] == "var":
                    taken, stays = when + ((test[1], cond, test[2]),), when + ((test[1], NEGATION[cond], test[2]),)
                else:
                    taken, stays = when + ((test[1], cond == 1),), when + ((test[1], cond != 1),)
                queue.append((target, taken, tuple(vars.items()), stack + (after,) if inline else
                              stack if op == _GOTO_IF else ()))
                if op == _GOTO_IF or inline:
                    when = stays
                pc, test = after, None
            elif op in SCRIPT_LEN:
                a, b = u16(pc + 1), u16(pc + 3)
                test = (("flag", a) if op == CHECK_FLAG else ("flag", TRAINER_FLAGS + a) if op == CHECK_TRAINER_FLAG
                        else ("known", vars[a], b) if op == COMPARE_VAR and a in vars
                        else ("var", a, b) if op == COMPARE_VAR and a in SAVED_VARS else None)
                by = b if b < 0x4000 else vars.get(b)  # subvar's argument is VarGet: a var's value, or a number
                if op == SET_VAR:
                    vars[a] = b
                    writes.append((a, b, when))
                elif op == ADD_VAR and a in vars or op == SUB_VAR and a in vars and by is not None:
                    vars[a] = (vars[a] + b if op == ADD_VAR else vars[a] - by) & 0xFFFF
                elif op in VAR_WRITES:
                    vars.pop(a, None)
                elif op == SPECIAL:  # a special may write any of a script's own vars
                    vars = {k: v for k, v in vars.items() if k < 0x8000}
                if op in VAR_WRITES:
                    written.add(a)
                    if op != SET_VAR:
                        writes.append((a, None, None))
                pc += SCRIPT_LEN[op]
            else:
                break
    return out, tiles_, written, writes


def _writes(rom: bytes, script: int) -> set:
    """The vars any path through script writes, its calls included."""
    base, out = tiles.ROM_BASE, set()
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    queue, seen = [script], set()
    while queue and len(seen) < _MAX_SCRIPT_STEPS:
        pc = queue.pop()
        while base <= pc < base + len(rom) and pc not in seen and len(seen) < _MAX_SCRIPT_STEPS:
            seen.add(pc)
            op = rom[pc - base]
            if op in VAR_WRITES:
                out.add(int.from_bytes(rom[pc - base + 1:pc - base + 3], "little"))
            if op in _END:
                break
            if op in (_CALL, _GOTO, _GOTO_IF, _CALL_IF):
                queue.append(u32(pc + 1 + (op in (_GOTO_IF, _CALL_IF))))
                if op == _GOTO:
                    break
                pc += 5 + (op in (_GOTO_IF, _CALL_IF))
            elif op in SCRIPT_LEN:
                pc += SCRIPT_LEN[op]
            else:
                break
    return out


def _signLasts(rom: bytes, script: int) -> bool:
    """Whether a read of this sign stands: on no path does it read a temp var or flag the path did not set, which a
    map load wipes and re-sets (Vermilion Gym's cans), or ask a question or show a menu (a slot machine is used, not
    read). Silph Co's doors set VAR_TEMP_1 before they read it. A script the walk cannot finish does not last."""
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    seen, stack = set(), [(script, frozenset(), ())]
    stack: list[tuple[int, frozenset, tuple]]
    while stack:
        pc, written, returns = stack.pop()
        while (pc, written, returns) not in seen:
            if not base <= pc < base + len(rom) or len(seen) > MAX_SIGN_STATES:
                return False
            seen.add((pc, written, returns))
            op, a, b = rom[pc - base], u16(pc + 1), u16(pc + 3)
            read = {COPY_VAR: {b}, SET_OR_COPY_VAR: {b}, COMPARE_VAR: {a}, COMPARE_VARS: {a, b}}.get(op, set())
            if op in ASKS or op == CALL_STD and rom[pc - base + 1] == MSGBOX_YESNO \
                    or any(v in TEMP_VARS and v not in written for v in read) \
                    or op == CHECK_FLAG and a in TEMP_FLAGS and ("flag", a) not in written:
                return False
            if op in (SET_VAR, COPY_VAR, SET_OR_COPY_VAR):
                written |= {a}
            elif op in (SET_FLAG, CLEAR_FLAG):
                written |= {("flag", a)}
            if op == RETURN and returns:
                pc, returns = returns[-1], returns[:-1]
            elif op == RETURN or op in _END:
                break
            elif op == _GOTO:
                pc = u32(pc + 1)
            elif op == _CALL:
                pc, returns = u32(pc + 1), returns + (pc + 5,)
            elif op in (_GOTO_IF, _CALL_IF):
                stack.append((u32(pc + 2), written, returns + (pc + 6,) if op == _CALL_IF else returns))
                pc += 6
            elif op == TRAINER_BATTLE and rom[pc - base + 1] in BATTLE_POINTERS:
                pc += 6 + 4 * BATTLE_POINTERS[rom[pc - base + 1]]
            elif op in SIGN_SCRIPT_LEN:
                pc += SIGN_SCRIPT_LEN[op]
            else:
                return False
    return True


@functools.cache
def lastingSigns(rom: bytes, bank: int, number: int) -> set:
    """The tiles of the map's sign events whose read stands (_signLasts)."""
    return {sign["tile"] for sign in tiles.mapEvents(rom, bank, number)["signs"] if _signLasts(rom, sign["script"])}


INTRO_LESS = {3, 9}  # trainerbattle_no_intro, _earlyrival: the boxes the script shows on the way are the challenge
LOAD_WORD, MESSAGE = 0x0F, 0x67  # loadword 0, text: how msgbox and its kinds put up a box; message text
MAX_CHALLENGE_STATES = 4000


@functools.cache
def challenges(rom: bytes, bank: int, number: int) -> dict:
    """Trainer id -> the words of each box that leads into its fight on this map: its trainerbattle's intro, or with
    none (the Elite Four, a rival's scene) each box its script shows on the way there. Every object, step trigger and
    map script is walked with its calls, since gym leaders run famechecker before trainerbattle."""
    base, out = tiles.ROM_BASE, defaultdict(set)
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    words = lambda at: " ".join(gen3_decode_text(rom[at - base:at - base + 1024]).split())
    events = tiles.mapEvents(rom, bank, number)
    starts = [o["script"] for o in events["objects"] if o["script"]] + [t["script"] for t in events["triggers"]]
    table = u32(tiles._header(rom, bank, number) + 8)
    while base <= table < base + len(rom) and rom[table - base]:
        row = u32(table + 1)
        if rom[table - base] not in TABLE_SCRIPTS:
            starts.append(row)
        else:  # (var, value, script) rows up to a var of 0
            while base <= row < base + len(rom) and u16(row):
                starts.append(u32(row + 4))
                row += 8
        table += 5
    for start in starts:
        seen, stack = set(), [(start, (), ())]
        stack: list[tuple[int, tuple, tuple]]
        while stack and len(seen) < MAX_CHALLENGE_STATES:
            pc, returns, said = stack.pop()
            while (base <= pc < base + len(rom) and (pc, returns, said) not in seen
                   and len(seen) < MAX_CHALLENGE_STATES):
                seen.add((pc, returns, said))
                op = rom[pc - base]
                if op == TRAINER_BATTLE:
                    kind = rom[pc - base + 1]
                    if kind not in _BATTLE_LEN:
                        break
                    out[u16(pc + 2)] |= set(said) if kind in INTRO_LESS else {words(u32(pc + 6))}
                    pc += _BATTLE_LEN[kind]
                elif op == LOAD_WORD and rom[pc - base + 1] == 0:
                    said, pc = said + (words(u32(pc + 2)),), pc + 6
                elif op == MESSAGE:
                    said, pc = said + (words(u32(pc + 1)),), pc + 5
                elif op == RETURN and returns:
                    pc, returns = returns[-1], returns[:-1]
                elif op in _END:
                    break
                elif op == _GOTO:
                    pc = u32(pc + 1)
                elif op == _CALL:
                    pc, returns = u32(pc + 1), returns + (pc + 5,)
                elif op in (_GOTO_IF, _CALL_IF):
                    stack.append((u32(pc + 2), returns + (pc + 6,) if op == _CALL_IF else returns, said))
                    pc += 6
                elif op in SCRIPT_LEN:
                    pc += SCRIPT_LEN[op]
                else:
                    break
    return dict(out)


def placements(rom: bytes, bank: int, number: int) -> list:
    """(local id, tile, when) for each setobjectxyperm in the map's load scripts: the game puts that object there
    before it appears. when holds the branches that lead to it: (flag, set) for a checkflag, (var, condition,
    value) for a compare on a saved var (holds() reads both). A compare on a var the script set before it is
    decided on the way. None when anything else decides: a special, a temporary var set elsewhere, or a var the
    load scripts themselves write after it is read, whose value on entry the save does not hold yet.
    Cerulean's policeman stands in the burgled house's door until FLAG_GOT_SS_TICKET is set, while his ROM entry
    has him beside it. Viridian's old man lies across the road north while his scene var is 0."""
    out, _, written, _ = _loadWalk(rom, bank, number)
    return [(localId, tile, None if when is None or any(len(c) == 3 and c[0] in written for c in when) else when)
            for localId, tile, when in out]


def scriptTiles(rom: bytes, bank: int, number: int) -> list:
    """(tile, block, when) for each setmetatile in the map's load scripts, in the order they run: a later one on
    the same tile wins. block is the ROM's block with the new metatile and collision, its elevation kept
    (MapGridSetMetatileIdAt). when as placements(): None when anything not read decides."""
    _, found, written, _ = _loadWalk(rom, bank, number)
    blocks = tiles.romBlocks(rom, bank, number)
    return [(tile, blocks[tile] & 0xF000 | metatile & 0x3FF | (0xC00 if solid else 0),
             None if when is None or any(len(c) == 3 and c[0] in written for c in when) else when)
            for tile, metatile, solid, when in found if tile in blocks]


def _scriptMetatiles(rom: bytes, script: int) -> dict:
    """(x, y) -> (metatile, solid) for each setmetatile with constant arguments on any path through script."""
    base, out = tiles.ROM_BASE, {}
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    queue, seen = [script], set()
    while queue and len(seen) < _MAX_SCRIPT_STEPS:
        pc = queue.pop()
        while base <= pc < base + len(rom) and pc not in seen and len(seen) < _MAX_SCRIPT_STEPS:
            seen.add(pc)
            op = rom[pc - base]
            if op == SET_METATILE and max(x := u16(pc + 1), y := u16(pc + 3), m := u16(pc + 5), c := u16(pc + 7)) < 0x4000:
                out[x, y] = m, c
            if op in _END:
                break
            if op in (_CALL, _GOTO, _GOTO_IF, _CALL_IF):
                queue.append(u32(pc + 1 + (op in (_GOTO_IF, _CALL_IF))))
                if op == _GOTO:
                    break
                pc += 5 + (op in (_GOTO_IF, _CALL_IF))
            elif op in SCRIPT_LEN:
                pc += SCRIPT_LEN[op]
            else:
                break
    return out


def holds(when, hidden: set, vars: dict) -> bool:
    """Whether every branch of a placements() when holds, with the set flags hidden and the save's vars. A var
    not read (vars empty) never holds: the person is left to live, never guessed."""
    return all((c[0] in hidden) == c[1] if len(c) == 2 else c[0] in vars and CONDITIONS[c[1]](vars[c[0]], c[2])
               for c in when)


SET_FLAG, CLEAR_FLAG, COMPARE_VARS, SPECIAL, APPLY_MOVEMENT, PLAYER = 0x29, 0x2A, 0x22, 0x25, 0x4F, 0xFF
COPY_VAR, VAR_RESULT = 0x19, 0x800D
STEPS_PLAYER = (set(range(0x08, 0x18)) | set(range(0x1D, 0x21)) | set(range(0x31, 0x45))
                | set(range(0x4E, 0x52)))  # walk, jump, slide, ride and run actions; not face or walk in place
MOVEMENT_END = 0xFE
_MAX_TRIGGER_STEPS = 4000  # every path through the script; a badge check's switch alone has 8


def turnBacks(rom: bytes, script: int, var: int, value: int, written: set | frozenset = frozenset(),
              writes: tuple | list = ()) -> list:
    """(when, local id of the first person it moves or None) for each when (holds()) under which a step-on
    trigger's script walks the player off its tile and ends with its var still at value, so it fires again: a guard
    who wants a badge, Seafoam's current. Only paths that flags and saved vars decide count, none on a var in
    written (the map's load scripts write it, so the save does not hold its value on entry yet). A trigger on a temp
    var at value 0 counts when its one load-script write (writes, _loadWalk) is a setvar to another value on a path one
    flag decides: a temp var reads 0 on entry (ClearTempFieldEventData), so the opposite of that flag is its when."""
    entry = None
    if var not in SAVED_VARS:
        ours = [(b, w) for a, b, w in writes if a == var]
        to, by = ours[0] if len(ours) == 1 else (None, None)
        if var not in TEMP_VARS or value != 0 or not to or not by or len(by) != 1 or len(by[0]) != 2:
            return []
        entry = (by[0][0], not by[0][1])
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    isPtr = lambda at: base <= at < base + len(rom)

    def steps(movement: int) -> bool:
        while isPtr(movement) and rom[movement - base] != MOVEMENT_END:
            if rom[movement - base] in STEPS_PLAYER:
                return True
            movement += 1
        return False

    # a path: pc, its whens so far, vars and flags it set (None: set to something not known), calls to return to,
    # whether it has walked the player, and the first person it moved
    todo: list[tuple] = [(script, (entry or (var, 1, value),), {var: value}, {}, (), False, None)]
    out, count = [], 0
    while todo and count < _MAX_TRIGGER_STEPS:
        pc, when, vars, flags, stack, moved, mover = todo.pop()
        test = None  # ("known", a condition's result), or ("flag", flag) or ("var", var, value) to branch on
        while isPtr(pc) and count < _MAX_TRIGGER_STEPS:
            count += 1
            op = rom[pc - base]
            if op == 0x03 and stack:  # return
                pc, stack = stack[-1], stack[:-1]
                continue
            if op in _END:
                if moved and vars.get(var) == value:
                    out.append((when, mover))
                break
            if op in (_CALL, _GOTO):
                stack += (pc + 5,) if op == _CALL else ()
                pc = u32(pc + 1)
                continue
            if op in (_GOTO_IF, _CALL_IF):
                cond, target, after = rom[pc - base + 1], u32(pc + 2), pc + 6
                into = stack + (after,) if op == _CALL_IF else stack
                if test is None or cond not in NEGATION:
                    break  # something not read decides: left to live
                if test[0] == "known":
                    pc, stack = (target, into) if test[1](cond) else (after, stack)
                    continue
                if test[0] == "flag":
                    if cond not in (0, 1):
                        break
                    taken, stays = (test[1], cond == 1), (test[1], cond != 1)
                else:
                    taken, stays = (test[1], cond, test[2]), (test[1], NEGATION[cond], test[2])
                todo.append((target, when + (taken,), vars, flags, into, moved, mover))
                pc, when = after, when + (stays,)
                test = None
                continue
            if op == tiles.TRAINER_BATTLE:
                break  # a battle on the way: whatever follows is not a turn back
            if op not in SCRIPT_LEN:
                break
            a, b = u16(pc + 1), u16(pc + 3)
            test = None
            if VAR_RESULT in vars and op not in (SET_VAR, COPY_VAR, COMPARE_VAR, COMPARE_VARS):
                vars = {**vars, VAR_RESULT: None}  # checkitem and its kind write it outside VAR_WRITES
            if op == CHECK_FLAG:
                test = ("known", lambda c, f=flags[a]: CONDITIONS[c](f, True)) if flags.get(a) is not None else (
                    None if a in flags else ("flag", a))
            elif op in (COMPARE_VAR, COMPARE_VARS):
                left = vars.get(a)
                right = b if op == COMPARE_VAR else vars.get(b)
                if left is not None and right is not None:
                    test = ("known", lambda c, x=left, y=right: CONDITIONS[c](x, y))
                elif a not in vars and a in SAVED_VARS and right is not None:
                    test = ("var", a, right)
            elif op in (SET_FLAG, CLEAR_FLAG):
                flags = {**flags, a: op == SET_FLAG}
            elif op in VAR_WRITES:
                vars = {**vars, a: b if op == SET_VAR else vars.get(b) if op == COPY_VAR else None}
            elif op == SPECIAL:  # a special may write any of a script's own vars
                vars = {k: (None if k >= 0x8000 else v) for k, v in vars.items()}
            elif op == APPLY_MOVEMENT:
                who = vars.get(a) if a >= 0x4000 else a
                if who == PLAYER and steps(u32(pc + 3)):
                    moved = True
                elif who is not None and who != PLAYER and mover is None:
                    mover = who
            pc += SCRIPT_LEN[op]
    return [(w, mover) for w, mover in dict.fromkeys(out) if not any(len(c) == 3 and c[0] in written for c in w)]


POKEMART, POKE_BALLS = 0x86, 3  # pokemart <item list>; POCKET_POKE_BALLS, an item's pocket in gItems


def martLists(rom: bytes, script: int) -> list:
    """(when, item ids) for each pokemart a path through script opens, when as holds() reads it: Two Island's clerk
    sells more as its scene var counts up. A test no flag or saved var decides (a special's result) goes both ways."""
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    isPtr = lambda at: base <= at < base + len(rom)
    todo: list[tuple] = [(script, (), ())]
    out, seen, count = [], set(), 0
    while todo and count < _MAX_TRIGGER_STEPS:
        pc, when, stack = todo.pop(0)
        test = None
        while isPtr(pc) and (pc, when, stack) not in seen and count < _MAX_TRIGGER_STEPS:
            seen.add((pc, when, stack))
            count += 1
            op = rom[pc - base]
            if op == POKEMART and isPtr(items := u32(pc + 1)):
                ids = []
                while isPtr(items) and (item := u16(items)):
                    ids.append(item)
                    items += 2
                out.append((when, tuple(ids)))
            if op == RETURN and stack:
                pc, stack = stack[-1], stack[:-1]
                continue
            if op in _END:
                break
            if op in (_CALL, _GOTO):
                stack += (pc + 5,) if op == _CALL else ()
                pc = u32(pc + 1)
                continue
            if op in (_GOTO_IF, _CALL_IF):
                cond, target, after = rom[pc - base + 1], u32(pc + 2), pc + 6
                if test and test[0] == "flag" and cond in (0, 1):
                    taken, stays = when + ((test[1], cond == 1),), when + ((test[1], cond != 1),)
                elif test and test[0] == "var" and cond in NEGATION:
                    taken, stays = when + ((test[1], cond, test[2]),), when + ((test[1], NEGATION[cond], test[2]),)
                else:
                    taken = stays = when
                todo.append((target, taken, stack + (after,) if op == _CALL_IF else stack))
                pc, when, test = after, stays, None
                continue
            if op not in SCRIPT_LEN:
                break
            a, b = u16(pc + 1), u16(pc + 3)
            test = ("flag", a) if op == CHECK_FLAG else ("var", a, b) if op == COMPARE_VAR and a in SAVED_VARS else None
            pc += SCRIPT_LEN[op]
    return list(dict.fromkeys(out))


class Ware(NamedTuple):
    item: int  # its id in gItems
    name: str
    price: int
    pocket: int  # POKE_BALLS for a ball


class Mart(NamedTuple):
    id: int  # the clerk's local id in the map's object table
    tile: tuple  # (x, y) of its place in PLACES: the counter in front of the clerk, else the clerk's own tile
    stock: list  # [Ware] in the BUY list's order


SET_DYNAMIC_WARP, CASE_VAR = 0x3F, 0x8000  # setdynamicwarp; a switch copies its var to VAR_0x8000 for its cases


def lifts(rom: bytes, bank: int, number: int) -> list:
    """(line, (bank, number), tile, when, panels) for each floor a lift on this map goes to. A panel (a sign) runs a
    script that puts the floor menu up and, under the case for each line, sets the dynamic warp the lift's doors
    lead to (pokefirered *_Elevator/scripts.inc). when holds the flags on the way, as placements(): the Rocket
    Hideout's needs the lift key. panels are the signs that run it."""
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    isPtr = lambda at: base <= at < base + len(rom)
    panels: dict[int, list] = defaultdict(list)
    for sign in tiles.mapEvents(rom, bank, number)["signs"]:
        panels[sign["script"]].append(sign["tile"])
    out = {}
    for script, at in panels.items():
        # a path: pc, its flag whens, and the case of the floor menu it is under (None before one)
        queue: list[tuple[int, tuple, int | None]] = [(script, (), None)]
        seen, steps = set(), 0
        while queue and steps < _MAX_TRIGGER_STEPS:
            pc, when, line = queue.pop()
            test = None  # a flag, or ("case", value) after a compare on the switch's var
            while isPtr(pc) and (pc, when, line) not in seen and steps < _MAX_TRIGGER_STEPS:
                seen.add((pc, when, line))
                steps += 1
                op = rom[pc - base]
                if op == SET_DYNAMIC_WARP:
                    if line is not None:
                        to = (rom[pc + 1 - base], rom[pc + 2 - base])
                        out.setdefault((line, to), (line, to, (u16(pc + 4), u16(pc + 6)), when, at))
                    pc += 8
                    continue
                if op in _END:
                    break
                if op in (_CALL, _GOTO):
                    queue.append((u32(pc + 1), when, line))
                    if op == _GOTO:
                        break
                    pc += 5
                elif op in (_GOTO_IF, _CALL_IF):
                    cond, takenWhen, takenLine = rom[pc - base + 1], when, line
                    if isinstance(test, tuple) and cond == 1:  # goto_if_eq: this case's line
                        takenLine = test[1]
                    elif isinstance(test, int) and cond in (0, 1):
                        takenWhen = when + ((test, cond == 1),)
                        if op == _GOTO_IF:  # a call_if comes back to where it was
                            when += ((test, cond != 1),)
                    queue.append((u32(pc + 2), takenWhen, takenLine))
                    pc += 6
                elif op in SCRIPT_LEN:
                    test = (u16(pc + 1) if op == CHECK_FLAG
                            else ("case", u16(pc + 3)) if op == COMPARE_VAR and u16(pc + 1) == CASE_VAR else None)
                    pc += SCRIPT_LEN[op]
                    continue
                else:
                    break
                test = None
    return sorted(out.values())


# pokefirered include/constants/seagallop.h, in id order: the ids a sailor's script sets in VAR_0x8004 and VAR_0x8006
SEAGALLOP_MAPS = ("VermilionCity", "OneIsland_Harbor", "TwoIsland_Harbor", "ThreeIsland_Harbor", "FourIsland_Harbor",
                  "FiveIsland_Harbor", "SixIsland_Harbor", "SevenIsland_Harbor", "CinnabarIsland", "NavelRock_Harbor",
                  "BirthIsland_Harbor")
FERRY_FROM, FERRY_TO = 0x8004, 0x8006
TICKET_SHIPS = (9, 10)  # Navel Rock and Birth Island: an event ticket's item opens them, which no flag says (out)


def sailings(rom: bytes, names: dict) -> dict:
    """seagallop id -> ((bank, number), (x, y)) of where the ferry lands, read from the game's sSeag table
    (src/seagallop.c: group, number, x, y for each id), found by the maps it lists in id order."""
    byName = {name.split("-", 2)[2]: at for at, name in names.items()}
    ids = [byName[name] for name in SEAGALLOP_MAPS]
    found = re.search(b"".join(re.escape(bytes(at)) + b".." for at in ids), rom, re.DOTALL)
    if found is None:
        return {}
    return {i: (at, (rom[found.start() + 4 * i + 2], rom[found.start() + 4 * i + 3])) for i, at in enumerate(ids)}


def ferries(rom: bytes, bank: int, number: int, home: set) -> list:
    """(sailor's tile, seagallop id it sails to, when) for each harbor a person on this map sails to. A sailor's
    script sets where it starts in VAR_0x8004 (one of home, the ids of this map's harbors: other scripts use the
    var too) and, under each menu line it offers, where it goes in VAR_0x8006 (pokefirered
    data/scripts/seagallop.inc). when holds the flags and saved vars on the way (holds()): the Rainbow Pass's
    scene var decides which menu a sailor puts up."""
    base = tiles.ROM_BASE
    u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
    u32 = lambda at: int.from_bytes(rom[at - base:at - base + 4], "little")
    isPtr = lambda at: base <= at < base + len(rom)
    out: dict[tuple, None] = {}
    for obj in tiles.mapEvents(rom, bank, number)["objects"]:
        # a path: pc, its whens, and where the ferry starts (None before the script says)
        queue: list[tuple[int, tuple, int | None]] = [(obj["script"], (), None)] if obj["script"] else []
        seen, steps = set(), 0
        while queue and steps < _MAX_TRIGGER_STEPS:
            pc, when, origin = queue.pop()
            test = None
            while isPtr(pc) and (pc, when, origin) not in seen and steps < _MAX_TRIGGER_STEPS:
                seen.add((pc, when, origin))
                steps += 1
                op = rom[pc - base]
                if op == SET_VAR and u16(pc + 1) == FERRY_FROM:
                    origin = u16(pc + 3)
                elif (op == SET_VAR and u16(pc + 1) == FERRY_TO and origin in home and u16(pc + 3) != origin
                      and u16(pc + 3) not in TICKET_SHIPS):
                    out[obj["tile"], u16(pc + 3), when] = None
                if op in _END:
                    break
                if op in (_CALL, _GOTO):
                    queue.append((u32(pc + 1), when, origin))
                    if op == _GOTO:
                        break
                    pc += 5
                elif op in (_GOTO_IF, _CALL_IF):
                    cond, target, after = rom[pc - base + 1], u32(pc + 2), pc + 6
                    taken = stays = when
                    if test and test[0] == "flag" and cond in (0, 1):
                        taken = when + ((test[1], cond == 1),)
                        stays = when + ((test[1], cond != 1),) if op == _GOTO_IF else when  # a call_if comes back
                    elif test and test[0] == "var" and cond in NEGATION:
                        taken = when + ((test[1], cond, test[2]),)
                        stays = when + ((test[1], NEGATION[cond], test[2]),) if op == _GOTO_IF else when
                    queue.append((target, taken, origin))
                    pc, when = after, stays
                elif op in SCRIPT_LEN:
                    a, b = u16(pc + 1), u16(pc + 3)
                    test = ("flag", a) if op == CHECK_FLAG else ("var", a, b) if op == COMPARE_VAR and a in SAVED_VARS else None
                    pc += SCRIPT_LEN[op]
                    continue
                else:
                    break
                test = None
    return list(out)


def defaultNames(rom: bytes) -> dict:
    """(bank, number) -> planner name like "3-19-Route1", from pokefirered's data/maps/map_groups.json."""
    groups = json.loads((Path(__file__).with_name("mapnames.json")).read_text())
    return {(b, n): f"{b}-{n}-{groups[b][n]}" for b, n in tiles.allMaps(rom)}


class RomMaps:
    """Every map's grid, objects, items and connections, read once from the ROM at romPath."""

    def __init__(self, romPath: str):
        data = romLoad(romPath)
        self.trainers = TrainerRom(data)
        self.rom = data
        self.names = defaultNames(self.rom)
        self.species = RomReader(data)
        self.flagged = []  # (hide flag, map, grid tile, ground, painted, place tile): see show()
        self.walls = []  # (map, grid tile, ground, label): each object painted as a wall, for blockers()
        self.guards = []  # (when, map, grid tile, ground): a person placements() stands there
        self.still = []  # (hide flag, map, grid tile, ground): an unnamed person who never moves
        self.homes = []  # (whens, hide flag, map, ROM tile, ground): a guard's own tile while no when holds
        self.moves = []  # (when, hide flag, map, ROM tile, ground, new tile, its ground, painted)
        self.triggers = []  # (whens, map, grid tile, ground): a step-on trigger that turns the player back
        self.scripted = []  # (when, (bank, number), tile, block): a load script's setmetatile, see show()
        self.undecided = defaultdict(set)  # (bank, number) -> tiles a load script sets on something not read
        self.kept = {}  # (bank, number) -> {tile: block}: the undecided tiles as the live map last had them, see show()
        self.fixed = set()  # (map, x, y) the grid paints other than its ROM tile (an object, a warp)
        self.warpTiles = set()  # (map, x, y) of each warp _map paints by its behaviour: show() paints it the same way
        # (map, tile) -> [(behaviour, crossing)] of each warp a load script changes: show() keeps a crossing in
        # planner.connections only while the tile's shown block has the behaviour it was built from
        self.warpCrossings = defaultdict(list)
        self.landings = set()  # (map, x, y) a warp leaves the player on, a wall in the grid or not (a ladder)
        # map -> (local id, ROM tile, hide flag, ground, flag its fall through a hole clears) of each pushable boulder
        self.boulders = defaultdict(list)
        self.switches = defaultdict(dict)  # map -> {floor switch tile: {tile: block} its script sets}
        self.holes = defaultdict(set)  # map -> tiles a boulder falls through
        self.switchTiles = set()  # (map, x, y) a floor switch opens: planned through with Strength while shut
        self.clerks = defaultdict(list)  # map -> [(local id, place tile, martLists())] of each clerk: see marts()
        self.maps = {name: (b, n) for (b, n), name in self.names.items()}
        self.sailings = sailings(self.rom, self.names)  # seagallop id -> (map, tile) the ferry lands on
        self.tileData = {name: self._map(b, n, name) for (b, n), name in self.names.items()}
        self.connections = {name: self._connections(b, n) for (b, n), name in self.names.items()}
        self.lifts = [c for conns in self.connections.values() for c in conns if c["type"] == "lift"]
        self.ferries = [c for conns in self.connections.values() for c in conns if c["type"] == "ferry"]
        self.landings |= {(c["toMap"], *c["toTile"]) for c in self.lifts + self.ferries}
        self.lastFlag = max(f for f, *_ in self.flagged + self.still
                            + [c for when, *_ in self.guards + self.moves + self.scripted for c in when if len(c) == 2]
                            + [c for whens, *_ in self.triggers for when in whens for c in when if len(c) == 2]
                            + [c for lift in self.lifts for c in lift["when"]]
                            + [c for ferry in self.ferries for c in ferry["when"] if len(c) == 2]
                            + [c for clerks in self.clerks.values() for *_, lists in clerks for when, _ in lists
                               for c in when if len(c) == 2])

    def _size(self, bank, number):
        layout = tiles._layout(self.rom, bank, number)
        return max(x for x, _ in layout) + 1, max(y for _, y in layout) + 1

    def _revealFlag(self, bank, number, localId) -> int:
        """The flag a boulder clears when it falls through a hole, showing its twin on the floor below: kept in
        its template's trainer type field (pokefirered GetBoulderRevealFlagByLocalIdAndMap)."""
        events = int.from_bytes(self.rom[tiles._header(self.rom, bank, number) + 4 - tiles.ROM_BASE:][:4], "little")
        count, objs = self.rom[events - tiles.ROM_BASE], int.from_bytes(self.rom[events + 4 - tiles.ROM_BASE:][:4], "little")
        for at in range(objs - tiles.ROM_BASE, objs - tiles.ROM_BASE + 24 * count, 24):
            if self.rom[at] == localId:
                return int.from_bytes(self.rom[at + 12:at + 14], "little")
        return 0

    def _itemName(self, item: int) -> str:
        return _decode(self.rom, ITEMS + ITEM_SIZE * item - tiles.ROM_BASE, 14) or f"item {item}"

    def ware(self, item: int) -> Ware:
        at = ITEMS + ITEM_SIZE * item - tiles.ROM_BASE
        return Ware(item, self._itemName(item), int.from_bytes(self.rom[at + 16:at + 18], "little"), self.rom[at + 26])

    def marts(self, name: str, hidden: set, vars: dict) -> list:
        """[Mart] for each clerk on the map who sells now, with the set flags hidden and the save's vars (holds()).
        Viridian's clerk sells only once he has handed over the parcel."""
        out = []
        for localId, tile, lists in self.clerks.get(name, []):
            stock = next((ids for when, ids in lists if holds(when, hidden, vars)), None)
            if stock is not None:
                out.append(Mart(localId, tile, [self.ware(item) for item in stock]))
        return out

    def _giftName(self, script: int) -> str:
        """The Pokemon or item a ball's script shows, gives or fights first, its vars set on the way; "" if none.

        Walks branches breadth-first like TrainerRom.battlesInScript: the lab's ball sets the species in a var
        and shows it in a branch.
        """
        rom, base = self.rom, tiles.ROM_BASE
        u16 = lambda at: int.from_bytes(rom[at - base:at - base + 2], "little")
        isPtr = lambda at: base <= at < base + len(rom)
        seen, queue, vars_, steps = set(), [script], {}, 0
        while queue and steps < _MAX_SCRIPT_STEPS:
            pc = queue.pop(0)
            while isPtr(pc) and pc not in seen and steps < _MAX_SCRIPT_STEPS:
                seen.add(pc)
                steps += 1
                op = rom[pc - base]
                if op == SET_VAR:
                    vars_[u16(pc + 1)] = u16(pc + 3)
                elif op == FIND_ITEM[0] and u16(pc + 1) == GIVE_ITEM_VAR:
                    return self._itemName(u16(pc + 3))
                elif op in (SHOW_MON, GIVE_MON, WILD_BATTLE):
                    species = u16(pc + 1)
                    species = vars_.get(species, 0) if species >= 0x4000 else species
                    if species:
                        return self.species.speciesName(species)
                if op in _END:
                    break
                if op in (_CALL, _GOTO, _GOTO_IF, _CALL_IF):
                    target = int.from_bytes(rom[pc - base + 1 + (op >= _GOTO_IF):][:4], "little")
                    if isPtr(target):
                        queue.append(target)
                    if op == _GOTO:
                        break
                    pc += 5 + (op >= _GOTO_IF)
                elif op in SCRIPT_LEN:
                    pc += SCRIPT_LEN[op]
                else:
                    break
        return ""

    def _behaviour(self, bank, number, block) -> int:
        return tiles.attrOf(self.rom, bank, number, block & 0x3FF) & 0x1FF

    def _warpBehaviours(self, bank, number, tile) -> list:
        """The warp behaviours a warp event's tile has, in the ROM or under any of its load script's blocks."""
        blocks = [tiles.romBlocks(self.rom, bank, number)[tile]]
        blocks += [block for _, at, t, block in self.scripted if at == (bank, number) and t == tile]
        return [b for b in dict.fromkeys(self._behaviour(bank, number, block) for block in blocks) if _isWarp(b)]

    def _typeOf(self, bank, number, block) -> int:
        """The planner's tile type for a layout block on this map."""
        return _tileType((block >> 10) & 3, tiles.attrOf(self.rom, bank, number, block & 0x3FF))

    def _blockedSteps(self, bank, number) -> list:
        """The steps the game refuses between open tiles, from the rule the "hit ..." words use, so the two agree,
        the ways a current does not let a surfer steer, and Surf starts onto fast water."""
        layout = tiles.layoutNow(self.rom, bank, number)
        steps = {*tiles.refusedSteps(self.rom, bank, number), *tiles.currentSteps(self.rom, bank, number),
                 *tiles.fastWaterSteps(self.rom, bank, number)}
        return [[x, y, way] for x, y, way in sorted(steps)
                if not layout[x, y][0] and not layout.get((x + tiles.STEP[way][0], y + tiles.STEP[way][1]), (1,))[0]]

    def _forced(self, bank, number) -> list:
        """[x, y, what] for each tile that moves the player by itself or stops a spin: the planner slides over them."""
        return [[x, y, what] for (x, y), what in sorted(tiles.forcedTiles(self.rom, bank, number).items())]

    def _map(self, bank, number, name) -> dict:
        w, h = self._size(bank, number)
        grid = [[pf.UNKNOWN] * w for _ in range(h)]
        for x, y, collision, attr in tiles.romAttrs(self.rom, bank, number):
            grid[y][x] = _tileType(collision, attr)
        romGrid = [row[:] for row in grid]
        found = scriptTiles(self.rom, bank, number)
        self.scripted += [(when, (bank, number), tile, block) for tile, block, when in found if when is not None]
        self.undecided[bank, number] |= {tile for tile, _, when in found if when is None}
        layout = tiles._layout(self.rom, bank, number)
        for i, warp in enumerate(tiles.mapEvents(self.rom, bank, number)["warps"]):
            x, y = warp["tile"]
            if land := self._landing(bank, number, i):  # any warp into this map naming warp i leaves the player here
                self.landings |= {(name, *land), (name, *self._walkedOn((bank, number), land))}
            if (kind := _warpType(layout[(x, y)][1])) is not None:
                grid[y][x] = kind
                self.warpTiles.add((name, x, y))
            elif self._warpBehaviours(bank, number, (x, y)):  # opened by a script: a wall until show() opens it
                self.warpTiles.add((name, x, y))
            if layout[(x, y)][1] == HOLE:
                self.holes[name].add((x, y))
        data = {"mapName": name, "widthTiles": w, "heightTiles": h, "tiles": grid,
                "blockedSteps": self._blockedSteps(bank, number), "forced": self._forced(bank, number),
                "items": {}, "balls": {}, "objects": {}, "objectCategories": {}, "objectTrainers": {}}

        def put(tile, label, category, ids=()):
            key = f"{tile[1]},{tile[0]}"  # upstream keys these "row,col"
            data["objects"][key], data["objectCategories"][key] = label, category
            if ids:
                data["objectTrainers"][key] = list(ids)

        standing, painted, floor = {}, {}, [row[:] for row in grid]
        for (x, y), (_, behaviour) in layout.items():
            if behaviour == PC:
                put((x, y), "PC", "pc")
        for obj in tiles.mapEvents(self.rom, bank, number)["objects"]:
            x, y = obj["tile"]
            if not (0 <= x < w and 0 <= y < h):
                continue
            script = obj["script"]
            code = self.rom[script - tiles.ROM_BASE:script - tiles.ROM_BASE + 5] if script else b""
            ground = grid[y][x]
            item = ""
            if obj["graphics"] == ITEM_BALL:
                item = (self._itemName(int.from_bytes(code[3:5], "little")) if code[:3] == FIND_ITEM
                        else self._giftName(script) if script else "")
            if item:
                grid[y][x] = pf.ITEM
                data["items"][f"{y},{x}"] = item
                if code[:3] == FIND_ITEM:  # a gift's A starts its own script (a starter's question, a battle)
                    data["balls"][f"{y},{x}"] = ground
                painted[obj["id"]] = obj, ground, None
                if obj["flag"]:
                    self.flagged.append((obj["flag"], name, (x, y), ground, pf.ITEM, (x, y)))
                continue
            if obj["graphics"] in OBSTACLES or obj["graphics"] in THINGS:
                # objects in Gen 3, not tiles: the layout shows ground. Things never walk, so they are walls
                # here: seen only live, Mt Moon's fossils turned heal back and forth as they came on screen.
                grid[y][x] = OBSTACLES.get(obj["graphics"], pf.BLOCKED)
                label = SPRITES["things"].get(str(obj["graphics"])) or SPRITES["people"][str(obj["graphics"])]
                self.walls.append((name, (x, y), ground, label))
                painted[obj["id"]] = obj, ground, label
                if obj["graphics"] == BOULDER:
                    self.boulders[name].append((obj["id"], (x, y), obj["flag"], ground,
                                                self._revealFlag(bank, number, obj["id"])))
                if obj["flag"]:
                    self.flagged.append((obj["flag"], name, (x, y), ground, grid[y][x], None))
                continue
            if script and (lists := martLists(self.rom, script)):
                self.clerks[name].append((obj["id"], self._across(layout, (x, y)), lists))
            ids = list(dict.fromkeys(t for t, _ in self.trainers.battlesInScript(script))) if script else []
            if ids:
                _, className = self.trainers.trainerClass(ids[0])
                label, category = f"{className} {self.trainers.trainerName(ids[0])}".strip(), "trainer"
            elif obj["graphics"] in PEOPLE:
                label, category = PEOPLE[obj["graphics"]]
            else:
                if obj["movement"] in STANDING:
                    standing[obj["id"]] = obj
                continue  # unnamed people are routed round live (Navigator.occupied), not planned to
            if grid[y][x] != pf.WARP:  # one on a warp tile is a scripted visitor, routed round live
                grid[y][x] = pf.PERSISTENT_OBJECT
            put(self._across(layout, (x, y)), label, category, ids)
            painted[obj["id"]] = obj, ground, None
            if obj["flag"]:
                self.flagged.append((obj["flag"], name, (x, y), ground, grid[y][x], self._across(layout, (x, y))))
        # Painted only by show(): a guard on a doorstep painted now would drop the door from _connections for good.
        placed = dict.fromkeys(placements(self.rom, bank, number))
        for localId, (x, y), when in placed:
            if localId in painted and when is not None and 0 <= x < w and 0 <= y < h:
                # Grid only: the place an item or person is gone to still names the ROM tile. Tanoby Key's
                # boulders are the one case in the ROM (2026-10-25), and they are no place.
                obj, ground, label = painted[localId]
                (ox, oy), flag = obj["tile"], obj["flag"]
                self.moves.append((when, flag, name, (ox, oy), ground, (x, y), floor[y][x], grid[oy][ox]))
                if label:
                    self.walls.append((name, (x, y), floor[y][x], label))
                continue
            obj = standing.get(localId)
            if obj is None or when is None or not (0 <= x < w and 0 <= y < h):
                continue
            when += ((obj["flag"], False),) if obj["flag"] else ()
            self.guards.append((when, name, (x, y), grid[y][x]))
            self.walls.append((name, (x, y), grid[y][x], SPRITES["people"].get(str(obj["graphics"]), "someone")))
        # Someone who never moves never gets out of the way: planned through, goto stopped on him with "wait for
        # them to move" (Cerulean). One a load script moves stands at his ROM tile while none of its whens holds
        # (Viridian's old man once his scene var is 2), and is left to live where anything else decides.
        moved = defaultdict(list)
        for localId, _, when in placed:
            moved[localId].append(when)
        for obj in standing.values():
            x, y = obj["tile"]
            whens = moved.get(obj["id"], [])
            if None in whens or grid[y][x] not in (pf.WALKABLE, pf.TALL_GRASS):
                continue
            if whens:
                self.homes.append((tuple(whens), obj["flag"], name, (x, y), grid[y][x]))
            else:
                self.still.append((obj["flag"], name, (x, y), grid[y][x]))
            self.walls.append((name, (x, y), grid[y][x], SPRITES["people"].get(str(obj["graphics"]), "someone")))
        # A guard who wants a badge walks the player back off his step: planned across, the walk was undone and
        # the same goto could be tried again. Route 23's badge checks, Pewter's gym guide, Seafoam's current.
        events, (*_, written, writes) = tiles.mapEvents(self.rom, bank, number), _loadWalk(self.rom, bank, number)
        objs, spots, movers = {o["id"]: o for o in events["objects"]}, defaultdict(list), {}
        blocks = tiles.romBlocks(self.rom, bank, number)
        for trigger in events["triggers"]:
            x, y = trigger["tile"]
            if layout.get((x, y), (0, 0))[1] == SWITCH:  # run by a boulder landing on it, whatever its var says
                sets = _scriptMetatiles(self.rom, trigger["script"])
                self.switches[name][x, y] = {t: blocks[t] & 0xF000 | m & 0x3FF | (0xC00 if c else 0)
                                             for t, (m, c) in sets.items() if t in blocks}
                self.switchTiles |= {(name, *t) for t in self.switches[name][x, y]}
                continue
            if not (0 <= x < w and 0 <= y < h) or grid[y][x] == pf.BLOCKED:
                continue
            for when, mover in turnBacks(self.rom, trigger["script"], trigger["var"], trigger["value"], written, writes):
                spots[x, y].append(when)
                movers.setdefault((x, y), mover)
        for (x, y), whens in spots.items():
            obj = objs.get(movers[x, y])
            who = obj and SPRITES["people"].get(str(obj["graphics"]))
            self.triggers.append((tuple(whens), name, (x, y), grid[y][x]))
            self.walls.append((name, (x, y), grid[y][x], f"{who} who turns you back" if who else "a spot that turns you back"))
        self.fixed |= {(name, x, y) for y in range(h) for x in range(w) if grid[y][x] != romGrid[y][x]}
        return data

    def _kindOf(self, name, x, y, block) -> int:
        """The planner's type show() paints for a changed tile's block."""
        if (name, x, y) in self.warpTiles:
            # a warp a script turned into floor no longer fires: the Game Corner's stairs before the poster
            behaviour = self._behaviour(*self.maps[name], block)
            kind = _warpType(behaviour)
            if kind is None:
                kind = self._typeOf(*self.maps[name], block) if behaviour == DOOR else pf.BLOCKED
            return kind
        kind = self._typeOf(*self.maps[name], block)
        # shut by a floor switch: the walk pushes a boulder onto it on the way (boulders.route)
        return pf.STRENGTH_BOULDER if kind == pf.BLOCKED and (name, x, y) in self.switchTiles else kind

    def _drawnShut(self, planner) -> list:
        """(map, grid tile, ground, label) for each tile the game has made solid where the ROM has it open
        (tiles.changed: load scripts and the live map), as the planner has it now. ground: its ROM block's type."""
        out = []
        for name, at in self.maps.items():
            rom = tiles.romBlocks(self.rom, *at)
            for (x, y), block in tiles.changed(*at):
                if not block & 0xC00 or rom[x, y] & 0xC00 or ((name, x, y) in self.fixed and (name, x, y) not in self.warpTiles):
                    continue
                ground = self._kindOf(name, x, y, rom[x, y])
                if planner.tileData[name]["tiles"][y][x] != ground:
                    out.append((name, (x, y), ground, tiles.drawnWord(self.rom, *at, block) or "something solid"))
        return out

    def show(self, planner, hidden: set, vars: dict | None = None, live: tuple | None = None,
             dynamic: tuple | None = None):
        """Put planner's grids, items and people in step with the game's set flags, hidden, and its vars: an object whose hide flag
        is set (an item ball picked up, a Snorlax gone) is ground, and one whose flag is clear again (after a Load) is
        back. A guard (placements()) is a wall while his flags and vars say he stands there, and at his ROM tile while
        they say he stands at none of his placements. A still person is a wall until his hide flag is set (flag 0:
        he has none). An object a load script moves while its flags say so
        stands at its new tile then and at its ROM tile otherwise. A step-on trigger that turns the player back
        (turnBacks()) is a wall while any of its whens holds, whatever else stands there.

        Tiles a load script changes (scriptTiles()) are as it leaves them while their whens hold. live, ((bank,
        number), {tile: block}) from tiles.readLive, is the map the player is on: it replaces that map's scripted
        tiles, since it also holds what a script changed mid-map or the game's C code. The rest paints over them.
        A tile a load script sets on something not read keeps, from other maps, the block the live map last had
        there (kept), until the player is back or a Load (loaded()): else a plan walks to it again after each exit.

        dynamic, the (bank, number) in the save's dynamic warp: a lift the player stands in leads there whatever its
        panel refuses, since walking in set it to the floor they came from (SetupWarp). Only from inside: a stale
        one is no way into a lift whose key is missing."""
        vars = vars or {}
        if live and self.undecided.get(live[0]):
            self.kept[live[0]] = {tile: live[1][tile] for tile in self.undecided[live[0]] if tile in live[1]}
        shown = (hidden, vars, live and (live[0], frozenset(live[1].items())), dynamic,
                 frozenset((at, frozenset(blocks.items())) for at, blocks in self.kept.items()))
        if getattr(planner, "_romShown", None) == shown:
            return
        if not hasattr(planner, "_romIndex"):
            planner._romIndex = dict(planner.itemIndex), dict(planner.objectIndex)
        changes: dict[tuple[int, int], dict] = defaultdict(dict)
        for when, at, tile, block in self.scripted:  # in the order the scripts run: a later one wins
            if holds(when, hidden, vars):
                changes[at][tile] = block
        for at, blocks in self.kept.items():
            changes[at].update(blocks)
        if live:
            changes[live[0]] = live[1]
        tiles.setChanged(changes)
        blocks = {(self.names[at], tile): block for at, tiles_ in changes.items() for tile, block in tiles_.items()}
        floor = {(name, tile): self._typeOf(*self.maps[name], block) for (name, tile), block in blocks.items()}
        was = getattr(planner, "_romChanged", set())
        for name, (x, y) in floor.keys() | was:
            if (name, x, y) in self.warpTiles or (name, x, y) not in self.fixed:
                planner.tileData[name]["tiles"][y][x] = self._kindOf(name, x, y, blocks.get(
                    (name, (x, y)), tiles.romBlocks(self.rom, *self.maps[name])[x, y]))
        for name in {name for name, _ in floor.keys() | was}:
            planner.tileData[name]["blockedSteps"] = self._blockedSteps(*self.maps[name])
            planner.tileData[name]["forced"] = self._forced(*self.maps[name])
        planner._romChanged = set(floor)
        shut = frozenset(id(crossing) for (name, tile), built in self.warpCrossings.items() for behaviour, crossing in built
                         if behaviour != self._behaviour(*self.maps[name], blocks.get(
                             (name, tile), tiles.romBlocks(self.rom, *self.maps[name])[tile])))
        if getattr(planner, "_warpsShut", None) != shut:
            # a copy: RomMaps keeps every crossing, so a warp shut now can open again
            planner.connections = {name: [c for c in conns if id(c) not in shut] for name, conns in self.connections.items()}
            planner.mapGraph.clear()
            planner._buildMapGraph()
            planner._warpsShut = shut

        def on(name, tile, ground):
            """ground, or the changed tile's type when the game has changed the tile under it."""
            return floor.get((name, tile), ground)

        gone = set()
        for _, name, (x, y), ground in self.triggers:  # first, so what else stands there paints over it
            planner.tileData[name]["tiles"][y][x] = on(name, (x, y), ground)
        for flag, name, (x, y), ground, painted, place in self.flagged:
            ground = on(name, (x, y), ground)
            planner.tileData[name]["tiles"][y][x] = ground if flag in hidden else painted
            if flag in hidden and place:
                gone.add((name, *place))
        for whens, flag, name, (x, y), ground in self.homes:  # before guards: one may stand where another lived
            # a when on a var not read is not known false: he is left to live
            known = all(c[0] in vars for w in whens for c in w if len(c) == 3)
            home = known and not (flag and flag in hidden) and not any(holds(w, hidden, vars) for w in whens)
            planner.tileData[name]["tiles"][y][x] = pf.BLOCKED if home else on(name, (x, y), ground)
        for when, name, (x, y), ground in self.guards:
            planner.tileData[name]["tiles"][y][x] = pf.BLOCKED if holds(when, hidden, vars) else on(name, (x, y), ground)
        for flag, name, (x, y), ground in self.still:
            planner.tileData[name]["tiles"][y][x] = on(name, (x, y), ground) if flag and flag in hidden else pf.BLOCKED
        news = []
        for when, flag, name, (x, y), ground, new, newGround, painted in self.moves:
            moved, out = holds(when, hidden, vars), flag and flag in hidden
            planner.tileData[name]["tiles"][y][x] = on(name, (x, y), ground) if moved or out else painted
            news.append((name, new, painted if moved and not out else on(name, new, newGround)))
        for name, (x, y), tile in news:  # after every ROM tile, so one object's new tile beats another's old one
            planner.tileData[name]["tiles"][y][x] = tile
        for whens, name, (x, y), _ in self.triggers:
            if any(holds(when, hidden, vars) for when in whens):
                planner.tileData[name]["tiles"][y][x] = pf.BLOCKED
        items, objects = planner._romIndex
        planner.itemIndex = defaultdict(list, {k: [e for e in v if e not in gone] for k, v in items.items()})
        planner.objectIndex = defaultdict(list, {k: [e for e in v if e[:3] not in gone] for k, v in objects.items()})
        inside = {id(c) for c in self.connections.get(self.names.get(live[0] if live else None), [])}
        for lift in self.lifts:  # a floor its panel refuses until a flag (the lift key) is not on the way
            came = id(lift) in inside and dynamic == self.maps[lift["toMap"]]
            lift["shut"] = not (came or holds(lift["when"], hidden, vars))
        for ferry in self.ferries:  # the menu a sailor puts up follows the scene vars
            ferry["shut"] = not holds(ferry["when"], hidden, vars)
        planner._romShown = shown
        planner._reachCache.clear()  # reach was flooded on the old grids

    def loaded(self):
        """A state was loaded: what the live map showed was in another game, so show() goes back to the ROM's blocks."""
        self.kept.clear()

    def puzzle(self, planner, name) -> boulders.Puzzle:
        """The map's Strength puzzle as planner shows it now: its boulders lifted to their ground, and each floor
        switch's tiles as its script leaves them, those still shut listed under the switch."""
        at, grid = self.maps[name], [row[:] for row in planner.tileData[name]["tiles"]]
        for _, (x, y), _, ground, _ in self.boulders[name]:
            if grid[y][x] == pf.STRENGTH_BOULDER:
                grid[y][x] = ground
        changes, shut = dict(tiles.changed(*at)), {}
        for switch, sets in self.switches[name].items():
            if closed := frozenset(t for t in sets if grid[t[1]][t[0]] in (pf.BLOCKED, pf.STRENGTH_BOULDER)):
                shut[switch] = closed
            for (x, y), block in sets.items():
                grid[y][x], changes[x, y] = self._typeOf(*at, block), block
        refused = frozenset(tiles._refused(self.rom, *at, frozenset(changes.items())))
        return boulders.Puzzle(tuple(map(tuple, grid)), refused, tuple(shut.items()), frozenset(self.holes[name]))

    def blockers(self, planner, fromMap, fromTile, toMap, toTile, **kwargs) -> list:
        """(map, tile, label) of each object wall, or tile the game made solid (_drawnShut), standing on a way to
        toTile when only those shut it: the plan is made again with every object wall that stands now (not hidden
        by show()) lifted to its ground, and if that finds no way, with the drawn tiles lifted too. [] when neither
        plan finds a way. Mt Moon B2F's fossils shut the way north, and a model told only "no route found" wrote
        that the path was blocked and gave up. Rocket Hideout B4F's barrier, drawn by its load script, was never
        named, and the model looked for another door. Drawn tiles that touch, under one label, are one thing."""
        walls = [(name, (x, y), ground, label) for name, (x, y), ground, label in self.walls
                 if planner.tileData[name]["tiles"][y][x] != ground]
        drawn = self._drawnShut(planner)
        for lifted in (walls, walls + drawn):
            painted = {(name, x, y): planner.tileData[name]["tiles"][y][x] for name, (x, y), _, _ in lifted}
            try:
                for name, (x, y), ground, _ in lifted:
                    planner.tileData[name]["tiles"][y][x] = ground
                planner._reachCache.clear()
                plan = planner.planToTile(fromMap, fromTile, toMap, toTile, **kwargs)
            finally:
                for (name, x, y), tile in painted.items():
                    planner.tileData[name]["tiles"][y][x] = tile
                planner._reachCache.clear()
            if plan["found"]:
                labels = {(name, *tile): label for name, tile, _, label in lifted}
                shapes = {(name, *tile) for name, tile, _, _ in drawn}
                out = []
                for m, x, y in dict.fromkeys(plan["path"]):
                    label = labels.get((m, x, y))
                    if label and not ((m, x, y) in shapes and any(
                            (n, *t) in shapes and n == m and said == label and abs(t[0] - x) + abs(t[1] - y) == 1
                            for n, t, said in out)):
                        out.append((m, (x, y), label))
                return out
        return []

    @staticmethod
    def _across(layout, tile):
        """Where to talk to someone from: the counter in front of them if they stand behind one, else their tile."""
        x, y = tile
        for dx, dy in TOWARD:
            ahead, beyond = layout.get((x + dx, y + dy)), layout.get((x + 2 * dx, y + 2 * dy))
            if ahead and ahead[1] == COUNTER and beyond and not beyond[0]:
                return x + dx, y + dy
        return tile

    def _landing(self, bank, number, warpId):
        """The RAM tile a warp into this map names, which _walkedOn may leave at once."""
        warps = tiles.mapEvents(self.rom, bank, number)["warps"]
        return tuple(warps[warpId]["tile"]) if warpId < len(warps) else None

    def _walkedOn(self, to, landing):
        """Where the player stands once a warp onto `landing` ends: a door walks them out a tile south, and a cave
        door does whichever way the warp was pressed (GetAdjustedInitialDirection), unless that tile is shut. Aimed
        at the door itself, a walk stepped back through it."""
        layout = tiles._layout(self.rom, *to)
        x, y = landing
        if layout[x, y][1] == DOOR or layout[x, y][1] == CAVE_DOOR and layout.get((x, y + 1), (1, 0))[0] == 0:
            return x, y + 1
        return landing

    def firesOnStep(self, name, tile) -> bool:
        """Whether a step onto this tile fires a warp: the map changes only after the step has ended."""
        return (name, *tile) in self.warpTiles and any(
            b == DOOR or b in STEP_ON for b in self._warpBehaviours(*self.maps[name], tile))

    @staticmethod
    def _beside(grid, at):
        """Each walkable tile next to at: where a person stands to talk to what is on it."""
        return [(at[0] + dx, at[1] + dy) for dx, dy in TOWARD
                if 0 <= at[1] + dy < len(grid) and 0 <= at[0] + dx < len(grid[0])
                and grid[at[1] + dy][at[0] + dx] in pf.WALKABLE_TYPES]

    def _connections(self, bank, number) -> list:
        """Warps and edges as upstream's connections. fromTile is where the walk ends; "press" is the
        direction that then crosses (the navigator otherwise guesses it, see Navigator._enterWarp)."""
        name, rom = self.names[bank, number], tiles.romBlocks(self.rom, bank, number)
        grid = self.tileData[name]["tiles"]
        # a doorstep a load script opens leads somewhere once it does; show() keeps it shut until then
        opened = {tile for _, at, tile, block in self.scripted
                  if at == (bank, number) and self._typeOf(bank, number, block) in pf.WALKABLE_TYPES}
        # and one an object stands on (Mt Ember's grunts, a boulder) once it goes; show() paints it while it stands
        opened |= {(x, y) for n, x, y in self.fixed - self.warpTiles
                   if n == name and self._typeOf(bank, number, rom[x, y]) in pf.WALKABLE_TYPES}
        out = []
        for direction, to, ours, theirs, width in tiles.romSeams(self.rom, bank, number):
            if to in self.names:
                out.append({"type": "edge", "direction": direction, "toMap": self.names[to], "width": width,
                            "fromTile": list(ours), "toTile": list(theirs)})
        rides = lifts(self.rom, bank, number)
        home = {i for i, (at, _) in self.sailings.items() if at == (bank, number)}
        sails = ferries(self.rom, bank, number, home) if home else []
        for warp in tiles.mapEvents(self.rom, bank, number)["warps"]:
            (x, y), (toBank, toNumber) = warp["tile"], warp["toMap"]
            if toNumber == DYNAMIC:
                # a lift's doors lead to the floor its panel set; other dynamic warps lead to the link rooms only
                targets = [(to, tile, {"type": "lift", "line": line, "panels": [list(p) for p in panels], "when": when})
                           for line, to, tile, when, panels in rides]
            else:
                targets = [((toBank, toNumber), self._landing(toBank, toNumber, warp["warpId"]), {})]
            scripted = any(at == (bank, number) and tile == (x, y) for _, at, tile, _ in self.scripted)
            for behaviour in self._warpBehaviours(bank, number, (x, y)):
                if behaviour == DOOR:
                    starts = [((x, y + 1), "Up")]
                elif behaviour in PRESS_ON:
                    starts = [((x, y), PRESS_ON[behaviour])]
                else:
                    starts = [((x - dx, y - dy), way) for (dx, dy), way in TOWARD.items()]
                for (fx, fy), press in starts:
                    if 0 <= fy < len(grid) and 0 <= fx < len(grid[0]) and (
                            grid[fy][fx] in pf.WALKABLE_TYPES or (fx, fy) in opened):
                        built = [{"type": "stairs" if behaviour in STAIRS else "door", "fromTile": [fx, fy],
                                  "toMap": self.names[to], "toTile": list(self._walkedOn(to, landing)),
                                  "press": press, **lift}
                                 for to, landing, lift in targets if to in self.names and landing is not None]
                        if scripted:
                            self.warpCrossings[name, (x, y)] += [(behaviour, c) for c in built]
                        out += built
        for sailor, dest, when in sails:
            to, landing = self.sailings[dest]
            out += [{"type": "ferry", "fromTile": [fx, fy], "toMap": self.names[to], "toTile": list(landing),
                     "panels": [list(sailor)], "when": when} for fx, fy in self._beside(grid, sailor)]
        return out


@functools.cache
def load(romPath: str | None = None) -> RomMaps | None:
    """RomMaps for the ROM named by $ROM (or romPath), built once; None without a ROM."""
    romPath = romPath or os.environ.get("ROM")
    return RomMaps(romPath) if romPath else None


def rom() -> bytes:
    """The loaded ROM's bytes, or b"" without one: what game.py needs for names."""
    maps = load()
    return maps.rom if maps is not None else b""


def need() -> RomMaps:
    """load(), or stop: the planner only plans on the ROM's maps (no fallback, decided 2026-10-24)."""
    maps = load()
    if maps is None:
        raise RuntimeError("rommaps: set $ROM to the LeafGreen .gba path; the planner only plans on the ROM's maps")
    return maps
