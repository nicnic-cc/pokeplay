"""Tiles the game draws solid over open ROM ground (a load script's barrier): a refused step and a goto they shut name
what is drawn there (tiles.DRAWN), never only "something solid" or "no route found".

The sweep reads only the ROM; the hideout test loads tests/states/hideout_b4f_pacing (Rocket Hideout B3F (15, 18),
door grunts 16 and 17 not both beaten, so B4F's barrier stands). deploy/test-box.sh run tests/test_drawn_tiles.py
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "harness"))
import rommaps
import tiles

B3F, B4F = "1-44-RocketHideout_B3F", "1-45-RocketHideout_B4F"
DOOR_GRUNTS = {366, 367}  # TRAINER_TEAM_ROCKET_GRUNT_16 and _17: RocketHideout_B4F_OnLoad counts both


@pytest.mark.noemu
def test_every_tile_a_load_script_draws_solid_has_a_word():
    """Every map in the ROM: each tile a load script draws solid where the ROM layout is open has a DRAWN word,
    and none is "barrier", which means a one-way edge in a refused step and on the screen."""
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    rom = roms[0].read_bytes()
    drawn, missing = 0, []
    for bank, number in tiles.allMaps(rom):
        layout = tiles._layout(rom, bank, number)
        for tile, block, _ in rommaps.scriptTiles(rom, bank, number):
            if block & 0xC00 and not layout[tile][0]:
                drawn += 1
                if not tiles.drawnWord(rom, bank, number, block):
                    missing.append((bank, number, tile, hex(block & 0x3FF)))
    assert drawn and not missing, missing
    assert not [w for words in tiles.DRAWN.values() for w in words.values() if "barrier" in w]


def test_the_hideout_barrier_is_named():
    from one_turn import loadState, newPlayer
    ai = newPlayer()
    loadState(ai, "hideout_b4f_pacing")
    obs = ai.observe()
    assert not DOOR_GRUNTS <= (ai.nav.beatenTrainers() or set())
    bank, number = rommaps.need().maps[B4F]

    assert tiles.blockedBy((bank, number, 18, 14), "Up") == f"hit {tiles.CLOSED_GATE}"

    pf = ai.nav.pf
    giovanni = next((c, r) for entries in pf.objectIndex.values() for m, c, r, name in entries
                    if m == B4F and name == "BOSS GIOVANNI")
    found = rommaps.need().blockers(pf, B3F, tuple(obs.fix["tile"]), B4F, giovanni,
                                    capabilities=ai.nav.inferCapabilities(obs.state), warpStack=[], interact=True)
    gate = [t for m, t, _ in found if m == B4F and 17 <= t[0] <= 18 and 12 <= t[1] <= 13]
    assert len(gate) == 1, found  # one barrier drawn over four tiles is one thing
    assert any(e.get("objective") and e.get("blocked") for e in obs.destinations), "the report names no blocker"
