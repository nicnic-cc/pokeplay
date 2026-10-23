"""One turn from a saved state: load tests/states/STATE.ss0, press BUTTON through the model's own press, wait the
runner's turn delay, print the press result and the next turn's report; the live game is put back after.

In the box: docker exec -w /repo pp python3 tests/one_turn.py STATE BUTTON [--save NAME]
--save NAME writes the game as it is after the press to tests/states/NAME.ss0, so that moment can be replayed.
"""

import argparse
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = ["/app", "/app/locationTracking", str(HERE.parent / "harness"), str(HERE)]
import hooks
import player_ai
from conftest import api, pauseAndSettle, runnerStatus, stateCommand

STATES, BOX_STATES = HERE / "states", Path("/data/states")
DELAY = 1.5  # harness/run.py --delay: the next report's screenshot comes this long after the press


def main():
    p = argparse.ArgumentParser(description="One turn from a saved state in tests/states.")
    p.add_argument("state", help="a name in tests/states, without .ss0")
    p.add_argument("button", help="what `press` gets: a, b, up, down, left, right, start, select")
    p.add_argument("--save", metavar="NAME", help="write the game after the press to tests/states/NAME.ss0")
    args = p.parse_args()
    if not (STATES / f"{args.state}.ss0").exists():
        sys.exit(f"no tests/states/{args.state}.ss0 (ls tests/states)")
    hooks.install(player_ai)

    live = runnerStatus()  # None: no runner, so there is no live game to keep
    if live:
        pauseAndSettle()
        assert stateCommand("SAVE pre-oneturn") == "OK"
    try:
        tmp = Path(tempfile.mkdtemp())
        cfg = player_ai.Config()
        cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
        ai = player_ai.PlayerAI(cfg)
        # test_ names: the runner's boot skips them when it picks the newest state
        shutil.copy(STATES / f"{args.state}.ss0", BOX_STATES / f"test_{args.state}.ss0")
        assert stateCommand(f"LOAD test_{args.state}") == "OK"
        time.sleep(0.5)
        ai.actions.observation = ai.observe()
        print("RESULT:", ai.actions.press([args.button]))
        time.sleep(DELAY)
        if args.save:
            assert stateCommand(f"SAVE test_{args.save}") == "OK"
            shutil.copy(BOX_STATES / f"test_{args.save}.ss0", STATES / f"{args.save}.ss0")
            print(f"saved tests/states/{args.save}.ss0")
        print(ai.observe().render(cfg, ai.history))
    finally:
        if live:
            assert stateCommand("LOAD pre-oneturn") == "OK"
            api("/loaded", {"name": "pre-oneturn"})  # else the model's next report names the last test save
            if not live["paused"]:
                api("/resume")


if __name__ == "__main__":
    main()
