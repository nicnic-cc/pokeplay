"""Builds the boss entries of trainers.json from the ROM's gTrainers, with no fight to capture.

    python harness/battle/trainer_dump.py            # add the entries trainers.json lacks, and every entry's ids
    python harness/battle/trainer_dump.py --check    # compare every entry to the ROM, write nothing
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "locationTracking"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from trainerExtractor import ROM_BASE, TRAINER_SIZE, TrainerRom, _decode

TRAINER_FILE = HERE / "trainers.json"

# LeafGreen (U) v1.1, as in rom_dump.py and mgba_server.lua. RomTables refuses another ROM.
SPECIES_NAMES = 0x08245F2C        # 11 bytes each
MOVE_NAMES = 0x082470E0           # 13 bytes each
BATTLE_MOVES = 0x08250C50         # 12 bytes each, pp at +4
BASE_STATS = 0x082547D0           # 28 bytes each
LEVEL_UP_LEARNSETS = 0x0825D804   # a pointer per species, to (level << 9 | move) halfwords
LEVEL_UP_END = 0xFFFF

TYPES = ("Normal", "Fighting", "Flying", "Poison", "Ground", "Rock", "Bug",
         "Ghost", "Steel", "Mystery", "Fire", "Water", "Grass", "Electric",
         "Psychic", "Ice", "Dragon", "Dark")

# Attack, Defense, Speed, Sp. Atk, Sp. Def: +1 or -1 for each of the 25 natures.
NATURES = (
    (0, 0, 0, 0, 0), (1, -1, 0, 0, 0), (1, 0, -1, 0, 0), (1, 0, 0, -1, 0),
    (1, 0, 0, 0, -1), (-1, 1, 0, 0, 0), (0, 0, 0, 0, 0), (0, 1, -1, 0, 0),
    (0, 1, 0, -1, 0), (0, 1, 0, 0, -1), (-1, 0, 1, 0, 0), (0, -1, 1, 0, 0),
    (0, 0, 0, 0, 0), (0, 0, 1, -1, 0), (0, 0, 1, 0, -1), (-1, 0, 0, 1, 0),
    (0, -1, 0, 1, 0), (0, 0, -1, 1, 0), (0, 0, 0, 0, 0), (0, 0, 0, 1, -1),
    (-1, 0, 0, 0, 1), (0, -1, 0, 0, 1), (0, 0, -1, 0, 1), (0, 0, 0, -1, 1),
    (0, 0, 0, 0, 0),
)

# The ROM spells these as one word. The live reader (mgba_server.lua) and the calculator use two.
ABILITY_SPELLING = {"Compoundeyes": "Compound Eyes", "Lightningrod": "Lightning Rod"}

FEMALE = 0x80      # top bit of a trainer's encounterMusic_gender
HAS_MOVES, HAS_ITEM = 1, 2   # bits of a trainer's partyFlags

# A rival's team is stored under the starter YOU took, and he holds the one that beats it.
# His three trainer ids per fight run in the order squirtle, bulbasaur, charmander (what he holds).
RIVAL_ORDER = ("squirtle", "bulbasaur", "charmander")
PLAYER_STARTER = {"squirtle": "charmander", "bulbasaur": "squirtle", "charmander": "bulbasaur"}
STARTER_LINE = {"squirtle": (7, 8, 9), "bulbasaur": (1, 2, 3), "charmander": (4, 5, 6)}


class RomTables:
    """gTrainers and the species, move, ability and item tables, read from the ROM file."""

    def __init__(self, romPath: str):
        self.trainers = TrainerRom(romPath)
        self.data = self.trainers.data
        if (self.trainers.gameCode, self.trainers.version) != ("BPGE", 1):
            raise ValueError("trainer_dump.py reads LeafGreen (U) v1.1 only")
        self.abilityNames = self._find("STENCH", "DRIZZLE", 13) - 13   # index 0 is "-"
        self.itemData = self._find("MASTER BALL", "", 0) - 44          # item 1, 44 bytes each
        if (self.speciesName(1), self.moveName(1), self.moveName(77)) != ("BULBASAUR", "POUND", "POISONPOWDER") \
                or self.baseStats(4)["types"] != (10, 10):
            raise ValueError("the species and move tables are not where trainer_dump.py expects them")

    def _find(self, name: str, next_: str, stride: int) -> int:
        """ROM address of `name`, the one followed by `next_` one stride on."""
        needle = bytes(0 if c == " " else 0xBB + ord(c) - 65 for c in name) + b"\xFF"
        start = 0
        while (at := self.data.find(needle, start)) >= 0:
            if not next_ or _decode(self.data, at + stride) == next_:
                return ROM_BASE + at
            start = at + 1
        raise ValueError(f"could not find {name} in the ROM")

    def _text(self, addr: int, size: int) -> str:
        name = _decode(self.data, addr - ROM_BASE, size)
        if name is None or "?" in name:
            raise ValueError(f"unreadable name at 0x{addr:08X}")
        return name

    def speciesName(self, species: int) -> str:
        return self._text(SPECIES_NAMES + 11 * species, 11)

    def speciesBytes(self, species: int) -> bytes:
        at = SPECIES_NAMES + 11 * species - ROM_BASE
        return self.data[at:self.data.index(0xFF, at)]

    def moveName(self, move: int) -> str:
        return self._text(MOVE_NAMES + 13 * move, 13)

    def movePp(self, move: int) -> int:
        return self.data[BATTLE_MOVES + 12 * move + 4 - ROM_BASE]

    def itemName(self, item: int) -> str:
        return "None" if item == 0 else self._text(self.itemData + 44 * item, 14)

    def abilityName(self, ability: int) -> str:
        name = self._text(self.abilityNames + 13 * ability, 13).title()
        return ABILITY_SPELLING.get(name, name)

    def baseStats(self, species: int) -> dict:
        raw = self.data[BASE_STATS - ROM_BASE + 28 * species:][:28]
        hp, attack, defense, speed, spAttack, spDefense = raw[:6]
        return {"hp": hp, "stats": (attack, defense, speed, spAttack, spDefense),
                "types": (raw[6], raw[7]), "abilities": (raw[22], raw[23])}

    def learnset(self, species: int) -> list:
        ptr = struct.unpack_from("<I", self.data, LEVEL_UP_LEARNSETS - ROM_BASE + 4 * species)[0]
        out, at = [], ptr - ROM_BASE
        while (packed := struct.unpack_from("<H", self.data, at)[0]) != LEVEL_UP_END:
            out.append((packed >> 9, packed & 0x1FF))
            at += 2
        return out

    def freshMoves(self, species: int, level: int) -> list:
        """What a new mon of this level knows: the level-up list so far, the oldest dropped past four."""
        known = []
        for moveLevel, move in self.learnset(species):
            if moveLevel > level:
                break
            if move not in known:
                known = (known + [move])[-4:]
        return known

    def _trainerAt(self, trainerId: int) -> int:
        assert self.trainers.trainersAddr is not None
        return self.trainers.trainersAddr + TRAINER_SIZE * trainerId

    def party(self, trainerId: int) -> list:
        """The trainer's team as GAME_STATE-shaped Pokemon dicts."""
        t, at = self.trainers, self._trainerAt(trainerId)
        flags = t.u8(at)
        size = 8 if flags in (0, HAS_ITEM) else 16
        # CreateNPCTrainerParty's personality: it sets the nature, and the name hash keeps growing mon to mon.
        base = 0x80 if t.u32(at + 0x18) else 0x78 if t.u8(at + 2) & FEMALE else 0x88
        nameStart = at + 4 - ROM_BASE
        nameHash = 0
        party = []
        for i in range(t.u8(at + 0x20)):
            mon = t.u32(at + 0x24) + size * i
            iv, level, species = t.u16(mon), t.u16(mon + 2), t.u16(mon + 4)
            nameHash += sum(self.data[nameStart:self.data.index(0xFF, nameStart)]) + sum(self.speciesBytes(species))
            personality = (base + (nameHash << 8)) & 0xFFFFFFFF
            item = t.u16(mon + 6) if flags & HAS_ITEM else 0
            if flags & HAS_MOVES:
                first = 8 if flags & HAS_ITEM else 6
                moves = [t.u16(mon + first + 2 * j) for j in range(4)]
            else:
                moves = self.freshMoves(species, level)
            party.append(self._mon(species, level, iv * 31 // 255, personality, item, [m for m in moves if m]))
        return party

    def _mon(self, species: int, level: int, iv: int, personality: int, item: int, moves: list) -> dict:
        info = self.baseStats(species)
        maxHp = (2 * info["hp"] + iv) * level // 100 + level + 10
        attack, defense, speed, spAttack, spDefense = (
            ((2 * base + iv) * level // 100 + 5) * (100 + 10 * nature) // 100
            for base, nature in zip(info["stats"], NATURES[personality % 25], strict=True))
        type1, type2 = (TYPES[t] for t in info["types"])
        abilities = info["abilities"]
        name = self.speciesName(species)
        return {
            "species": name, "nickname": name, "level": level, "hp": maxHp, "max_hp": maxHp,
            "type1": type1, "type2": "None" if type2 == type1 else type2,
            "ability": self.abilityName(abilities[personality & 1] if abilities[1] else abilities[0]),
            "held_item": self.itemName(item), "status": "OK",
            "attack": attack, "defense": defense, "sp_attack": spAttack,
            "sp_defense": spDefense, "speed": speed,
            "moves": [{"name": self.moveName(m), "pp": self.movePp(m)} for m in moves],
        }

    def carried(self, trainerId: int) -> list:
        """The items the trainer uses on its own Pokemon during the fight, as [{"name", "id", "count"}].

        gTrainers' `items[4]` sits at +0x10, between the name and doubleBattle (pokefirered's struct Trainer)."""
        at = self._trainerAt(trainerId) + 0x10
        ids = Counter(item for i in range(4) if (item := self.trainers.u16(at + 2 * i)))
        return [{"name": self.itemName(item), "id": item, "count": n} for item, n in ids.items()]


def rivalIds(first: int) -> dict:
    """{the player's starter: trainer id} for a fight whose three ids start at `first`."""
    return {PLAYER_STARTER[rival]: first + i for i, rival in enumerate(RIVAL_ORDER)}


# key: (name, where, note, trainer id, or {starter: id} for a rival fight). The rival's name is what the game
# shows. The notes say only what the data shows: the ROM's types and moves, no strategy.
ENTRIES = {
    "brock": ("Leader BROCK", "Pewter City Gym", "", 414),
    "misty": ("Leader MISTY", "Cerulean City Gym", (
        "Badge 2 (Cascade Badge). Both are Water, so Grass and Electric moves are 2x on both."), 415),
    "lt-surge": ("Leader LT. SURGE", "Vermilion City Gym", (
        "Badge 3 (Thunder Badge). All Electric, so Ground moves are 2x and Electric moves do nothing to a Ground "
        "type. PIKACHU and RAICHU know THUNDER WAVE."), 416),
    "erika": ("Leader ERIKA", "Celadon City Gym", (
        "Badge 4 (Rainbow Badge). All Grass, so Fire, Ice and Flying moves are 2x on all three. VILEPLUME knows "
        "SLEEP POWDER and STUN SPORE, and VICTREEBEL knows STUN SPORE."), 417),
    "koga": ("Leader KOGA", "Fuchsia City Gym", (
        "Badge 5 (Soul Badge). All Poison, so Psychic moves are 2x on all four. KOFFING and WEEZING have Levitate, "
        "so Ground moves miss them, and both KOFFING know SELFDESTRUCT."), 418),
    "sabrina": ("Leader SABRINA", "Saffron City Gym", (
        "Badge 6 (Marsh Badge). Bug, Ghost and Dark moves are 2x on KADABRA, MR. MIME and ALAKAZAM. VENOMOTH is "
        "Bug and Poison, so Psychic moves are 2x on it instead."), 420),
    "blaine": ("Leader BLAINE", "Cinnabar Island Gym", (
        "Badge 7 (Volcano Badge). All Fire, so Water, Ground and Rock moves are 2x on all four. Every one of them "
        "knows FIRE BLAST."), 419),
    "giovanni-hideout": ("BOSS GIOVANNI", "Rocket Hideout, Celadon City (B4F)", (
        "No badge. ONIX and RHYHORN are Rock and Ground, so Water and Grass moves are 4x."), 348),
    "giovanni-silph": ("BOSS GIOVANNI", "Silph Co. 11F, Saffron City", (
        "No badge. RHYHORN is Ground and Rock, so Water and Grass moves are 4x. NIDOQUEEN is Poison and Ground."),
        349),
    "giovanni-gym": ("Leader GIOVANNI", "Viridian City Gym", (
        "Badge 8 (Earth Badge). Water and Ice moves are 2x or better on all five, and Electric moves do nothing to "
        "them. Every one of them knows EARTHQUAKE."), 350),
    "rival-lab": ("RIVAL", "Oak's Lab, Pallet Town", (
        "The first fight, as soon as you have your starter. He holds the starter that beats yours."), rivalIds(326)),
    "rival-route22": ("RIVAL", "Route 22, west of Viridian City", "", rivalIds(329)),
    "rival-cerulean": ("RIVAL", "Cerulean City, near the north edge", "", rivalIds(332)),
    "rival-ss-anne": ("RIVAL", "S.S. Anne, 2F corridor, Vermilion City", "", rivalIds(426)),
    "rival-pokemon-tower": ("RIVAL", "Pokemon Tower 2F, Lavender Town", "", rivalIds(429)),
    "rival-silph": ("RIVAL", "Silph Co. 7F, Saffron City", "", rivalIds(432)),
    "rival-route22-late": ("RIVAL", "Route 22, by the Pokemon League gate", "", rivalIds(435)),
    "lorelei": ("Elite Four LORELEI", "Pokemon League, Indigo Plateau", (
        "Water and Ice, but JYNX is Ice and Psychic. Electric and Grass moves are 2x on DEWGONG, CLOYSTER, SLOWBRO "
        "and LAPRAS."), 410),
    "bruno": ("Elite Four BRUNO", "Pokemon League, Indigo Plateau", (
        "Fighting and Rock. Water and Grass moves are 4x on both ONIX. Flying and Psychic moves are 2x on "
        "HITMONCHAN, HITMONLEE and MACHAMP."), 411),
    "agatha": ("Elite Four AGATHA", "Pokemon League, Indigo Plateau", (
        "Ghost and Poison. Normal and Fighting moves do nothing to GENGAR and HAUNTER, and their Levitate makes "
        "Ground moves miss. Psychic, Ghost and Dark moves are 2x on them."), 412),
    "lance": ("Elite Four LANCE", "Pokemon League, Indigo Plateau", (
        "Dragon and Flying. Ice moves are 4x on DRAGONITE and 2x on both DRAGONAIR and AERODACTYL. Electric moves "
        "are 4x on GYARADOS. All five know HYPER BEAM."), 413),
    "champion": ("Champion RIVAL", "Pokemon League, Indigo Plateau", (
        "The last fight of the story, in the Champion's room."), rivalIds(438)),
}


def build(tables: RomTables, key: str) -> dict:
    name, where, note, ids = ENTRIES[key]
    teams = {ids: tables.party(ids)} if isinstance(ids, int) else {s: tables.party(i) for s, i in ids.items()}
    anyId = ids if isinstance(ids, int) else next(iter(ids.values()))
    if isinstance(ids, dict):
        shared = [m["species"] for m in teams[next(iter(ids))] if all(
            any(o["species"] == m["species"] for o in team) for team in teams.values())]
        if shared:
            note += " Whichever starter you took he has " + ", ".join(dict.fromkeys(shared)) + "."
    carried = tables.carried(anyId)
    if carried:
        note += " Carries " + ", ".join(f"{c['count']} {c['name']}" if c["count"] > 1 else c["name"] for c in carried) + "."
    # the ROM trainer ids, every starter's for a rival: the places list finds the objective's trainer by them
    entry = {"name": name, "where": where, "ids": [ids] if isinstance(ids, int) else list(ids.values())}
    entry["items"] = carried
    if isinstance(ids, int):
        return {**entry, "note": note.strip(), "party": teams[ids]}
    return {**entry, "varies_by": "starter", "note": note.strip(), "parties": teams}


def dumps(roster: dict) -> str:
    """trainers.json as it has always been laid out: a move on one line, and the ids."""
    text = json.dumps(roster, indent=2)
    text = re.sub(r'"ids": \[([\d,\s]*)\]', lambda m: f'"ids": [{", ".join(re.findall(r"\d+", m[1]))}]', text)
    text = re.sub(r'\{\s+"name": ("[^"]*"),\s+"id": (\d+),\s+"count": (\d+)\s+\}',
                  r'{ "name": \1, "id": \2, "count": \3 }', text)
    return re.sub(r'\{\s+"name": ("[^"]*"),\s+"pp": (\d+)\s+\}', r'{ "name": \1, "pp": \2 }', text) + "\n"


def withIds(entry: dict, built: dict) -> dict:
    """entry with the ROM's ids and carried items after its where, and everything else as it was: a captured team stays."""
    head = {k: entry[k] for k in ("name", "where") if k in entry}
    return {**head, "ids": built["ids"], "items": built["items"],
            **{k: v for k, v in entry.items() if k not in head and k not in ("ids", "items")}}


def problems(tables: RomTables, roster: dict) -> list:
    """What differs between trainers.json and the ROM, and any rival team without his starter's line."""
    found = []
    for key, (_name, _where, _note, ids) in ENTRIES.items():
        want = build(tables, key)
        if key not in roster:
            found.append(f"{key}: not in trainers.json")
        elif (roster[key].get("party"), roster[key].get("parties")) != (want.get("party"), want.get("parties")):
            found.append(f"{key}: differs from the ROM")
        elif roster[key].get("ids") != want["ids"]:
            found.append(f"{key}: ids differ from the ROM's")
        elif roster[key].get("items") != want["items"]:
            found.append(f"{key}: items differ from the ROM's")
        if isinstance(ids, int):
            continue
        for starter, tid in ids.items():
            holds = next(r for r in RIVAL_ORDER if PLAYER_STARTER[r] == starter)
            line = {tables.speciesName(s) for s in STARTER_LINE[holds]}
            if not {m["species"] for m in tables.party(tid)} & line:
                found.append(f"{key} ({starter}): no Pokemon of the {holds} line")
    return found


def main(argv: list) -> int:
    roms = sorted((HERE.parent.parent / "rom").glob("*.gba"))
    romPath = os.environ.get("ROM") or (str(roms[0]) if roms else "")
    if not romPath:
        print("trainer_dump: no ROM: set $ROM or put one in rom/")
        return 1
    tables = RomTables(romPath)
    roster = json.loads(TRAINER_FILE.read_text(encoding="utf-8"))
    if "--check" in argv:
        found = problems(tables, roster)
        print("\n".join(found) or f"{len(ENTRIES)} entries match the ROM.")
        return 1 if found else 0
    merged = {key: withIds(roster[key], build(tables, key)) if key in roster else build(tables, key)
              for key in ENTRIES}
    TRAINER_FILE.write_text(dumps(merged), encoding="utf-8")
    print(f"{len(merged) - len(roster)} entries added, {len(merged)} in {TRAINER_FILE.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
