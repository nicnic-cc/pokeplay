"""Decode the player, party and bag from golden READ blobs and compare them with the legacy GAME_STATE, no emulator.

Capture or refresh the blobs in a test box: docker exec -w /repo pp-test-1 python3 tests/capture_blobs.py
Then: deploy/test-box.sh run tests/test_game_snapshot.py
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path[:0] = ["/app", "/app/mGBA", str(Path(__file__).parent)]
import addresses
import game

HERE = Path(__file__).parent
REPO = HERE.parent
BLOBS = HERE / "states" / "blobs"
STATES = sorted(path.stem for path in (HERE / "states").glob("*.ss0"))
PLAYER_FIELDS = ("name", "trainer_id", "money", "badges", "badge_names", "map_bank", "map_number", "x", "y")
POCKETS = ("items", "key_items", "poke_balls", "tms_hms", "berries")


@pytest.fixture(scope="module")
def rom() -> bytes:
    path = os.environ.get("ROM")
    if not path or not Path(path).is_file():
        found = sorted((REPO / "rom").glob("*.gba"))
        if not found:
            pytest.skip("no ROM in rom/")
        path = str(found[0])
    return Path(path).read_bytes()


def captured(state: str) -> tuple[bytes, dict]:
    blob, legacy = BLOBS / f"{state}.read.bin", BLOBS / f"{state}.state.json"
    if not blob.exists() or not legacy.exists():
        pytest.skip(f"no golden blob for {state}: run tests/capture_blobs.py {state}")
    return blob.read_bytes(), json.loads(legacy.read_text())


def fieldsOf(player: game.Player) -> dict:
    return {name: list(getattr(player, name)) if name == "badge_names" else getattr(player, name)
            for name in PLAYER_FIELDS}


def statsOf(stats: game.Stats) -> dict:
    return {"hp": stats.hp, "attack": stats.attack, "defense": stats.defense, "speed": stats.speed,
            "sp_atk": stats.sp_attack, "sp_def": stats.sp_defense}


def monOf(mon: game.Pokemon) -> dict:
    return {
        "species": mon.species, "species_id": mon.species_id, "nickname": mon.nickname,
        "level": mon.level, "nature": mon.nature, "ability": mon.ability,
        "type1": mon.types[0], "type2": mon.types[1], "held_item": mon.held_item,
        "status": mon.status, "is_egg": mon.is_egg, "friendship": mon.friendship,
        "experience": mon.experience, "pokerus": mon.pokerus, "hp": mon.hp, "max_hp": mon.max_hp,
        "attack": mon.stats.attack, "defense": mon.stats.defense, "speed": mon.stats.speed,
        "sp_attack": mon.stats.sp_attack, "sp_defense": mon.stats.sp_defense,
        "moves": [{"name": m.name, "id": m.id, "pp": m.pp, "pp_up": m.pp_up} for m in mon.moves],
        "evs": statsOf(mon.evs), "ivs": statsOf(mon.ivs),
    }


def bagOf(bag: game.Bag) -> dict:
    return {name: [{"name": i.name, "id": i.id, "quantity": i.quantity, "battle_usage": i.battle_usage}
                    for i in getattr(bag, name)] for name in POCKETS}


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_player_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert snapshot.rom == legacy["game"]
    assert fieldsOf(snapshot.player) == {name: legacy["player"][name] for name in PLAYER_FIELDS}
    assert snapshot.player.facing in (None, *game.FACING_NAMES.values())


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_party_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert [monOf(mon) for mon in snapshot.party] == legacy["party"]


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_bag_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert bagOf(snapshot.bag) == legacy["bag"]


@pytest.mark.noemu
def test_snapshot_specs_cover_every_migrated_section():
    assert {"player", "trainer", "money", "security_key", "flags", "objects",
            "party_count", "party", "bag"} <= addresses.SNAPSHOT_SPECS.keys()
    assert {"player", "party", "bag"} <= game.MIGRATED
    lengths = [int(spec.rsplit(":", 1)[1], 16) for spec in addresses.SNAPSHOT_SPECS.values()]
    assert sum(lengths) <= 64 * 1024
    assert len(",".join(addresses.specs())) <= 1024
