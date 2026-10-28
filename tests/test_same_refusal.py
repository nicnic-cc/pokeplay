"""player_ai.sameRefusal: the loop net for one step refused again and again, whatever the command's words.

Runs against a test box's emulator: deploy/test-box.sh run tests/test_same_refusal.py
"""

import shutil
import socket
import sys
from pathlib import Path

sys.path.insert(0, "/app")
import gametime
import player_ai
from mgba_client import MGBAClient

STATES = Path(__file__).parent / "states"
BOX_STATES = Path("/data/states")


def load(name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(f"LOAD test_{name}\n".encode())
        assert s.recv(200).decode().strip() == "OK"
    with MGBAClient() as client:
        gametime.sleep(client, 0.5)


def test_a_step_refused_by_reworded_moves_is_said(tmp_path, monkeypatch):
    """The Game Corner: `move right N` into the same solid tile, N changing each turn, so no two commands matched."""
    load("game_corner_prize_noroute")  # (17, 11), solid to the right
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.screenshotPath = tmp_path / "memories.json", tmp_path / "screenshot.png"
    ai = player_ai.PlayerAI(cfg)
    replies = iter([["1"], ["2"], ["3"], ["4"], ["1"]])
    monkeypatch.setattr(ai.brain, "decide", lambda *a, **k: ("move", ["right", *next(replies)], ""))
    for _ in range(player_ai.Config.answerRepeats):
        assert "walked 0 of" in ai.step()["result"]
    ai.step()
    assert "step right from tile (17, 11)" in ai.lastReport and "4 different commands" in ai.lastReport, ai.lastReport
