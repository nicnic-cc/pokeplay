"""Capture a READ blob and the legacy GAME_STATE from one frame, for tests/test_game_snapshot.py.

The state also carries the set flags and vars the legacy readers report, the legacy SCREEN and DIALOG
reads made right after, and the object table from the blob's own cut.
In a test box, from the repo root:
  docker exec -w /repo pp-test-1 python3 tests/capture_blobs.py            # every tests/states/*.ss0
  docker exec -w /repo pp-test-1 python3 tests/capture_blobs.py bedroom    # only these
Writes tests/states/blobs/<state>.read.bin and <state>.state.json, both git-ignored.
"""

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = ["/app", "/app/mGBA", str(HERE)]

import addresses
import game
import gametime
import npcs
import objectives
from conftest import stateCommand
from mgba_client import MGBAClient, MGBAError

STATES, BOX_STATES, BLOBS = HERE / "states", Path("/data/states"), HERE / "states" / "blobs"


def people(raw: bytes, player: dict) -> list[dict]:
    """The active, on-map, non-player object slots as npcs.parse reads them."""
    return [{"local_id": p.localId, "x": p.tile[0], "y": p.tile[1], "facing": p.facing,
             "sprite": p.gfx, "active": True}
            for p in npcs.parse(raw, player["map_bank"], player["map_number"])]


def capture(client: MGBAClient, state: str) -> tuple[bytes, dict]:
    shutil.copy(STATES / f"{state}.ss0", BOX_STATES / f"test_{state}.ss0")
    if stateCommand(f"LOAD test_{state}") != "OK":
        raise RuntimeError(f"LOAD test_{state} failed")
    gametime.sleep(client, 0.5)
    blob, legacy = client.parity(game.specs(client))
    sections = game._sections(blob, addresses.SNAPSHOT_SPECS)
    legacy["set_flags"] = sorted(objectives.readSetFlags(client))
    legacy["vars"] = objectives.readVars(client)
    legacy["screen"] = client.screen()
    legacy["dialog"] = client.dialog()
    # The object table from the blob's own cut: NPCs turn between frames, and the legacy read runs later.
    legacy["objects"] = people(sections["objects"], legacy["player"])
    return blob, legacy


def main(names: list[str]) -> int:
    BLOBS.mkdir(parents=True, exist_ok=True)
    failed = []
    with MGBAClient() as client:
        client.load_addrs({"gStringVar4": addresses.GSTRINGVAR4, "gTasks": addresses.GTASKS})
        for state in names:
            try:
                blob, legacy = capture(client, state)
            except (MGBAError, RuntimeError) as exc:
                failed.append(state)
                print(f"{state}: {exc}", file=sys.stderr)
                continue
            (BLOBS / f"{state}.read.bin").write_bytes(blob)
            (BLOBS / f"{state}.state.json").write_text(json.dumps(legacy, sort_keys=True))
            print(f"{state}: {len(blob)} bytes", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    states = sys.argv[1:] or sorted(path.stem for path in STATES.glob("*.ss0"))
    sys.exit(main(states))
