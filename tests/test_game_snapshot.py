"""Decode the player, party, bag, flags, vars, battle, screen, dialog and objects from golden READ blobs, no emulator.

Each is compared with what the legacy readers report for the same state: GAME_STATE, FLAGS, readVars, SCREEN,
DIALOG and the object table.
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
SHORT_FLAGS = json.loads((REPO / "harness" / "flag_ids.json").read_text())["short"]
PLAYER_FIELDS = ("name", "trainer_id", "money", "badges", "badge_names", "map_bank", "map_number", "x", "y")
SCREEN_FIELDS = ("callback1", "callback2", "saved_callback", "main_state", "in_battle", "held_keys")
OBJECT_FIELDS = ("local_id", "x", "y", "facing", "sprite", "active")
POCKETS = ("items", "key_items", "poke_balls", "tms_hms", "berries")
STAT_STAGES = ("attack", "defense", "speed", "sp_attack", "sp_defense", "accuracy", "evasion")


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


def screenOf(screen: game.Screen) -> dict:
    return {name: list(getattr(screen, name)) if name == "held_keys" else getattr(screen, name)
            for name in SCREEN_FIELDS}


def objectsOf(objects: tuple[game.ObjectEvent, ...]) -> list:
    return [{name: getattr(o, name) for name in OBJECT_FIELDS} for o in objects if o.active]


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


def battleMonOf(mon: game.BattleMon) -> dict:
    return {
        "species": mon.species, "species_id": mon.species_id, "nickname": mon.nickname,
        "level": mon.level, "hp": mon.hp, "max_hp": mon.max_hp,
        "attack": mon.attack, "defense": mon.defense, "speed": mon.speed,
        "sp_attack": mon.sp_attack, "sp_defense": mon.sp_defense,
        "type1": mon.type1, "type2": mon.type2, "ability": mon.ability,
        "held_item": mon.held_item, "status": mon.status,
        "stat_stages": {name: getattr(mon.stat_stages, name) for name in STAT_STAGES},
        "moves": [{"name": m.name, "id": m.id, "pp": m.pp} for m in mon.moves],
    }


def battlerOf(battler: game.Battler) -> dict:
    out = {"battler": battler.battler, "party_index": battler.party_index, "absent": battler.absent}
    if battler.mon is not None:
        out.update(battleMonOf(battler.mon))
    if battler.chosen_move is not None:
        out["chosen_move"] = battler.chosen_move
    if battler.chosen_target is not None:
        out["chosen_target"] = battler.chosen_target
    return out


def battleOf(battle: game.Battle) -> dict:
    """The battle as the legacy GAME_STATE writes it, which leaves out every field that has no value."""
    out = {}
    if battle.player_active is not None:
        out["player_active"] = battleMonOf(battle.player_active)
    if battle.enemy_active is not None:
        out["enemy_active"] = battleMonOf(battle.enemy_active)
    if battle.double:
        out["double"] = True
        out["asking"] = battle.asking
        out["battlers"] = [battlerOf(battler) for battler in battle.battlers]
    return out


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
@pytest.mark.parametrize("state", STATES)
def test_flags_match_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert snapshot.flags == frozenset(legacy["set_flags"])
    named = {name: any(flag in snapshot.flags for flag in ids) for name, ids in SHORT_FLAGS.items()}
    assert named == legacy["flags"]


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_vars_match_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert snapshot.vars == {int(i): value for i, value in legacy["vars"].items()}


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_battle_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    if not legacy["in_battle"]:
        assert snapshot.battle is None
        return
    assert snapshot.battle is not None
    assert battleOf(snapshot.battle) == legacy["battle"]
    assert [monOf(mon) for mon in snapshot.battle.enemy_party] == legacy["enemy_party"]
    assert len(snapshot.battle.enemy_party) == legacy["enemy_party_count"]


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_screen_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    assert screenOf(snapshot.screen) == {name: legacy["screen"][name] for name in SCREEN_FIELDS}
    assert snapshot.screen.task_fingerprint == legacy["screen"]["task_fingerprint"]


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_dialog_matches_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    old = legacy["dialog"]
    assert snapshot.dialog is not None
    assert snapshot.dialog.text == old["text"]
    assert snapshot.dialog.active == old["active"]
    assert snapshot.dialog.placeholders == old["placeholders"]
    assert snapshot.dialog.pages == (old["page_breaks"] + old["scrolls"] + 1 if old["active"] else 0)


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_objects_match_the_legacy_state(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    expected = [{**o, "facing": None if o["facing"] == "?" else o["facing"]} for o in legacy["objects"]]
    assert objectsOf(snapshot.objects) == expected


@pytest.mark.noemu
def test_snapshot_specs_cover_every_migrated_section():
    assert {"player", "trainer", "money", "security_key", "flags", "vars", "objects", "gmain", "gtasks",
            "dialog_text", "party_count", "party", "bag", "enemy_party", "battle_mons", "battle_type_flags",
            "battler_party_indexes", "absent_battlers", "battle_input", "chosen_moves",
            "battle_struct"} <= addresses.SNAPSHOT_SPECS.keys()
    assert {"player", "party", "bag", "flags", "vars", "battle", "screen", "objects"} <= game.MIGRATED
    lengths = [int(spec.rsplit(":", 1)[1], 16) for spec in addresses.SNAPSHOT_SPECS.values()]
    assert sum(lengths) <= 64 * 1024
    assert len(",".join(addresses.specs())) <= 1024
