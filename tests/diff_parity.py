"""Diff the model's report and the page's /state between the legacy reads and the snapshot, on every saved state.

In a test box, from the repo root:
    docker exec -w /repo pp-test-1 python3 tests/diff_parity.py [STATE ...]
Each state is observed once by the snapshot path. Its report renders twice, with the legacy state and screen from
the same read and with the snapshot's; two separate runs would read the live object table a frame apart.
The page body is built by both paths. The play time is left out of /state: it advances between any two reads.
Every differing state prints its diff, and the exit code is 1.
"""

import argparse
import copy
import difflib
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = ["/app", "/app/mGBA", "/app/locationTracking", "/app/battle", str(HERE), "/repo/web"]
import game
import gametime
import live
import player_ai
from conftest import emulatorLock, stateCommand
from mgba_client import MGBAClient

STATES, BOX_STATES = HERE / "states", Path("/data/states")


def load(name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    with MGBAClient() as client:
        gametime.sleep(client, 0.5)


def newPlayer(backend: str, tmp: Path) -> player_ai.PlayerAI:
    cfg = player_ai.Config()
    cfg.gameBackend = backend
    cfg.memoriesPath, cfg.logPath = tmp / f"{backend}.json", tmp / f"{backend}.jsonl"
    cfg.screenshotPath = tmp / f"{backend}.png"
    return player_ai.PlayerAI(cfg)


def sameFrame(state: str, ai: player_ai.PlayerAI) -> tuple[str, str]:
    """(legacy report, snapshot report) from one observation, swapping only the state and screen it renders.

    Two separate runs read the live object table a frame apart, and a wandering NPC then stands one tile over.
    Sharing every other observation field keeps that motion out of a comparison of the backend's own facts.
    """
    load(state)
    ai.nav.loaded()  # this player saw another game a moment ago
    obs = ai.observe()
    snapshot, legacy = game.read_with_legacy(ai.client, rom=ai.maps.rom)
    oldObs, newObs = copy.copy(obs), copy.copy(obs)
    oldObs.state, oldObs.screen = legacy, legacy["screen"]
    newObs.state, newObs.screen = game.state_view(snapshot), game.screen_view(snapshot)
    return oldObs.render(ai.cfg, []), newObs.render(ai.cfg, [])


def page(state: str) -> tuple[dict, dict]:
    """(legacy, snapshot) /state bodies from one connection: the game does not move between them."""
    load(state)
    with MGBAClient() as client:
        return live.dashStateFor(client, "legacy"), live.dashStateFor(client, "new")


def withoutPlayTime(pageState: dict) -> dict:
    player = {**pageState.get("player", {})}
    player.pop("play_time", None)
    return {**pageState, "player": player}


def diff(state: str, ai: player_ai.PlayerAI) -> list[str]:
    old, new = sameFrame(state, ai)
    found = []
    if old != new:
        found.append("report differs:\n" + "\n".join(difflib.unified_diff(
            old.splitlines(), new.splitlines(), "legacy", "new", lineterm="", n=2)))
    oldPage, newPage = page(state)
    if withoutPlayTime(oldPage) != withoutPlayTime(newPage):
        found.append(f"/state differs:\n--- legacy ---\n{oldPage}\n--- new ---\n{newPage}")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Diff legacy against the snapshot on saved states.")
    parser.add_argument("states", nargs="*", help="names in tests/states without .ss0; default every one")
    args = parser.parse_args()
    states = args.states or sorted(path.stem for path in STATES.glob("*.ss0"))
    bad = 0
    with tempfile.TemporaryDirectory() as tmp, emulatorLock():
        ai = newPlayer("new", Path(tmp))
        try:
            for state in states:
                try:
                    found = diff(state, ai)
                except Exception as exc:  # noqa: BLE001 -- a state that fails is counted, not allowed to end the sweep
                    print(f"{state}: ERROR {type(exc).__name__}: {exc}")
                    bad += 1
                    continue
                if found:
                    bad += 1
                    print(f"{state}: DIFF")
                    for text in found:
                        print(text)
                else:
                    print(f"{state}: same")
        finally:
            ai.close()
    print(f"{len(states) - bad}/{len(states)} states identical")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
