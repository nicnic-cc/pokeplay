"""The runner refuses any ROM but LeafGreen (U) v1.1 by its header (run.py romProblem).

Runs in a test box, on its $ROM: deploy/test-box.sh run tests/test_rom.py
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "vendor" / "aiPlaysPokemon"))
import run


def test_leafgreen_v11_plays():
    assert run.romProblem(os.environ["ROM"]) is None


@pytest.mark.parametrize("offset,patch", [(0xBC, b"\x00"), (0xAC, b"BPRE")], ids=["v1.0", "firered"])
def test_another_rom_stops_the_runner_and_says_why(tmp_path, monkeypatch, capsys, offset, patch):
    rom = bytearray(Path(os.environ["ROM"]).read_bytes()[:0x200])
    rom[offset:offset + len(patch)] = patch
    other = tmp_path / "other.gba"
    other.write_bytes(rom)
    monkeypatch.setenv("ROM", str(other))

    assert run.main(["--model", "m", "--ollama-host", "http://127.0.0.1:1"]) == run.ROM_REFUSED
    assert "not LeafGreen (U) v1.1" in capsys.readouterr().out
