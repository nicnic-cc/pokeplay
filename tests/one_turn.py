"""One turn from a saved state: load tests/states/STATE.ss0, play COMMAND as the model's own command (a lone button
is `press`), wait the runner's turn delay, print the result and the next turn's report; the live game is put back after.

In a test box (deploy/test-box.sh): docker exec -w /repo pp-test-1 python3 tests/one_turn.py STATE COMMAND... [--save NAME]
e.g. one_turn.py bedroom a, or one_turn.py bedroom goto Pallet Town
--save NAME writes the game as it is after the press to tests/states/NAME.ss0, so that moment can be replayed.
Several commands in a row, inspected between them: tests/hold.py.
Unlike the live runner, which plays a command against the observation of the report the model read, the command here
runs against an observation taken just before it: what moved on in between counts as already reported.
"""

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = ["/app", "/app/locationTracking", str(HERE)]
import gametime
import player_ai
from conftest import api, emulatorLock, runnerStatus, stateCommand, waitFor

STATES, BOX_STATES = HERE / "states", Path("/data/states")
DELAY = 1.5  # run.py --delay: the next report's screenshot comes this long after the press


def main():
    p = argparse.ArgumentParser(description="One turn from a saved state in tests/states.")
    p.add_argument("state", help="a name in tests/states, without .ss0")
    p.add_argument("command", nargs="+", help="a button for `press` (a, b, up, ...), or a whole command: goto Route 1")
    p.add_argument("--save", metavar="NAME", help="write the game after the press to tests/states/NAME.ss0")
    args = p.parse_args()
    if not (STATES / f"{args.state}.ss0").exists():
        sys.exit(f"no tests/states/{args.state}.ss0 (ls tests/states)")
    with emulatorLock():
        live = runnerStatus()  # None: no runner, so there is no live game to keep
        saved = False
        try:  # from /hold on, whatever fails still ends in /release
            if live:
                api("/hold")  # pauses, and /resume is refused until /release
                waitFor(lambda st: not st["busy"], 180, "the turn in flight to finish")
                assert stateCommand("SAVE pre-oneturn") == "OK"
                saved = True
            ai = newPlayer()
            loadState(ai, args.state)
            print(play(ai, args.command))
            if args.save:
                print(saveAs(args.save))
            print(report(ai))
        finally:
            if live:
                if saved:
                    putBack("pre-oneturn")
                api("/release")  # resumes only if the runner was playing and nobody paused since


def newPlayer() -> player_ai.PlayerAI:
    tmp = Path(tempfile.mkdtemp())
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "shot.png"
    return player_ai.PlayerAI(cfg)


def loadState(ai: player_ai.PlayerAI, state: str):
    # test_ names: the runner's boot skips them when it picks the newest state
    shutil.copy(STATES / f"{state}.ss0", BOX_STATES / f"test_{state}.ss0")
    assert stateCommand(f"LOAD test_{state}") == "OK"
    gametime.sleep(ai.client, 0.5)


def play(ai: player_ai.PlayerAI, command: list[str]) -> str:
    """One command as PlayerAI.step plays it, minus the model: its history entry is what the next report lists."""
    ai.turn += 1
    ai.actions.turn = ai.turn
    obs = ai.observe()
    ai.actions.observation = obs
    line = " ".join(command)
    verb, words = ("press", command) if len(command) == 1 else player_ai.parseCommand(line) or (line, [])
    result = ai._perform(verb, words, obs)
    ai._setPursuit(verb, words, result, obs.state)
    ai._countTry(result)
    ai.history.append({"turn": ai.turn, "action": f"{verb} {' '.join(words)}".strip(), "result": result,
                       "think": "", "inBattle": obs.inBattle, "refused": ai.actions.lastRefused})
    gametime.sleep(ai.client, DELAY)
    return f"RESULT: {result}"


def report(ai: player_ai.PlayerAI) -> str:
    return ai.observe().render(ai.cfg, ai.history)


def saveAs(name: str) -> str:
    assert stateCommand(f"SAVE test_{name}") == "OK"
    shutil.copy(BOX_STATES / f"test_{name}.ss0", STATES / f"{name}.ss0")
    return f"saved tests/states/{name}.ss0"


def putBack(saved: str):
    """Load the live game saved before and tell the runner; the caller's /release resumes it."""
    assert stateCommand(f"LOAD {saved}") == "OK"
    api("/loaded", {"name": saved})  # else the model's next report names the last test save


if __name__ == "__main__":
    main()
