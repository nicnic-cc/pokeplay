"""Capture a READ blob and the snapshot views it decodes to, for tests/test_game_snapshot.py.

The JSON beside each blob is the same cut's Python decode, so the test pins today's output against later changes.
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
import rommaps
from conftest import stateCommand
from mgba_client import GEN3_EXT_CTRL_ARGS, MGBAClient, MGBAError

STATES, BOX_STATES, BLOBS = HERE / "states", Path("/data/states"), HERE / "states" / "blobs"


def _dialogCounts(raw: bytes) -> dict:
    """Page breaks, scrolls and slots, which Dialog.pages folds together."""
    breaks = scrolls = placeholders = 0
    i = 0
    while i < len(raw) and raw[i] != 0xFF:
        b = raw[i]
        if b == 0xFB:
            breaks += 1
        elif b == 0xFA:
            scrolls += 1
        elif b == 0xFD:
            placeholders += 1
            i += 1
        elif b == 0xFC:
            code = raw[i + 1] if i + 1 < len(raw) else 0
            i += 1 + (GEN3_EXT_CTRL_ARGS[code] if code < len(GEN3_EXT_CTRL_ARGS) else 0)
        i += 1
    return {"page_breaks": breaks, "scrolls": scrolls, "placeholders": placeholders}


def capture(client: MGBAClient, state: str) -> tuple[bytes, dict]:
    shutil.copy(STATES / f"{state}.ss0", BOX_STATES / f"test_{state}.ss0")
    if stateCommand(f"LOAD test_{state}") != "OK":
        raise RuntimeError(f"LOAD test_{state} failed")
    gametime.sleep(client, 0.5)
    blob = client.read(game.specs(client))
    snap = game.decode(blob, addresses, rommaps.rom())
    section = game._sections(blob, addresses.SNAPSHOT_SPECS)["dialog_text"]
    counts = _dialogCounts(section)
    dialog = {"text": snap.dialog.text if snap.dialog else "",
              "active": bool(snap.dialog and snap.dialog.active), **counts}
    objects = [{"local_id": o.local_id, "x": o.x, "y": o.y,
                "facing": o.facing or "?", "sprite": o.sprite, "active": True}
               for o in snap.objects if o.active]
    legacy = {**game.state_view(snap), "set_flags": sorted(snap.flags), "vars": dict(snap.vars),
              "screen": game.screen_view(snap), "dialog": dialog, "objects": objects}
    return blob, legacy


def main(names: list[str]) -> int:
    BLOBS.mkdir(parents=True, exist_ok=True)
    failed = []
    with MGBAClient() as client:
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
