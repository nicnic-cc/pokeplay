"""The backend switch, and the shadow log's evidence that Python and Lua agree.

Golden blobs need no emulator. The live shadow read (FLAGS, vars, SCREEN, object table) runs one saved state
per kind in a test box: deploy/test-box.sh run tests/test_parity.py
"""

import dataclasses
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path[:0] = ["/app", "/app/mGBA", str(Path(__file__).parent)]
import addresses
import game
import gametime
import player_ai
import run
from conftest import stateCommand
from mgba_client import MGBAClient

HERE = Path(__file__).parent
REPO = HERE.parent
BLOBS = HERE / "states" / "blobs"
STATES = sorted(path.stem for path in (HERE / "states").glob("*.ss0"))
BOX_STATES = Path("/data/states")
# One state per kind the snapshot must decode. Each load costs about a second.
SHADOW_STATES = ("bedroom", "battle_action_menu", "double_first_asked", "nurse_yesno", "pc_boxed")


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


@pytest.mark.noemu
@pytest.mark.parametrize("state", STATES)
def test_golden_states_agree_section_for_section(state, rom):
    blob, legacy = captured(state)
    snapshot = game.decode(blob, addresses, rom, legacy)
    mismatches, checked = game.compare(snapshot, legacy)
    assert mismatches == []
    assert checked == len(game.SECTIONS)


@pytest.mark.noemu
def test_shadow_log_records_a_seeded_mismatch(rom):
    blob, legacy = captured(STATES[0])
    snapshot = game.decode(blob, addresses, rom, legacy)
    changed = dataclasses.replace(snapshot, player=dataclasses.replace(
        snapshot.player, money=snapshot.player.money + 1))
    record = game.parity_record(12, changed, legacy)
    assert record["turn"] == 12
    assert record["checked"] == len(game.SECTIONS)
    (mismatch,) = record["mismatches"]
    assert mismatch["section"] == "player"
    assert mismatch["old"]["money"] == legacy["player"]["money"]
    assert mismatch["new"]["money"] == legacy["player"]["money"] + 1


@pytest.mark.noemu
def test_write_parity_writes_one_line_a_turn(tmp_path, rom):
    blob, legacy = captured(STATES[0])
    snapshot = game.decode(blob, addresses, rom, legacy)
    log = tmp_path / "run.jsonl"
    for turn in (1, 2):
        game.write_parity(log, game.parity_record(turn, snapshot, legacy))
    lines = [json.loads(line) for line in (tmp_path / "parity.jsonl").read_text().splitlines()]
    assert [line["turn"] for line in lines] == [1, 2]
    assert all(line["mismatches"] == [] for line in lines)
    assert all(line["checked"] == len(game.SECTIONS) for line in lines)
    assert all(line["time"] for line in lines)


@pytest.mark.noemu
def test_backend_defaults_to_legacy(monkeypatch):
    monkeypatch.delenv("GAME_BACKEND", raising=False)
    args = run.parseArgs(["--model", "m", "--ollama-host", "h"])
    assert player_ai.buildConfig(args).gameBackend == "legacy"


@pytest.mark.noemu
@pytest.mark.parametrize("backend", ("legacy", "shadow", "new"))
def test_game_backend_env_reaches_the_config(monkeypatch, backend):
    monkeypatch.setenv("GAME_BACKEND", backend)
    args = run.parseArgs(["--model", "m", "--ollama-host", "h"])
    assert player_ai.buildConfig(args).gameBackend == backend


@pytest.mark.noemu
def test_new_needs_every_section_migrated(monkeypatch):
    game.require_migrated()
    monkeypatch.setattr(game, "MIGRATED", game.MIGRATED - {"bag"})
    with pytest.raises(RuntimeError, match="bag"):
        game.require_migrated()


@pytest.mark.parametrize("state", SHADOW_STATES)
def test_shadow_agrees_with_the_live_legacy_reads(state, rom):
    source = HERE / "states" / f"{state}.ss0"
    if not source.exists():
        pytest.skip(f"no saved state {state}")
    shutil.copy(source, BOX_STATES / f"test_{state}.ss0")
    assert stateCommand(f"LOAD test_{state}") == "OK"
    with MGBAClient() as client:
        client.load_addrs({"gStringVar4": addresses.GSTRINGVAR4, "gTasks": addresses.GTASKS})
        gametime.sleep(client, 0.5)
        snapshot, legacy = game.read_with_legacy(client, addresses, rom)
    mismatches, checked = game.compare(snapshot, legacy)
    assert mismatches == []
    assert checked == len(game.SECTIONS)
