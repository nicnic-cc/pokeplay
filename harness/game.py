"""RAM bytes -> a typed GameSnapshot.

Python owns every game fact; Lua only moves bytes. addresses.py says which ranges, and this module decodes them.
Only the player section is decoded so far. The rest still comes from the legacy GAME_STATE, per MIGRATED.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

import addresses
from mgba_client import MGBAClient, gen3_decode

MIGRATED = frozenset({"player"})   # sections decoded here; each other one stays legacy until its own change
BADGE_NAMES = ("Boulder", "Cascade", "Thunder", "Rainbow", "Soul", "Marsh", "Volcano", "Earth")
FACING_NAMES = {1: "Down", 2: "Up", 3: "Left", 4: "Right"}
PLAYER_LOCAL_ID = 255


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


@dataclass(frozen=True)
class GameSnapshot:
    rom: str
    player: Player
    # Legacy GAME_STATE values until their own decoders land.
    party: tuple[Mapping[str, Any], ...] = ()
    bag: Mapping[str, Any] = field(default_factory=dict)
    flags: Mapping[str, bool] = field(default_factory=dict)
    vars: Mapping[int, int] = field(default_factory=dict)
    battle: Mapping[str, Any] | None = None
    screen: Mapping[str, Any] = field(default_factory=dict)
    objects: tuple[Mapping[str, Any], ...] = ()
    menu: Mapping[str, Any] | None = None
    dialog: Mapping[str, Any] | None = None
    live_tiles: tuple[Mapping[str, Any], ...] = ()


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
        if objects[at] & 1 and objects[at + 8] == PLAYER_LOCAL_ID:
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


def decode(blob: bytes, addrs: ModuleType = addresses, rom: str = "",
           legacy: Mapping[str, Any] | None = None) -> GameSnapshot:
    """Pure: decode every section in MIGRATED, and take the others from the legacy GAME_STATE."""
    sections = _sections(blob, addrs.SNAPSHOT_SPECS)
    old = legacy or {}
    return GameSnapshot(
        rom=rom or str(old.get("game") or ""),
        player=_player(sections),
        party=tuple(old.get("party") or ()),
        bag=old.get("bag") or {},
        flags=old.get("flags") or {},
        battle=old.get("battle"),
        screen={"in_battle": bool(old.get("in_battle"))} if old else {},
    )


def read(client: MGBAClient, addrs: ModuleType = addresses, rom: str = "") -> GameSnapshot:
    """One frame: the blob and the legacy state, so the migrated sections and the rest share one cut."""
    blob, legacy = client.parity(addrs.specs())
    return decode(blob, addrs, rom, legacy)


def position(client: MGBAClient, addrs: ModuleType = addresses) -> Position:
    """The light read: where the player is and faces, without the rest of a snapshot."""
    specs = {name: addrs.SNAPSHOT_SPECS[name] for name in ("player", "objects")}
    sections = _sections(client.read(tuple(specs.values())), specs)
    x, y, map_bank, map_number = struct.unpack_from("<HHBB", sections["player"])
    return Position(map_bank=map_bank, map_number=map_number, x=x, y=y, facing=_facing(sections["objects"]))
