"""teach.py's pick: for an HM a party member with a free slot comes before a stronger one that would have to drop a
move, and one the ROM won't let learn it comes last. The party is invented; the tables are the ROM's.

Needs the ROM, no emulator: deploy/test-box.sh run tests/test_teach.py
"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness/battle", ROOT / "harness/locationTracking", ROOT / "harness/mGBA"):
    sys.path.insert(0, str(p))
import teach
from move_learn import MoveBook

pytestmark = pytest.mark.noemu


def mon(nick, species, speciesId, level, types, moves):
    return {"nickname": nick, "species": species, "species_id": speciesId, "level": level,
            "type1": types[0], "type2": types[-1], "moves": [{"id": i, "name": n} for i, n in moves]}


PARTY = [
    mon("MOSS", "VENUSAUR", 3, 36, ("Grass", "Poison"),
        [(75, "RAZOR LEAF"), (79, "SLEEP POWDER"), (73, "LEECH SEED"), (22, "VINE WHIP")]),
    mon("FLAP", "ZUBAT", 41, 9, ("Poison", "Flying"), [(141, "LEECH LIFE"), (310, "ASTONISH")]),
    mon("PEBBLE", "SANDSHREW", 27, 10, ("Ground",), [(10, "SCRATCH"), (111, "DEFENSE CURL")]),
]


def test_an_hm_goes_to_a_free_slot_before_the_strongest_battler():
    roms = sorted((ROOT / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    os.environ.setdefault("ROM", str(roms[0]))
    ranked = teach.candidates(MoveBook.load(), PARTY, teach.HM01)
    assert [(c["slot"], c["free"], c["why"]) for c in ranked] == [
        (2, True, ""), (0, False, ""), (1, True, "cannot learn CUT")]
    assert ranked[1]["forget"]  # the full one still names the move it would drop


NIDORINO = mon("NIB", "NIDORINO", 33, 33, ("Poison",), [(24, "DOUBLE KICK"), (40, "POISON STING")])
MOON, FIRE = {"id": 94, "name": "MOON STONE"}, {"id": 95, "name": "FIRE STONE"}


@pytest.mark.parametrize("seen, owned, stones, named, notNamed", [
    ({115: "KANGASKHAN", 143: "SNORLAX", 16: "PIDGEY"}, {}, [], ["`catch kangaskhan` (Safari Zone East)", "SNORLAX"],
     ["catch snorlax", "PIDGEY", "TAUROS", "after evolving"]),
    ({115: "KANGASKHAN"}, {115: "KANGASKHAN"}, [], ["KANGASKHAN"], ["catch kangaskhan"]),  # bag refuses a ball at an owned foe
    ({16: "PIDGEY"}, {}, [FIRE], [], ["PIDGEY", "catch", "after evolving"]),  # a stone that doesn't fit says nothing
    # NIDOKING learns SURF: the stone in the bag is named, though the model never saw a NIDOKING
    ({}, {}, [MOON], [("2. NIB (NIDORINO) Lv33 can learn it after evolving with your MOON STONE: `bag moon stone 2`, "
                       "then `teach surf 2`.")], ["NIDOKING"]),
])
def test_an_hm_nobody_can_learn_names_only_seen_kinds_that_can(seen, owned, stones, named, notNamed):
    roms = sorted((ROOT / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    os.environ.setdefault("ROM", str(roms[0]))
    state = {"party": [PARTY[1], NIDORINO], "bag": {"tms_hms": [{"id": teach.HM01 + 2, "name": "HM03"}], "items": stones}}
    text = teach.block(MoveBook.load(), state, seen, owned, {"KANGASKHAN": "Safari Zone East"}.get)
    assert all(words in text for words in named) and not any(words in text for words in notNamed), text
