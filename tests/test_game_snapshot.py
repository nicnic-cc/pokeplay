"""Decode the player from golden READ blobs and compare it with the legacy GAME_STATE, with no emulator.

Capture or refresh the blobs in a test box: docker exec -w /repo pp-test-1 python3 tests/capture_blobs.py
Then: deploy/test-box.sh run tests/test_game_snapshot.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path[:0] = ["/app", "/app/mGBA", str(Path(__file__).parent)]
import addresses
import game

HERE = Path(__file__).parent
BLOBS = HERE / "states" / "blobs"
STATES = sorted(path.stem for path in (HERE / "states").glob("*.ss0"))
FIELDS = ("name", "trainer_id", "money", "badges", "badge_names", "map_bank", "map_number", "x", "y")


def captured(state: str) -> tuple[bytes, dict]:
    blob, legacy = BLOBS / f"{state}.read.bin", BLOBS / f"{state}.state.json"
    if not blob.exists() or not legacy.exists():
        pytest.skip(f"no golden blob for {state}: run tests/capture_blobs.py {state}")
    return blob.read_bytes(), json.loads(legacy.read_text())


def fieldsOf(player: game.Player) -> dict:
    return {name: list(getattr(player, name)) if name == "badge_names" else getattr(player, name) for name in FIELDS}


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_player_matches_the_legacy_state(state):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, legacy.get("game", ""), legacy)
    assert snapshot.rom == legacy["game"]
    assert fieldsOf(snapshot.player) == {name: legacy["player"][name] for name in FIELDS}
    assert snapshot.player.facing in (None, *game.FACING_NAMES.values())


@pytest.mark.noemu
def test_snapshot_specs_cover_the_player_decoder():
    assert {"player", "trainer", "money", "security_key", "flags", "objects"} <= addresses.SNAPSHOT_SPECS.keys()
    lengths = [int(spec.rsplit(":", 1)[1], 16) for spec in addresses.SNAPSHOT_SPECS.values()]
    assert sum(lengths) <= 64 * 1024
    assert len(",".join(addresses.specs())) <= 1024
