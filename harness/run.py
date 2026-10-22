"""The box plays on its own: upstream's play loop on a thread, and a control API on 127.0.0.1:8091.

Same wiring as upstream's gui mode (OperatorInbox + FeasibilityWorker), with HTTP where the Tk window was.
Exit code 0 only after POST /stop; deploy/start.sh restarts the runner on anything else.
"""

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, "/app")
import player_ai
from feasibility import FeasibilityWorker, Referee
from operator_inbox import OperatorInbox

PORT = 8091


def parseArgs(argv=None):
    p = argparse.ArgumentParser(description="pokeplay play runner")
    p.add_argument("--model", required=True)
    p.add_argument("--ollama-host", required=True)
    p.add_argument("--delay", type=float, default=1.5)
    p.add_argument("--log", type=Path, default=Path("/data/run.jsonl"))
    p.add_argument("--memories", type=Path, default=Path("/data/memories.json"))
    p.add_argument("--screenshot", default="/data/screenshot.png")
    p.add_argument("--port", type=int, default=PORT)
    args = p.parse_args(argv)
    # The rest of what player_ai.buildConfig reads, at upstream's defaults.
    C = player_ai.Config
    args.__dict__.update(host=C.mgbaHost, mgba_port=C.mgbaPort, goal=None, temperature=C.temperature,
                         no_image=False, no_places=False, objectives=C.objectivesPath,
                         no_objectives=False, think=False)
    return args


class Runner:
    def __init__(self, player):
        self.player, self.inbox = player, OperatorInbox()
        player.inbox = self.inbox
        self.busy = False
        step = player.step

        def tracked():  # so a test can wait for the turn in flight to finish after a pause
            self.busy = True
            try:
                return step()
            finally:
                self.busy = False
        player.step = tracked
        self.notice = None
        observe = player.observe

        def noticed(*a, **kw):  # the load notice rides in upstream's NOTE line, once
            obs = observe(*a, **kw)
            if self.notice:
                obs.note = f"{self.notice} {obs.note}".strip()
                self.notice = None
            return obs
        player.observe = noticed
        self.thread = threading.Thread(target=player.run, daemon=True)

    def loaded(self, name: str):
        """A state was loaded under the model: what it remembers of recent turns happened in another game."""
        p = self.player
        p.history.clear()
        p._dialogStreak, p._dialogMarker, p._lastRam = 0, None, None
        p._immobileStreak, p._stuckOverrideTurns, p._stuckNote = 0, 0, ""
        p._pendingMove = p._pendingItem = p._pendingForget = None
        p._clearPursuit()  # an unfinished goto from after the save; it lives in memories.json, which a load keeps
        self.notice = (f"GAME LOADED FROM SAVE {name}: the game was put back to an earlier moment. "
                       "Your recent moves no longer apply; look at where you are now.")

    def status(self) -> dict:
        req, verdict = self.inbox.request, self.inbox.verdict
        return {"running": self.thread.is_alive(), "paused": self.inbox.paused, "busy": self.busy,
                "turn": self.player.turn, "request": req.text if req else None,
                "verdict": verdict.__dict__ if verdict else None, "notice": self.notice}


def handlerFor(runner: Runner):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/status":
                return self._send(200, runner.status())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            inbox = runner.inbox
            if self.path in ("/request", "/loaded"):
                key = "text" if self.path == "/request" else "name"
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    text = json.loads(self.rfile.read(length) or b"{}").get(key) or ""
                except (ValueError, AttributeError):
                    return self._send(400, {"error": f'body must be JSON {{"{key}": ...}}'})
                if not text.strip():
                    return self._send(400, {"error": f"empty {key}"})
                if key == "text":
                    inbox.submit(text)
                elif runner.busy:  # only between turns: a turn in flight is reading what this clears
                    return self._send(409, {"error": "a turn is in flight"})
                else:
                    runner.loaded(text)
            elif self.path in ("/pause", "/resume", "/stop", "/clear"):
                getattr(inbox, self.path[1:])()
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, runner.status())

        def log_message(self, format, *args):
            pass

    return Handler


def main(argv=None) -> int:
    args = parseArgs(argv)
    cfg = player_ai.buildConfig(argparse.Namespace(**{**vars(args), "port": args.mgba_port}))
    try:
        player = player_ai.PlayerAI(cfg)
    except OSError as exc:
        print(f"Could not connect to mGBA on {cfg.mgbaHost}:{cfg.mgbaPort} - {exc}")
        return 1
    with player:
        player.brain.preload()
        runner = Runner(player)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handlerFor(runner))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        runner.thread.start()
        FeasibilityWorker(runner.inbox, Referee(cfg.model, ollamaHost=cfg.ollamaHost),
                          getSituationReport=lambda: player.lastReport).start()
        runner.thread.join()  # upstream's loop returns on /stop, a lost emulator or a refused model call
        server.shutdown()
    return 0 if runner.inbox.stopped else 1


if __name__ == "__main__":
    sys.exit(main())
