"""READ batches ranges into one frame cut, and PARITY returns that blob with the legacy GAME_STATE
from the same frame.

Runs against a test box's emulator: deploy/test-box.sh run tests/test_read_protocol.py
"""

import shutil
import struct
import sys
from pathlib import Path

import pytest

sys.path[:0] = ["/app", "/app/mGBA", str(Path(__file__).parent)]
from conftest import stateCommand
from mgba_client import MGBAClient, MGBAError

PTR_SAVEBLOCK1 = 0x03005008
SCRATCH = 0x0203FFF0  # near the end of EWRAM, for the null-pointer test only
STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")


@pytest.fixture(scope="module")
def client():
    shutil.copy(STATES / "bedroom.ss0", BOX_STATES / "test_bedroom.ss0")
    assert stateCommand("LOAD test_bedroom") == "OK"
    with MGBAClient() as open_client:
        yield open_client


def test_read_matches_peek(client):
    assert client.read(["02000000:40"]) == client.peek(0x02000000, 0x40)


def test_read_keeps_spec_order(client):
    want = client.peek(0x02000100, 4) + client.peek(0x02000200, 8)
    assert client.read(["02000100:4", "02000200:8"]) == want


def test_read_follows_a_pointer(client):
    (base,) = struct.unpack("<I", client.peek(PTR_SAVEBLOCK1, 4))
    assert base
    assert client.read([f"@{PTR_SAVEBLOCK1:08X}:10:20"]) == client.peek(base + 0x10, 0x20)


def test_read_rejects_a_rom_range(client):
    with pytest.raises(MGBAError):
        client.read(["08000000:4"])


def test_read_rejects_a_null_pointer(client):
    saved = client.peek(SCRATCH, 4)
    client.send(f"POKE|{SCRATCH:08X}|00000000")
    try:
        with pytest.raises(MGBAError):
            client.read([f"@{SCRATCH:08X}:0:4"])
    finally:
        client.send(f"POKE|{SCRATCH:08X}|{saved.hex()}")


def test_read_rejects_more_than_the_cap(client):
    with pytest.raises(MGBAError):
        client.read(["02000000:4000"] * 5)  # 80 KiB


def test_read_rejects_a_long_request(client):
    with pytest.raises(MGBAError):
        client.read(["02000000:1"] * 200)  # over 1 KiB of spec line


def test_parity_returns_the_blob_and_the_state(client):
    blob, state = client.parity(["02000000:40"])
    assert blob == client.peek(0x02000000, 0x40)
    assert state["game"]
