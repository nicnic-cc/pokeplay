"""RAM bytes -> a typed GameSnapshot.

Python owns every game fact; Lua only moves bytes. addresses.py says which ranges, and this module decodes them.
Player, party, bag, flags, vars, battle, screen, dialog, objects and live tiles decode here. Menu still comes
from the legacy read, per MIGRATED.
"""

from __future__ import annotations

import functools
import json
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import addresses
import npcs
import tiles
from mgba_client import (
    GEN3_DECODE,
    GEN3_EXT_CTRL,
    GEN3_EXT_CTRL_ARGS,
    GEN3_NEWLINE,
    GEN3_PAGE_BREAK,
    GEN3_PLACEHOLDER,
    GEN3_SCROLL,
    GEN3_TERMINATOR,
    MGBAClient,
    MGBAError,
    gen3_decode,
)

MIGRATED = frozenset({"player", "party", "bag", "flags", "vars", "battle", "screen", "objects"})   # sections decoded here; each other one stays legacy until its own change
# The snapshot's sections, in the order the legacy readers report them. The shadow log compares every one.
SECTIONS = ("player", "party", "bag", "flags", "vars", "battle", "screen", "objects")
# Story flags with a name, as the legacy GAME_STATE carried them: true when any of these ids is set.
NAMED_FLAGS = {
    "rival_route22": (0x649, 0x64A, 0x64B),
    "visited_mt_moon": (0x8A5,),
    "visited_cerulean_city": (0x893,),
    "rival_cerulean": (0x64C, 0x64D, 0x64E),
    "nugget_bridge": (0x664,),
    "helped_bill": (0x233,),
    "got_ss_ticket": (0x234,),
    "rival_oaks_lab": (0x258,),
    "rival_ss_anne": (0x6AA, 0x6AB, 0x6AC),
    "vermilion_gym_switches": (0x264,),
}
PLAYER_FIELDS = ("name", "trainer_id", "money", "badges", "badge_names", "map_bank", "map_number", "x", "y")
SCREEN_FIELDS = ("callback1", "callback2", "saved_callback", "main_state", "in_battle", "held_keys")
OBJECT_FIELDS = ("local_id", "x", "y", "facing", "sprite", "active")
BAG_POCKETS = ("items", "key_items", "poke_balls", "tms_hms", "berries")
BADGE_NAMES = ("Boulder", "Cascade", "Thunder", "Rainbow", "Soul", "Marsh", "Volcano", "Earth")
FACING_NAMES = {1: "Down", 2: "Up", 3: "Left", 4: "Right"}
PARTY_SLOTS = 6

# gBattleMons: 0x58 bytes per battler; our left, foe left, our right, foe right.
BATTLE_MON_SIZE = 0x58
STAT_STAGE_NAMES = ("attack", "defense", "speed", "sp_attack", "sp_defense", "accuracy", "evasion")
BATTLE_TYPE_DOUBLE = 0x01
INPUT_TAKEN = 3   # gBattleCommunication[battler] at 3 and up: its choice is taken

# ROM table addresses for FireRed v1.0, which every other release shifts by its own offset.
ROM_BASE = 0x08000000
_SPECIES_NAMES = 0x08245EE0
_MOVE_NAMES = 0x08247094
_BASE_STATS = 0x08254784
_ITEM_FALLBACK = 0x083DB028
_SHIFTS = {("BPRE", 0): 0x00, ("BPRE", 1): 0x70, ("BPGE", 0): -0x24, ("BPGE", 1): 0x4C}
_GAMES = {"BPRE": "FireRed", "BPGE": "LeafGreen"}
# "MASTER BALL" in Gen 3 bytes: items 1 and up sit 44 bytes into each gItems entry.
_MASTER_BALL = bytes.fromhex("C7BBCDCEBFCC00BCBBC6C6")

# Substructure order determined by PID % 24: G=Growth, A=Attacks, E=EVs, M=Misc (pokefirered).
SUB_ORDERS = ("GAEM", "GAME", "GEAM", "GEMA", "GMAE", "GMEA", "AGEM", "AGME",
              "AEGM", "AEMG", "AMGE", "AMEG", "EGAM", "EGMA", "EAGM", "EAMG",
              "EMGA", "EMAG", "MGAE", "MGEA", "MAGE", "MAEG", "MEGA", "MEAG")
NATURES = ("Hardy", "Lonely", "Brave", "Adamant", "Naughty", "Bold", "Docile", "Relaxed", "Impish", "Lax",
           "Timid", "Hasty", "Serious", "Jolly", "Naive", "Modest", "Mild", "Quiet", "Bashful", "Rash",
           "Calm", "Gentle", "Sassy", "Careful", "Quirky")
TYPE_NAMES = {0: "Normal", 1: "Fighting", 2: "Flying", 3: "Poison", 4: "Ground", 5: "Rock", 6: "Bug",
              7: "Ghost", 8: "Steel", 9: "???", 10: "Fire", 11: "Water", 12: "Grass", 13: "Electric",
              14: "Psychic", 15: "Ice", 16: "Dragon", 17: "Dark"}
ABILITY_NAMES = (
    "None", "Stench", "Drizzle", "Speed Boost", "Battle Armor", "Sturdy", "Damp", "Limber", "Sand Veil",
    "Static", "Volt Absorb", "Water Absorb", "Oblivious", "Cloud Nine", "Compound Eyes", "Insomnia",
    "Color Change", "Immunity", "Flash Fire", "Shield Dust", "Own Tempo", "Suction Cups", "Intimidate",
    "Shadow Tag", "Rough Skin", "Wonder Guard", "Levitate", "Effect Spore", "Synchronize", "Clear Body",
    "Natural Cure", "Lightning Rod", "Serene Grace", "Swift Swim", "Chlorophyll", "Illuminate", "Trace",
    "Huge Power", "Poison Point", "Inner Focus", "Magma Armor", "Water Veil", "Magnet Pull", "Soundproof",
    "Rain Dish", "Sand Stream", "Pressure", "Thick Fat", "Early Bird", "Flame Body", "Run Away", "Keen Eye",
    "Hyper Cutter", "Pickup", "Truant", "Hustle", "Cute Charm", "Plus", "Minus", "Forecast", "Sticky Hold",
    "Shed Skin", "Guts", "Marvel Scale", "Liquid Ooze", "Overgrow", "Blaze", "Torrent", "Swarm", "Rock Head",
    "Drought", "Arena Trap", "Vital Spirit", "White Smoke", "Pure Power", "Shell Armor", "Cacophony",
    "Air Lock",
)


@dataclass(frozen=True)
class Stats:
    hp: int
    attack: int
    defense: int
    speed: int
    sp_attack: int
    sp_defense: int


@dataclass(frozen=True)
class Move:
    name: str
    id: int
    pp: int
    pp_up: int


@dataclass(frozen=True)
class Pokemon:
    species: str
    species_id: int
    nickname: str
    level: int
    nature: str
    ability: str
    types: tuple[str, str]
    held_item: str
    status: str
    is_egg: bool
    friendship: int
    experience: int
    pokerus: int
    hp: int
    max_hp: int
    stats: Stats
    moves: tuple[Move, ...]
    evs: Stats
    ivs: Stats


@dataclass(frozen=True)
class BagItem:
    name: str
    id: int
    quantity: int
    battle_usage: int


@dataclass(frozen=True)
class Bag:
    items: tuple[BagItem, ...] = ()
    key_items: tuple[BagItem, ...] = ()
    poke_balls: tuple[BagItem, ...] = ()
    tms_hms: tuple[BagItem, ...] = ()
    berries: tuple[BagItem, ...] = ()


@dataclass(frozen=True)
class BattleMove:
    name: str
    id: int
    pp: int


@dataclass(frozen=True)
class StatStages:
    attack: int
    defense: int
    speed: int
    sp_attack: int
    sp_defense: int
    accuracy: int
    evasion: int


@dataclass(frozen=True)
class BattleMon:
    """One live battler from gBattleMons: stats and types as the battle has changed them, not the party struct."""
    species: str
    species_id: int
    nickname: str
    level: int
    hp: int
    max_hp: int
    attack: int
    defense: int
    speed: int
    sp_attack: int
    sp_defense: int
    type1: str
    type2: str
    ability: str
    held_item: str
    status: str
    stat_stages: StatStages
    moves: tuple[BattleMove, ...]


@dataclass(frozen=True)
class Battler:
    """One of the four battler slots a double battle tracks, whether or not a mon stands in it."""
    battler: int
    party_index: int
    absent: bool
    mon: BattleMon | None = None
    chosen_move: str | None = None
    chosen_target: int | None = None


@dataclass(frozen=True)
class Battle:
    player_active: BattleMon | None
    enemy_active: BattleMon | None
    enemy_party: tuple[Pokemon, ...] = ()
    double: bool = False
    asking: int | None = None
    battlers: tuple[Battler, ...] = ()


@dataclass(frozen=True)
class Player:
    name: str
    trainer_id: int
    money: int
    badges: int
    badge_names: tuple[str, ...]
    map_bank: int
    map_number: int
    x: int
    y: int
    facing: str | None


@dataclass(frozen=True)
class Position:
    map_bank: int
    map_number: int
    x: int
    y: int
    facing: str | None
    in_battle: bool = False


@dataclass(frozen=True)
class Screen:
    """gMain's callbacks and keys, plus the active-task fingerprint that names the UI overlay."""
    callback1: str = ""
    callback2: str = ""
    saved_callback: str = ""
    main_state: int = 0
    in_battle: bool = False
    held_keys: tuple[str, ...] = ()
    task_fingerprint: str | None = None


@dataclass(frozen=True)
class Dialog:
    """gStringVar4's message: text, whether it holds any, and its page count (one plus each A-wait) and slots."""
    text: str = ""
    active: bool = False
    pages: int = 0
    placeholders: int = 0


@dataclass(frozen=True)
class ObjectEvent:
    """One gObjectEvents slot on the player's map, coords as RAM tiles; active is the slot's on flag."""
    local_id: int
    x: int
    y: int
    facing: str | None
    sprite: int
    active: bool


@dataclass(frozen=True)
class TileChange:
    """One map tile the live map holds differently from the ROM's: its metatile (block) now."""
    x: int
    y: int
    metatile: int


@dataclass(frozen=True)
class GameSnapshot:
    rom: str
    player: Player
    party: tuple[Pokemon, ...] = ()
    bag: Bag = field(default_factory=Bag)
    flags: frozenset[int] = frozenset()
    vars: Mapping[int, int] = field(default_factory=dict)
    battle: Battle | None = None
    screen: Screen = field(default_factory=Screen)
    objects: tuple[ObjectEvent, ...] = ()
    menu: Mapping[str, Any] | None = None   # menus.py draws its lines from window pixels, which no READ range holds
    dialog: Dialog | None = None
    live_tiles: tuple[TileChange, ...] = ()


class RomNames:
    """Species, move and item names, and base stats, from one ROM image; Lua's tables, read once."""

    def __init__(self, rom: bytes):
        self.rom = rom
        self.game = ""
        self._species = self._moves = self._stats = self._items = 0
        if len(rom) < 0x100:
            return
        code = rom[0xAC:0xB0].decode("ascii", "replace")
        version = rom[0xBC]
        shift = _SHIFTS.get((code, version))
        if shift is None:
            self.game = f"{code} rev{version} (unsupported)"
            return
        self.game = f"{_GAMES[code]} v1.{version}"
        self._species = _SPECIES_NAMES + shift - ROM_BASE
        self._moves = _MOVE_NAMES + shift - ROM_BASE
        self._stats = _BASE_STATS + shift - ROM_BASE
        self._items = self._find_items(shift)

    def _find_items(self, shift: int) -> int:
        start = 0x083D0000 - ROM_BASE
        at = self.rom.find(_MASTER_BALL, start, start + 0x20000)
        return at - 44 if at >= 0 else _ITEM_FALLBACK + shift - ROM_BASE

    def _name(self, table: int, entry_id: int, stride: int, last: int, width: int | None = None) -> str:
        if not table or entry_id == 0 or entry_id > last:
            return "None"
        at = table + entry_id * stride
        return gen3_decode(self.rom[at:at + (width or stride)])

    def species(self, species_id: int) -> str:
        return self._name(self._species, species_id, 11, 439)

    def move(self, move_id: int) -> str:
        return self._name(self._moves, move_id, 13, 354)

    def item(self, item_id: int) -> str:
        return self._name(self._items, item_id, 44, 376, width=14)

    def types_and_ability(self, species_id: int, ability_bit: int) -> tuple[str, str, str]:
        if not self._stats or species_id == 0 or species_id > 439:
            return "???", "???", "None"
        at = self._stats + species_id * 28
        ability = self.rom[at + 23] if ability_bit else self.rom[at + 22]
        if ability_bit and ability == 0:
            ability = self.rom[at + 22]
        return (TYPE_NAMES.get(self.rom[at + 6], "???"),
                TYPE_NAMES.get(self.rom[at + 7], "???"),
                ABILITY_NAMES[ability] if ability < len(ABILITY_NAMES) else "Unknown")

    def battle_usage(self, item_id: int) -> int:
        """0 when an item cannot be used in battle, 1 on a Pokemon, 2 used directly."""
        if not self._items or item_id == 0 or item_id > 376:
            return 0
        return self.rom[self._items + item_id * 44 + 32]


@functools.cache
def rom_names(rom: bytes) -> RomNames:
    return RomNames(rom)


def _sections(blob: bytes, specs: Mapping[str, str]) -> dict[str, bytes]:
    """Split the blob by the lengths the specs asked for, in order."""
    out, at = {}, 0
    for name, spec in specs.items():
        length = int(spec.rsplit(":", 1)[1], 16)
        out[name] = blob[at:at + length]
        at += length
    if at != len(blob):
        raise ValueError(f"blob is {len(blob)} bytes, the specs need {at}")
    return out


def _facing(objects: bytes) -> str | None:
    for at in range(0, len(objects) - addresses.OBJECT_SLOT + 1, addresses.OBJECT_SLOT):
        if objects[at] & 1 and objects[at + 8] == addresses.PLAYER_LOCAL_ID:
            return FACING_NAMES.get(objects[at + 0x18] & 0xF)
    return None


def _player(sections: Mapping[str, bytes]) -> Player:
    x, y, map_bank, map_number = struct.unpack_from("<HHBB", sections["player"])
    trainer_id = struct.unpack_from("<H", sections["trainer"], addresses.SB2_TRAINER_ID)[0]
    key = struct.unpack_from("<I", sections["security_key"])[0]
    # The flags range starts at SaveBlock1's bitfield, so the badge byte's bitfield offset indexes it directly.
    badge_byte = sections["flags"][addresses.BADGE_FLAG_START // 8]
    return Player(
        name=gen3_decode(sections["trainer"][addresses.SB2_PLAYER_NAME:addresses.SB2_PLAYER_NAME + 8]),
        trainer_id=trainer_id,
        money=struct.unpack_from("<I", sections["money"])[0] ^ key,
        badges=badge_byte.bit_count(),
        badge_names=tuple(n for i, n in enumerate(BADGE_NAMES) if badge_byte >> i & 1),
        map_bank=map_bank,
        map_number=map_number,
        x=x,
        y=y,
        facing=_facing(sections["objects"]),
    )


def _status(value: int) -> str:
    if value & 0x07:
        return "SLP"
    for bit, name in ((0x08, "PSN"), (0x10, "BRN"), (0x20, "FRZ"), (0x40, "PAR"), (0x80, "TOX")):
        if value & bit:
            return name
    return "OK"


def _mon(raw: bytes, names: RomNames) -> Pokemon | None:
    """Decrypt and decode one 100-byte party struct; None for an empty slot or a bad species."""
    pid = struct.unpack_from("<I", raw, 0)[0]
    if pid == 0:
        return None
    otid = struct.unpack_from("<I", raw, 4)[0]
    key = pid ^ otid
    data = bytearray(48)
    for word in range(12):
        struct.pack_into("<I", data, word * 4, struct.unpack_from("<I", raw, 32 + word * 4)[0] ^ key)

    order = SUB_ORDERS[pid % 24]
    sub = {order[i]: i * 12 for i in range(4)}

    g = sub["G"]
    species_id = data[g] | data[g + 1] << 8
    if species_id == 0 or species_id > 439:
        return None
    held_item = data[g + 2] | data[g + 3] << 8
    experience = int.from_bytes(data[g + 4:g + 8], "little")
    pp_bonuses = data[g + 8]

    a = sub["A"]
    moves = []
    for slot in range(4):
        move_id = data[a + slot * 2] | data[a + slot * 2 + 1] << 8
        if move_id:
            moves.append(Move(names.move(move_id), move_id, data[a + 8 + slot], (pp_bonuses >> (slot * 2)) & 3))

    e = sub["E"]
    evs = Stats(data[e], data[e + 1], data[e + 2], data[e + 3], data[e + 4], data[e + 5])

    m = sub["M"]
    iv_field = int.from_bytes(data[m + 4:m + 8], "little")
    ivs = Stats(iv_field & 0x1F, (iv_field >> 5) & 0x1F, (iv_field >> 10) & 0x1F,
                (iv_field >> 15) & 0x1F, (iv_field >> 20) & 0x1F, (iv_field >> 25) & 0x1F)
    is_egg = ((iv_field >> 30) & 1) == 1
    type1, type2, ability = names.types_and_ability(species_id, (iv_field >> 31) & 1)

    status = struct.unpack_from("<I", raw, 80)[0]
    level = raw[84]
    hp, max_hp, attack, defense, speed, sp_attack, sp_defense = struct.unpack_from("<7H", raw, 86)
    return Pokemon(
        species=names.species(species_id),
        species_id=species_id,
        nickname=gen3_decode(raw[8:18]),
        level=level,
        nature=NATURES[pid % 25],
        ability=ability,
        types=(type1, type2),
        held_item=names.item(held_item),
        status=_status(status),
        is_egg=is_egg,
        friendship=data[g + 9],
        experience=experience,
        pokerus=data[m],
        hp=hp,
        max_hp=max_hp,
        stats=Stats(hp, attack, defense, speed, sp_attack, sp_defense),
        moves=tuple(moves),
        evs=evs,
        ivs=ivs,
    )


def _party(sections: Mapping[str, bytes], names: RomNames) -> tuple[Pokemon, ...]:
    count = min(sections["party_count"][0], PARTY_SLOTS)
    out = []
    for slot in range(count):
        mon = _mon(sections["party"][slot * 100:(slot + 1) * 100], names)
        if mon is not None:
            out.append(mon)
    return tuple(out)


def _pocket(pocket: bytes, offset: int, slots: int, key: int, names: RomNames) -> tuple[BagItem, ...]:
    found = []
    for slot in range(slots):
        at = offset - addresses.SB1_BAG + slot * 4
        item_id = struct.unpack_from("<H", pocket, at)[0]
        if item_id == 0 or item_id > 376:
            continue
        quantity = struct.unpack_from("<H", pocket, at + 2)[0] ^ key
        if 0 < quantity <= 999:
            found.append(BagItem(names.item(item_id), item_id, quantity, names.battle_usage(item_id)))
    return tuple(found)


def _bag(sections: Mapping[str, bytes], names: RomNames) -> Bag:
    key = struct.unpack_from("<I", sections["security_key"])[0] & 0xFFFF
    pocket = sections["bag"]
    return Bag(**{name: _pocket(pocket, offset, slots, key, names)
                  for name, offset, slots in addresses.BAG_POCKETS})


def _flags(sections: Mapping[str, bytes]) -> frozenset[int]:
    """Every set flag id in 0x000-0x8FF, low id in the low bit of each byte."""
    raw = sections["flags"]
    return frozenset(i for i in range(min(len(raw) * 8, addresses.FLAG_COUNT))
                     if raw[i >> 3] >> (i & 7) & 1)


def _vars(sections: Mapping[str, bytes]) -> dict[int, int]:
    """The u16 saved vars, id 0x4000 up, in the order SaveBlock1 keeps them."""
    return {addresses.VAR_START + i: value
            for i, (value,) in enumerate(struct.iter_unpack("<H", sections["vars"]))}


def _battle_mon(raw: bytes, names: RomNames) -> BattleMon | None:
    """One live battler; None while the slot has no mon in it."""
    species_id = struct.unpack_from("<H", raw, 0)[0]
    if species_id == 0 or species_id > 439:
        return None
    moves = []
    for slot in range(4):
        move_id = struct.unpack_from("<H", raw, 0x0C + slot * 2)[0]
        if move_id:
            moves.append(BattleMove(names.move(move_id), move_id, raw[0x24 + slot]))
    ability = raw[0x20]
    return BattleMon(
        species=names.species(species_id),
        species_id=species_id,
        nickname=gen3_decode(raw[0x30:0x3A]),
        level=raw[0x2A],
        hp=struct.unpack_from("<H", raw, 0x28)[0],
        max_hp=struct.unpack_from("<H", raw, 0x2C)[0],
        attack=struct.unpack_from("<H", raw, 0x02)[0],
        defense=struct.unpack_from("<H", raw, 0x04)[0],
        speed=struct.unpack_from("<H", raw, 0x06)[0],
        sp_attack=struct.unpack_from("<H", raw, 0x08)[0],
        sp_defense=struct.unpack_from("<H", raw, 0x0A)[0],
        type1=TYPE_NAMES.get(raw[0x21], "???"),
        type2=TYPE_NAMES.get(raw[0x22], "???"),
        ability=ABILITY_NAMES[ability] if ability < len(ABILITY_NAMES) else "Unknown",
        held_item=names.item(struct.unpack_from("<H", raw, 0x2E)[0]),
        status=_status(struct.unpack_from("<I", raw, 0x4C)[0]),
        stat_stages=StatStages(**{name: raw[0x19 + i] - 6
                                  for i, name in enumerate(STAT_STAGE_NAMES)}),
        moves=tuple(moves),
    )


def _battler(sections: Mapping[str, bytes], names: RomNames, slot: int, absent: int) -> Battler:
    taken = slot % 2 == 0 and sections["battle_input"][slot] >= INPUT_TAKEN
    mon = _battle_mon(sections["battle_mons"][slot * BATTLE_MON_SIZE:(slot + 1) * BATTLE_MON_SIZE], names)
    chosen = struct.unpack_from("<H", sections["chosen_moves"], slot * 2)[0] if taken else 0
    return Battler(
        battler=slot,
        party_index=struct.unpack_from("<H", sections["battler_party_indexes"], slot * 2)[0],
        absent=bool(absent >> slot & 1),
        mon=mon,
        chosen_move=names.move(chosen) if taken else None,
        chosen_target=sections["battle_struct"][slot] if taken else None,
    )


def _asked_battler(sections: Mapping[str, bytes], absent: int) -> int:
    """The battler the game asks for a choice: 0, or 2 once 0's is taken or 0 is gone for good."""
    if absent >> 2 & 1:
        return 0
    if absent >> 0 & 1:
        return 2
    if sections["battle_input"][0] >= INPUT_TAKEN and sections["battle_input"][2] < INPUT_TAKEN:
        return 2
    return 0


def _battle(sections: Mapping[str, bytes], names: RomNames) -> Battle | None:
    """The battle on now, or None outside one. Enemy party RAM outlives its battle, so in_battle gates it."""
    gmain = sections["gmain"]
    if not gmain[addresses.GMAIN_IN_BATTLE] >> addresses.GMAIN_IN_BATTLE_BIT & 1:
        return None
    enemy_party = tuple(mon for slot in range(PARTY_SLOTS)
                        if (mon := _mon(sections["enemy_party"][slot * 100:(slot + 1) * 100], names)))
    enemy_active = _battle_mon(sections["battle_mons"][BATTLE_MON_SIZE:2 * BATTLE_MON_SIZE], names)
    if not struct.unpack_from("<I", sections["battle_type_flags"])[0] & BATTLE_TYPE_DOUBLE:
        player_active = _battle_mon(sections["battle_mons"][:BATTLE_MON_SIZE], names)
        return Battle(player_active=player_active, enemy_active=enemy_active, enemy_party=enemy_party)
    absent = sections["absent_battlers"][0]
    asked = _asked_battler(sections, absent)
    player_active = _battle_mon(sections["battle_mons"][asked * BATTLE_MON_SIZE:(asked + 1) * BATTLE_MON_SIZE], names)
    return Battle(player_active=player_active, enemy_active=enemy_active, enemy_party=enemy_party,
                  double=True, asking=asked,
                  battlers=tuple(_battler(sections, names, slot, absent)
                                 for slot in range(addresses.BATTLER_COUNT)))


def _u16(raw: bytes, at: int) -> int:
    return struct.unpack_from("<H", raw, at)[0]


def _u32(raw: bytes, at: int) -> int:
    return struct.unpack_from("<I", raw, at)[0]


def _keys(mask: int) -> tuple[str, ...]:
    """The button names a gMain key bitfield holds, in the game's own bit order."""
    return tuple(name for bit, name in addresses.KEY_BITS if mask & bit)


def _fingerprint(gtasks: bytes | None) -> str | None:
    """The active task func pointers, sorted and joined, as the legacy SCREEN reports them."""
    if gtasks is None:
        return None
    funcs = [f"{_u32(gtasks, slot * addresses.TASK_SIZE + addresses.TASK_FUNC):08X}"
             for slot in range(addresses.TASK_COUNT)
             if gtasks[slot * addresses.TASK_SIZE + addresses.TASK_ACTIVE] == 1]
    return ",".join(sorted(funcs))


def _screen(gmain: bytes, gtasks: bytes | None) -> Screen:
    flags = gmain[addresses.GMAIN_BATTLE_BYTE]
    return Screen(
        callback1=f"{_u32(gmain, addresses.GMAIN_CALLBACK1):08X}",
        callback2=f"{_u32(gmain, addresses.GMAIN_CALLBACK2):08X}",
        saved_callback=f"{_u32(gmain, addresses.GMAIN_SAVED_CALLBACK):08X}",
        main_state=gmain[addresses.GMAIN_STATE],
        in_battle=bool(flags >> addresses.GMAIN_IN_BATTLE_BIT & 1),
        held_keys=_keys(_u16(gmain, addresses.GMAIN_HELD_KEYS)),
        task_fingerprint=_fingerprint(gtasks),
    )


def _dialog(raw: bytes) -> Dialog:
    """Decode gStringVar4 as the Lua readGen3Text does, counting the page waits and variable slots."""
    out, breaks, scrolls, placeholders = [], 0, 0, 0
    i = 0
    while i < len(raw):
        b = raw[i]
        if b == GEN3_TERMINATOR:
            break
        if b == GEN3_PAGE_BREAK:
            out.append("\n")
            breaks += 1
        elif b == GEN3_SCROLL:
            out.append("\n")
            scrolls += 1
        elif b == GEN3_NEWLINE:
            out.append("\n")
        elif b == GEN3_PLACEHOLDER:
            out.append("{VAR}")
            placeholders += 1
            i += 1
        elif b == GEN3_EXT_CTRL:
            code = raw[i + 1] if i + 1 < len(raw) else 0
            i += 1 + (GEN3_EXT_CTRL_ARGS[code] if code < len(GEN3_EXT_CTRL_ARGS) else 0)
        else:
            out.append(GEN3_DECODE.get(b, "?"))
        i += 1
    text = "".join(out)
    return Dialog(text=text, active=bool(text), pages=breaks + scrolls + 1 if text else 0,
                  placeholders=placeholders)


def _objects(raw: bytes, player: Player) -> tuple[ObjectEvent, ...]:
    """Every gObjectEvents slot on the player's map but their own, as npcs.parse reads people and things."""
    out = []
    for slot in range(min(addresses.OBJECT_COUNT, len(raw) // addresses.OBJECT_SLOT)):
        at = slot * addresses.OBJECT_SLOT
        flags = _u32(raw, at + addresses.OBJECT_FLAGS)
        local_id = raw[at + addresses.OBJECT_LOCAL_ID]
        if flags & addresses.OBJECT_IS_PLAYER or local_id == addresses.PLAYER_LOCAL_ID:
            continue
        bank, number = raw[at + addresses.OBJECT_MAP_BANK], raw[at + addresses.OBJECT_MAP_NUMBER]
        if (bank, number) != (player.map_bank, player.map_number):
            continue
        _, _, x, y = struct.unpack_from("<4h", raw, at + addresses.OBJECT_COORDS)
        out.append(ObjectEvent(
            local_id=local_id,
            x=x - addresses.OBJECT_COORD_BIAS,
            y=y - addresses.OBJECT_COORD_BIAS,
            facing=FACING_NAMES.get(raw[at + addresses.OBJECT_FACING] & 0xF),
            sprite=raw[at + addresses.OBJECT_SPRITE],
            active=bool(flags & 1),
        ))
    return tuple(out)


def _live_tiles(live: tuple[tuple[int, int], Mapping[tuple[int, int], int]] | None) -> tuple[TileChange, ...]:
    """The tiles tiles.readLive reports changed, as typed changes."""
    if not live:
        return ()
    return tuple(TileChange(x, y, block) for (x, y), block in sorted(live[1].items()))


def decode(blob: bytes, addrs: ModuleType = addresses, rom: bytes = b"",
           legacy: Mapping[str, Any] | None = None,
           live: tuple[tuple[int, int], Mapping[tuple[int, int], int]] | None = None) -> GameSnapshot:
    """Pure: decode every section in MIGRATED from the blob, and take the others from the legacy GAME_STATE.
    live is tiles.readLive's ((bank, number), {tile: block}), which the READ blob cannot carry."""
    sections = _sections(blob, addrs.SNAPSHOT_SPECS)
    names = rom_names(rom)
    old = legacy or {}
    player = _player(sections)
    return GameSnapshot(
        rom=names.game or str(old.get("game") or ""),
        player=player,
        party=_party(sections, names) if "party" in MIGRATED else tuple(old.get("party") or ()),
        bag=_bag(sections, names) if "bag" in MIGRATED else old.get("bag") or Bag(),
        flags=_flags(sections),
        vars=_vars(sections),
        battle=_battle(sections, names),
        screen=_screen(sections["gmain"], sections.get("gtasks")),
        objects=_objects(sections["objects"], player),
        dialog=_dialog(sections["dialog_text"]) if "dialog_text" in sections else None,
        live_tiles=_live_tiles(live),
    )


def specs(client: MGBAClient, addrs: ModuleType = addresses) -> tuple[str, ...]:
    """The spec line for one read. READ refuses a null pointer, so with no gBattleStruct its slot reads the
    pointer's own bytes instead; the decoder only looks at that slot inside a double battle."""
    if struct.unpack("<I", client.peek(addrs.BATTLE_STRUCT_PTR, 4))[0]:
        return addrs.specs()
    placeholder = f"0x{addrs.BATTLE_STRUCT_PTR:08X}:0x{addrs.BATTLER_COUNT:X}"
    return tuple(placeholder if name == "battle_struct" else spec
                 for name, spec in addrs.SNAPSHOT_SPECS.items())


def read(client: MGBAClient, addrs: ModuleType = addresses, rom: bytes = b"") -> GameSnapshot:
    """One frame: the blob and the legacy state, so the migrated sections and the rest share one cut.
    Live tiles come from tiles.readLive after it: their range's size is the map's, not a fixed spec."""
    blob, legacy = _parity(client, addrs)
    return decode(blob, addrs, rom, legacy, _live(client, addrs, rom))


def position(client: MGBAClient, addrs: ModuleType = addresses) -> Position:
    """The light read: where the player is and faces, and whether a battle holds the screen."""
    specs = {name: addrs.SNAPSHOT_SPECS[name] for name in ("player", "objects", "gmain")}
    sections = _sections(client.read(tuple(specs.values())), specs)
    x, y, map_bank, map_number = struct.unpack_from("<HHBB", sections["player"])
    return Position(map_bank=map_bank, map_number=map_number, x=x, y=y,
                    facing=_facing(sections["objects"]), in_battle=_screen(sections["gmain"], None).in_battle)


def flags(client: MGBAClient, addrs: ModuleType = addresses) -> frozenset[int]:
    """The set story flags (0x000-0x8FF), from the flags range alone: the light read for polling."""
    specs = {"flags": addrs.SNAPSHOT_SPECS["flags"]}
    return _flags(_sections(client.read(tuple(specs.values())), specs))


# ---- shadow log -------------------------------------------------------------

def _parity(client: MGBAClient, addrs: ModuleType = addresses) -> tuple[bytes, dict]:
    """One frame: the READ blob and GAME_STATE. A battle that ended between the pointer peek and the
    read makes READ refuse gBattleStruct, so a lost read is asked once more."""
    try:
        return client.parity(specs(client, addrs))
    except MGBAError:
        return client.parity(specs(client, addrs))


def _live(client: MGBAClient, addrs: ModuleType, rom: bytes):
    """tiles.readLive's ((bank, number), {tile: block}); None without a ROM or when its read fails."""
    if not rom:
        return None
    try:
        save_block = struct.unpack("<I", client.peek(addrs.SAVEBLOCK1_PTR, 4))[0]
        return tiles.readLive(client, save_block, rom)
    except (MGBAError, OSError, ValueError, struct.error):
        return None


def read_with_legacy(client: MGBAClient, addrs: ModuleType = addresses,
                     rom: bytes = b"") -> tuple[GameSnapshot, dict]:
    """The snapshot and every legacy reader's answer, for the shadow log.

    The parity frame gives GAME_STATE and the blob together; FLAGS, vars, SCREEN and the object
    table are read after it. A fact that changes between frames is reported as a mismatch."""
    blob, state = _parity(client, addrs)
    snapshot = decode(blob, addrs, rom, state, _live(client, addrs, rom))
    return snapshot, _legacy_reads(client, addrs, blob, state)


def _legacy_reads(client: MGBAClient, addrs: ModuleType, blob: bytes, state: dict) -> dict:
    """GAME_STATE plus what the other legacy readers say now, each one left out when it cannot be read."""
    view = dict(state)
    try:
        view["set_flags"] = sorted(int(f, 16) for f in client.flags(0, addrs.FLAG_COUNT - 1)["set"])
    except (MGBAError, ValueError, KeyError):
        pass
    try:
        (block,) = struct.unpack("<I", client.peek(addrs.SAVEBLOCK1_PTR, 4))
        raw = client.peek(block + addrs.SB1_VARS, addrs.VARS_BYTES)
        view["vars"] = {addrs.VAR_START + i: value for i, (value,) in enumerate(struct.iter_unpack("<H", raw))}
    except (MGBAError, struct.error):
        pass
    try:
        view["screen"] = client.screen()
    except MGBAError:
        pass
    player = state.get("player") or {}
    if player:
        # The object table comes from the blob's own cut: NPCs turn between frames, and this read runs later.
        raw = _sections(blob, addrs.SNAPSHOT_SPECS)["objects"]
        view["objects"] = [{"local_id": p.localId, "x": p.tile[0], "y": p.tile[1],
                            "facing": None if p.facing == "?" else p.facing,
                            "sprite": p.gfx, "active": True}
                           for p in npcs.parse(raw, int(player["map_bank"]), int(player["map_number"]))]
    return view


def _stats_view(stats: Stats) -> dict:
    return {"hp": stats.hp, "attack": stats.attack, "defense": stats.defense, "speed": stats.speed,
            "sp_atk": stats.sp_attack, "sp_def": stats.sp_defense}


def _mon_view(mon: Pokemon) -> dict:
    """One Pokemon as the legacy GAME_STATE writes it."""
    return {
        "species": mon.species, "species_id": mon.species_id, "nickname": mon.nickname,
        "level": mon.level, "nature": mon.nature, "ability": mon.ability,
        "type1": mon.types[0], "type2": mon.types[1], "held_item": mon.held_item,
        "status": mon.status, "is_egg": mon.is_egg, "friendship": mon.friendship,
        "experience": mon.experience, "pokerus": mon.pokerus, "hp": mon.hp, "max_hp": mon.max_hp,
        "attack": mon.stats.attack, "defense": mon.stats.defense, "speed": mon.stats.speed,
        "sp_attack": mon.stats.sp_attack, "sp_defense": mon.stats.sp_defense,
        "moves": [{"name": m.name, "id": m.id, "pp": m.pp, "pp_up": m.pp_up} for m in mon.moves],
        "evs": _stats_view(mon.evs), "ivs": _stats_view(mon.ivs),
    }


def _battle_mon_view(mon: BattleMon) -> dict:
    """One live battler as the legacy readBattleMon writes it."""
    return {
        "species": mon.species, "species_id": mon.species_id, "nickname": mon.nickname,
        "level": mon.level, "hp": mon.hp, "max_hp": mon.max_hp,
        "attack": mon.attack, "defense": mon.defense, "speed": mon.speed,
        "sp_attack": mon.sp_attack, "sp_defense": mon.sp_defense,
        "type1": mon.type1, "type2": mon.type2, "ability": mon.ability,
        "held_item": mon.held_item, "status": mon.status,
        "stat_stages": {name: getattr(mon.stat_stages, name) for name in STAT_STAGE_NAMES},
        "moves": [{"name": m.name, "id": m.id, "pp": m.pp} for m in mon.moves],
    }


def _battler_view(battler: Battler) -> dict:
    out = {"battler": battler.battler, "party_index": battler.party_index, "absent": battler.absent}
    if battler.mon is not None:
        out.update(_battle_mon_view(battler.mon))
    if battler.chosen_move is not None:
        out["chosen_move"] = battler.chosen_move
    if battler.chosen_target is not None:
        out["chosen_target"] = battler.chosen_target
    return out


def _battle_value(battle: Battle) -> dict:
    """The GAME_STATE's battle object, which leaves out every field it has no value for."""
    out: dict[str, Any] = {}
    if battle.player_active is not None:
        out["player_active"] = _battle_mon_view(battle.player_active)
    if battle.enemy_active is not None:
        out["enemy_active"] = _battle_mon_view(battle.enemy_active)
    if battle.double:
        out["double"] = True
        out["asking"] = battle.asking
        out["battlers"] = [_battler_view(battler) for battler in battle.battlers]
    return out


def _bag_view(bag: Bag) -> dict:
    return {name: [{"name": i.name, "id": i.id, "quantity": i.quantity, "battle_usage": i.battle_usage}
                   for i in getattr(bag, name)] for name in BAG_POCKETS}


def _player_view(player: Player) -> dict:
    return {name: list(getattr(player, name)) if name == "badge_names" else getattr(player, name)
            for name in PLAYER_FIELDS}


def _screen_view(screen: Screen) -> dict:
    return {name: list(getattr(screen, name)) if name == "held_keys" else getattr(screen, name)
            for name in SCREEN_FIELDS}


def state_view(snapshot: GameSnapshot) -> dict:
    """The legacy GAME_STATE shape, rebuilt from the snapshot: the dict the report's sensors read."""
    battle = snapshot.battle
    state: dict[str, Any] = {
        "game": snapshot.rom,
        "player": _player_view(snapshot.player),
        "party_count": len(snapshot.party),
        "party": [_mon_view(mon) for mon in snapshot.party],
        "bag": _bag_view(snapshot.bag),
        "flags": {name: any(flag in snapshot.flags for flag in ids) for name, ids in NAMED_FLAGS.items()},
        "in_battle": battle is not None,
        "enemy_party_count": len(battle.enemy_party) if battle is not None else 0,
    }
    if battle is not None:
        state["enemy_party"] = [_mon_view(mon) for mon in battle.enemy_party]
        state["battle"] = _battle_value(battle)
    return state


def screen_view(snapshot: GameSnapshot) -> dict:
    """The legacy SCREEN shape, rebuilt from the snapshot: the dict the report's sensors read."""
    out = _screen_view(snapshot.screen)
    dialog = snapshot.dialog
    out["dialog_text"] = dialog.text if dialog is not None else ""
    out["dialog_active"] = bool(dialog.text) if dialog is not None else False
    if snapshot.screen.task_fingerprint is not None:
        out["task_fingerprint"] = snapshot.screen.task_fingerprint
    return out


def _objects_view(objects: tuple[ObjectEvent, ...]) -> list:
    return [{name: getattr(o, name) for name in OBJECT_FIELDS} for o in objects if o.active]


def _legacy_objects(old: list) -> list:
    """The legacy object table with its unknown facing ("?") left out, as the snapshot reports it."""
    out = [{key: o.get(key) for key in OBJECT_FIELDS} for o in old]
    for o in out:
        o["facing"] = None if o["facing"] == "?" else o["facing"]
    return out


def _section(name: str, snapshot: GameSnapshot, legacy: Mapping[str, Any]) -> tuple[Any, Any] | None:
    """(legacy value, snapshot value) for one section; None when the legacy read carries no value for it."""
    if name == "player":
        old = legacy.get("player")
        return None if not old else ({key: old.get(key) for key in PLAYER_FIELDS}, _player_view(snapshot.player))
    if name == "party":
        old = legacy.get("party")
        return None if old is None else (old, [_mon_view(mon) for mon in snapshot.party])
    if name == "bag":
        old = legacy.get("bag")
        return None if old is None else (old, _bag_view(snapshot.bag))
    if name == "flags":
        old = legacy.get("set_flags")
        return None if old is None else (sorted(old), sorted(snapshot.flags))
    if name == "vars":
        old = legacy.get("vars")
        return None if old is None else ({str(k): v for k, v in old.items()},
                                         {str(k): v for k, v in snapshot.vars.items()})
    if name == "battle":
        battle = snapshot.battle
        new = {"in_battle": battle is not None,
               "battle": _battle_value(battle) if battle else {},
               "enemy_party": [_mon_view(mon) for mon in battle.enemy_party] if battle else []}
        old_battle = {"in_battle": bool(legacy.get("in_battle")),
                      "battle": legacy.get("battle") or {},
                      "enemy_party": legacy.get("enemy_party") or []}
        return old_battle, new
    if name == "screen":
        old = legacy.get("screen")
        if not old:
            return None
        compared = {key: old.get(key) for key in SCREEN_FIELDS}
        new = _screen_view(snapshot.screen)
        # gTasks is registered by the golden captures but not by the live runner, whose SCREEN has no fingerprint.
        if "task_fingerprint" in old:
            compared["task_fingerprint"] = old["task_fingerprint"]
            new["task_fingerprint"] = snapshot.screen.task_fingerprint
        return compared, new
    if name == "objects":
        old = legacy.get("objects")
        return None if old is None else (_legacy_objects(old), _objects_view(snapshot.objects))
    raise ValueError(f"unknown section {name!r}")


def compare(snapshot: GameSnapshot, legacy: Mapping[str, Any]) -> tuple[list[dict], int]:
    """Every section the legacy reads answer, and how many they answered; a missing one is not compared."""
    mismatches: list[dict] = []
    checked = 0
    for name in SECTIONS:
        pair = _section(name, snapshot, legacy)
        if pair is None:
            continue
        old, new = pair
        checked += 1
        if old != new:
            mismatches.append({"section": name, "old": old, "new": new})
    return mismatches, checked


def parity_record(turn: int, snapshot: GameSnapshot, legacy: Mapping[str, Any],
                  when: datetime | None = None) -> dict:
    """One parity.jsonl line for the shadow log; a clean turn still writes one, with no mismatches."""
    mismatches, checked = compare(snapshot, legacy)
    return {"time": (when or datetime.now()).isoformat(timespec="seconds"),
            "turn": turn, "checked": checked, "mismatches": mismatches}


def write_parity(log_path: Path | None, record: Mapping[str, Any]) -> None:
    """Append beside the run log; shadow must never fail a turn over its own log."""
    if log_path is None:
        return
    try:
        with log_path.with_name("parity.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        print(f"parity line not written: {exc}")


def require_migrated() -> None:
    """new drives behavior from Python sections alone: a section still on legacy stops the runner."""
    missing = set(SECTIONS) - MIGRATED
    if missing:
        raise RuntimeError("backend new needs every section migrated; legacy still owns "
                           + ", ".join(sorted(missing)))
