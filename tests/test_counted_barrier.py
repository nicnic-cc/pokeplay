"""A load script's setmetatile decided by a var the script counts itself (rommaps._loadWalk): Rocket Hideout B4F's
barrier stands until both door grunts are beaten, Seafoam B4F's water calms once both boulders are down. Left
unpainted, the barrier was open from every other map and goto BOSS GIOVANNI walked to it twice.

The sweep reads only the ROM. The plan loads hideout_b4f_pacing: deploy/test-box.sh run tests/test_counted_barrier.py
"""

import itertools
import shutil
import struct
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/mGBA")]
import gametime
import offmap
import rommaps
import tiles
from conftest import stateCommand
from mgba_client import MGBAClient
from pathfinder import Pathfinder

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
B3F, B4F, SEAFOAM_B4F = (1, 44), (1, 45), (1, 87)
GRUNTS = (rommaps.TRAINER_FLAGS + 366, rommaps.TRAINER_FLAGS + 367)  # TRAINER_TEAM_ROCKET_GRUNT_16, _17
BOULDERS = (76, 77)  # FLAG_HIDE_SEAFOAM_B4F_BOULDER_1, _2
BARRIER = {(17, 12), (18, 12), (17, 13), (18, 13), (17, 14), (18, 14)}
GIOVANNI = (19, 5)  # the tile below him: he faces down


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


@pytest.mark.noemu
def test_onlyUnreadVarsLeaveATileUnpainted(maps):
    """Every map: a load script's tile is left to the live map only where something outside the script decides it."""
    unpainted = {maps.names[at].split("-", 2)[2] for at in maps.names
                 if any(when is None for *_, when in rommaps.scriptTiles(maps.rom, *at))}
    assert unpainted == {"TrainerTower_Lobby", "OneIsland_PokemonCenter_1F"}
    for at, tiles_, flags in ((B4F, BARRIER, GRUNTS), (SEAFOAM_B4F, {(12, 14), (13, 14)}, BOULDERS)):
        found = rommaps.scriptTiles(maps.rom, *at)
        assert {tile for tile, *_ in found} == tiles_
        assert all({c[0] for c in when} == set(flags) for *_, when in found), found


def _flagsAndVars(name: str) -> tuple[set, dict]:
    """The set flags and the save's vars in tests/states/NAME.ss0, as player_ai reads them for show()."""
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    with MGBAClient() as client:
        gametime.sleep(client, 0.5)
        flags = {int(f, 16) for f in client.flags(0, 0x8FF).get("set", [])}
        saveBlock = int.from_bytes(client.peek(offmap.SAVE_BLOCK1_PTR, 4), "little")
        raw = client.peek(saveBlock + rommaps.VARS_AT, 0x200)
    return flags, {0x4000 + i: v for i, v in enumerate(struct.unpack("<256H", raw))}


def test_planToGiovanniWaitsForBothGrunts(maps):
    """From B3F, a plan to Giovanni on B4F finds no route while either door grunt is unbeaten: the run's walk went
    to the barrier's foot and said no_route there, twice. The flags are hideout_b4f_pacing's, both grunt flags
    set or cleared by the test."""
    flags, vars = _flagsAndVars("hideout_b4f_pacing")
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    b3f, b4f = maps.names[B3F], maps.names[B4F]
    start = tuple(next(c for c in pf.connections[b3f] if c["toMap"] == b4f)["fromTile"])
    try:
        for beaten in itertools.product((False, True), repeat=2):
            maps.show(pf, (flags - set(GRUNTS)) | {f for f, on in zip(GRUNTS, beaten) if on}, vars)
            pf._reachCache = {}
            plan = pf.planToTile(b3f, start, b4f, GIOVANNI)
            assert plan["found"] == all(beaten), (beaten, plan.get("reason"))
    finally:
        maps.show(pf, set())
        tiles.setChanged({})
