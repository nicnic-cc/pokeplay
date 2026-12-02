"""A tile a load script sets on something not read (rommaps.scriptTiles' when None) is left to the live map. From other
maps it keeps the block the live map last had there (RomMaps.kept) until a Load: read as the ROM has it, a plan from
another map walked to Rocket Hideout B4F's barrier, found it shut, and did it again after each exit.

No saved state stands on a map with such a tile (Trainer Tower's lobby, One Island's Pokemon Center), so the test
marks a Vermilion Gym tile undecided and changes it in the live map, as test_changed_tiles does.
deploy/test-box.sh run tests/test_kept_live_tiles.py
"""

import shutil
import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import game
import gametime
import player_ai
import tiles
from conftest import stateCommand
from pathfinder import BLOCKED, WALKABLE_TYPES
from run import Runner

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
GYM, TRAINER_TOWER, COUNTER = (9, 6), (2, 10), (17, 10)  # TrainerTower_Lobby's counter, set on VAR_TEMP_D


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp_path / "m.json", tmp_path / "run.jsonl", tmp_path / "shot.png"
    yield player_ai.PlayerAI(cfg)
    tiles.setChanged({})


def test_a_tile_left_to_the_live_map_keeps_its_live_block_from_the_next_map(ai):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "vermilion_city_gym.ss0", BOX_STATES / "test_vermilion_city_gym.ss0")
    assert stateCommand("LOAD test_vermilion_city_gym") == "OK"
    gametime.sleep(ai.client, 0.5)
    ai.observe()
    pos = vars(game.position(ai.client))
    way = next(w for w in ("Left", "Right", "Up") if tiles.blockedBy((*GYM, pos["x"], pos["y"]), w) is None)  # not the door's way
    x, y = pos["x"] + tiles.STEP[way][0], pos["y"] + tiles.STEP[way][1]
    pf, gym = ai.nav.pf, ai.maps.names[GYM]
    out = next(c for c in pf.connections[gym] if "VermilionCity" in c["toMap"])
    assert TRAINER_TOWER in ai.maps.undecided and COUNTER in ai.maps.undecided[TRAINER_TOWER]
    ai.maps.undecided[GYM].add((x, y))
    try:
        width, _, at = struct.unpack("<iiI", ai.client.peek(tiles.LIVE_MAP, 12))
        cell = at + 2 * ((y + 7) * width + x + 7)
        block = int.from_bytes(ai.client.peek(cell, 2), "little") | 0xC00
        ai.client.send(f"POKE|{cell:08X}|{block.to_bytes(2, 'little').hex()}")
        ai.observe()

        result = ai.nav.goToTile(out["toMap"], tuple(out["toTile"]))
        assert result["status"] == "arrived", result
        ai.observe()
        assert dict(tiles.changed(*GYM)).get((x, y)) == block
        assert pf.tileData[gym]["tiles"][y][x] == BLOCKED
        assert COUNTER not in dict(tiles.changed(*TRAINER_TOWER))  # never visited: the ROM's block

        Runner(ai, states=BOX_STATES).loaded("test_vermilion_city_gym")
        ai.observe()
        assert (x, y) not in dict(tiles.changed(*GYM))
        assert pf.tileData[gym]["tiles"][y][x] in WALKABLE_TYPES
    finally:
        ai.maps.undecided[GYM].discard((x, y))
        ai.maps.loaded()
