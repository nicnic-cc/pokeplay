"""WHERE YOU ARE says when the player stands on a warp, which the screen's @ hides: its word, where it leads and the
step that takes it, by the one rule the screen's D mark uses.

ROM-only, and live on tests/states/hideout_b4f_pacing (Rocket Hideout B3F (15, 18), the stairs down to B4F, whose
behaviour 0x6F is taken by a step left). deploy/test-box.sh run tests/test_on_warp.py
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import tiles

ARROWS_AND_STAIRS = {0x62, 0x63, 0x64, 0x65, 0x6C, 0x6D, 0x6E, 0x6F}


@pytest.mark.noemu
def test_every_warp_drawn_d_is_named_and_no_other():
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    rom = roms[0].read_bytes()
    named = unnamed = 0
    for bank, number in tiles.allMaps(rom):
        layout = tiles.layoutNow(rom, bank, number)
        for warp in tiles.mapEvents(rom, bank, number)["warps"]:
            here = layout.get(warp["tile"])
            got = tiles.warpAt(rom, bank, number, warp["tile"])
            if here is None or tiles._mark(*here) != "D":
                assert got is None, (bank, number, warp)
                unnamed += 1
                continue
            named += 1
            assert got and got["word"], (bank, number, warp)
            assert (got["toMap"] is None) == (warp["toMap"] == tiles.DYNAMIC_WARP), (bank, number, warp, got)
            assert (got["step"] is not None) == (here[1] in ARROWS_AND_STAIRS), (bank, number, warp, got)
    assert named and unnamed, (named, unnamed)


def test_the_stairs_under_the_player_are_said_until_a_step_off():
    from one_turn import loadState, newPlayer, play

    ai = newPlayer()
    loadState(ai, "hideout_b4f_pacing")
    obs = ai.observe()
    assert obs.fix is not None and tuple(obs.fix["tile"]) == (15, 18)
    said = obs._situation()
    assert "You are standing on the stairs to Rocket Hideout B 4F. A step left takes them." in said, said

    ram = ai.nav._ramPos(obs.state)
    assert ram is not None
    layout = tiles.layoutNow(tiles._rom(), ram[0], ram[1])
    way = next(d for d, (dx, dy) in tiles.STEP.items() if d != "Left" and not layout[ram[2] + dx, ram[3] + dy][0]
               and tiles._mark(*layout[ram[2] + dx, ram[3] + dy]) != "D")
    play(ai, ["move", way.lower(), "1"])
    obs = ai.observe()

    assert obs.fix is not None and obs.fix["mapName"] == "1-44-RocketHideout_B3F" and tuple(obs.fix["tile"]) != (15, 18)
    assert "You are standing on" not in obs._situation()
