"""Hold the emulator across several commands: load a saved state, step it command by command, then put the live game back.

In a test box (deploy/test-box.sh), start the holder in the background, then send it commands one call at a time:
  docker exec -d pp-test-1 python3 /repo/tests/hold.py start STATE [--idle SECONDS]
  docker exec -w /repo pp-test-1 python3 tests/hold.py do COMMAND...   (as tests/one_turn.py: a lone button is `press`)
  docker exec -w /repo pp-test-1 python3 tests/hold.py save NAME       (as one_turn.py --save)
  docker exec -w /repo pp-test-1 python3 tests/hold.py end
While held the runner is paused and refuses /resume. end, --idle seconds (600) with no command, or SIGTERM put the
live game back and resume the runner if it was playing and nobody paused it meanwhile. The holder's own output goes to /tmp/pp-hold.log.
The game runs on between a command's report and `save`: a moment that passes without A (a blackout after its last
message) is gone by then, so save one command earlier.
"""

import argparse
import contextlib
import io
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from conftest import api, emulatorLock, runnerStatus, stateCommand, waitFor
from one_turn import (
    STATES,
    loadState,
    newPlayer,
    play,
    player_ai,
    putBack,
    report,
    saveAs,
)

SOCK, PID, LOG = Path("/tmp/pp-hold.sock"), Path("/tmp/pp-hold.pid"), Path("/tmp/pp-hold.log")
SAVED = "pre-hold"


def main():
    p = argparse.ArgumentParser(description="Hold the emulator across several commands.")
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("start", help="be the holder: load tests/states/STATE.ss0 and wait for commands")
    s.add_argument("state")
    s.add_argument("--idle", type=float, default=600, help="seconds with no command before the hold ends itself")
    sub.add_parser("do", help="play one command").add_argument("command", nargs="+")
    sub.add_parser("save", help="write the game now to tests/states/NAME.ss0").add_argument("name")
    sub.add_parser("end", help="put the live game back")
    args = p.parse_args()
    if args.verb == "start":
        hold(args.state, args.idle)
    else:
        print(ask({"verb": args.verb, "words": getattr(args, "command", None) or [getattr(args, "name", "")]}))


def holderAlive() -> bool:
    try:
        os.kill(int(PID.read_text()), 0)
        return True
    except (OSError, ValueError):
        return False


def holderStarting() -> bool:
    """A `start` still importing has not written its PID yet; the client imports as long, so it would race it."""
    for cmd in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            args = cmd.read_bytes().split(b"\0")
            if any(a.endswith(b"hold.py") for a in args) and b"start" in args:
                return True
    return False


def ask(msg: dict) -> str:
    """Send one request to the holder; wait for it while it is still starting (pausing waits out the turn in flight)."""
    end = time.time() + 240  # noqa: TID251 a wait on the holder process, not the game
    while not SOCK.exists():
        if not (holderAlive() or holderStarting()) or time.time() > end:  # noqa: TID251
            tail = LOG.read_text()[-2000:] if LOG.exists() else ""
            sys.exit(f"no hold: start one with docker exec -d pp-test-1 python3 /repo/tests/hold.py start STATE\n{tail}")
        time.sleep(0.5)  # noqa: TID251
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(SOCK))
        s.sendall(json.dumps(msg).encode() + b"\n")
        s.shutdown(socket.SHUT_WR)
        return b"".join(iter(lambda: s.recv(65536), b"")).decode()


def hold(state: str, idle: float):
    sys.stdout = sys.stderr = LOG.open("w", buffering=1)
    if holderAlive():
        sys.exit("a hold is already running: end it first")
    if not (STATES / f"{state}.ss0").exists():
        sys.exit(f"no tests/states/{state}.ss0 (ls tests/states)")
    PID.write_text(str(os.getpid()))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("SIGTERM"))
    try:
        with emulatorLock():
            live = runnerStatus()  # None: no runner, so there is no live game to keep
            ender, saved = None, False
            try:  # from /hold on, whatever fails (a turn timeout, the SAVE, SIGTERM) still ends in /release
                if live:
                    api("/hold")  # pauses too, and from here /resume is refused
                    waitFor(lambda st: not st["busy"], 180, "the turn in flight to finish")
                    assert stateCommand(f"SAVE {SAVED}") == "OK"
                    saved = True
                ai = newPlayer()
                loadState(ai, state)
                ender = serve(ai, idle)
            finally:
                if live:
                    if saved:  # without it no test state was loaded, and the old pre-hold save is not this game
                        putBack(SAVED)
                    api("/release")  # resumes only if the runner was playing and nobody paused since
                print("the live game is back", flush=True)
                if ender:  # `end` returns only once the game is back, so its caller can check /status at once
                    with ender:
                        ender.sendall(b"the live game is back\n")
    finally:
        SOCK.unlink(missing_ok=True)
        PID.unlink(missing_ok=True)


def serve(ai: player_ai.PlayerAI, idle: float) -> socket.socket | None:
    """Answer commands until `end` (its connection is handed back, still open) or the idle timeout."""
    SOCK.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as srv:
        srv.bind(str(SOCK))
        srv.listen()
        srv.settimeout(idle)
        print(f"holding; ends after {idle:.0f} s with no command", flush=True)
        while True:
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                print("idle timeout", flush=True)
                return None
            try:
                msg = json.loads(conn.makefile("rb").read())
            except (OSError, ValueError):  # an empty or cut-off request: drop it, keep holding
                conn.close()
                continue
            if msg.get("verb") == "end":
                return conn
            with conn:
                out = io.StringIO()
                try:
                    with contextlib.redirect_stdout(out):
                        if msg["verb"] == "do":
                            print(play(ai, msg["words"]))
                        else:
                            print(saveAs(msg["words"][0]))
                        print(report(ai))
                except Exception as exc:  # noqa: BLE001 - one bad command must not drop the hold
                    out.write(f"holder error: {exc!r}\n")
                with contextlib.suppress(OSError):  # the client left before its answer: the hold goes on
                    conn.sendall(out.getvalue().encode())


if __name__ == "__main__":
    main()
