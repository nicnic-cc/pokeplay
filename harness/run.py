"""The box plays on its own: upstream's play loop on a thread, and a control API on 127.0.0.1:8091.

Same wiring as upstream's gui mode (OperatorInbox + FeasibilityWorker), with HTTP where the Tk window was.
Exit code 0 only after POST /stop; deploy/start.sh restarts the runner on anything else.
"""

import argparse
import copy
import json
import os
import queue
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import game
import milestones
import notes as notebook
import offmap
import player_ai
from feasibility import FeasibilityWorker, Referee
from objectives import readSetFlags, readVars
from operator_inbox import OperatorInbox

# The memory keys a loaded save rebuilds from the game's RAM.
PROGRESS = ("objective_index", "objective_id", "objective_title",
            "objective_started_turn", "completed", "pursuit", "starter")


PORT = 8091
SAVESTATE = ("127.0.0.1", 54322)  # mGBA/savestate.lua
NOTE_REPLY_SECONDS = 1.0  # how long an HTTP write waits for the runner to apply it before saying "queued"


def stateCommand(line: str, wait: float = 0) -> str:
    """One line to the savestate server; it answers OK or ERR|why. wait: seconds to keep retrying a refused connection."""
    end = time.monotonic() + wait
    while True:
        try:
            s = socket.create_connection(SAVESTATE, timeout=10)
            break
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(1)
    with s:
        s.sendall(line.encode() + b"\n")
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = s.recv(1024)
            if not chunk:
                break
            reply += chunk
    return reply.decode("utf-8", "replace").strip()


def newestState(states: Path):
    """Name of the newest saved state, leaving out the tests' own test_* fixtures; None if there is none."""
    try:
        found = [(f.stat().st_mtime, f.stem) for f in states.glob("*.ss0") if not f.stem.startswith("test_")]
    except OSError:
        return None
    return max(found)[1] if found else None


def stuckCounts(player) -> dict:
    """Trailing repeat loop and back-and-forth loop beside the warning threshold. Zero in battle."""
    history = list(getattr(player, "history", ()) or ())
    threshold = getattr(getattr(player, "cfg", None), "repeatAlert", 3)
    if getattr(player, "inBattle", False):
        return {"repeat": 0, "oscillation": 0, "alert": threshold}

    same = 0
    if history:
        last = (history[-1].get("action"), history[-1].get("result"))
        for entry in reversed(history):
            if (entry.get("action"), entry.get("result")) != last:
                break
            same += 1

    recent = [entry for entry in history if not entry.get("inBattle")][-(2 * threshold):]
    swings = sum(recent[i].get("action") != recent[i - 1].get("action") for i in range(1, len(recent)))
    oscillation = len(recent) if len(recent) >= 4 and len({e.get("action") for e in recent}) == 2 \
        and swings >= threshold else 0
    return {"repeat": same, "oscillation": oscillation, "alert": threshold}


def parseArgs(argv=None):
    p = argparse.ArgumentParser(description="pokeplay play runner")
    p.add_argument("--model", required=True)
    p.add_argument("--ollama-host", required=True)
    p.add_argument("--model-timeout", type=float, default=player_ai.Config.modelTimeout,
                   help="seconds before an unanswered model call ends the run")
    p.add_argument("--delay", type=float, default=1.5)
    p.add_argument("--log", type=Path, default=Path("/data/run.jsonl"))
    p.add_argument("--memories", type=Path, default=Path("/data/memories.json"))
    p.add_argument("--screenshot", default="/data/screenshot.png")
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--request-turns", type=int, default=10, help="turns a request stays in the report")
    p.add_argument("--autosave-every", type=int, default=25, help="save every N turns; 0 turns autosave off")
    p.add_argument("--autosave-keep", type=int, default=10, help="auto saves to keep")
    p.add_argument("--states", type=Path, default=Path("/data/states"), help="where savestate.lua writes")
    p.add_argument("--load-newest", action="store_true", help="load the newest saved state before the first turn")
    p.add_argument("--think", choices=("low", "medium", "high"), help="let a thinking model reason, at this effort")
    p.add_argument("--num-predict", type=int, help="tokens per reply, thinking included")
    p.add_argument("--no-image", action="store_true", help="send the report without the screenshot")
    return p.parse_args(argv)


def configFor(args) -> player_ai.Config:
    """Production's Config from its flags: the rest of Config keeps its defaults, mGBA port included."""
    cfg = player_ai.Config(model=args.model, ollamaHost=args.ollama_host,
                           modelTimeout=args.model_timeout, turnDelay=args.delay,
                           sendImage=not args.no_image, logPath=args.log,
                           memoriesPath=args.memories.resolve(),
                           screenshotPath=Path(args.screenshot).resolve())
    cfg.think = args.think or False
    if args.think:
        cfg.numPredict = max(cfg.numPredict, 1024)   # room to think AND answer
    if args.num_predict:
        cfg.numPredict = args.num_predict
    return cfg


class Runner(player_ai.Watcher):
    def __init__(self, player, requestTurns: int = 10, autosaveEvery: int = 0, autosaveKeep: int = 10,
                 states: Path = Path("/data/states")):
        self.player, self.inbox = player, OperatorInbox()
        self.autosaveEvery, self.autosaveKeep, self.states = autosaveEvery, autosaveKeep, states
        self.wasTrainer = False
        self.requestTurns, self.requestSeen, self.requestShown = requestTurns, None, 0
        player.inbox = self.inbox
        self.busy, self.doing, self.turnStart = False, None, time.monotonic()
        self.noteLock = threading.Lock()  # held by a turn from turnStarted to turnEnded, and by each note write
        self.noteJobs = queue.Queue()
        threading.Thread(target=self.noteWorker, daemon=True).start()
        self.held = False  # a test or the page's save/load has the emulator: /resume is refused until it lets go
        self.holdResumes = False  # /release resumes: the runner was playing at /hold and nobody paused since
        self.notice = None
        log = player.cfg.logPath
        self.milestones = milestones.MilestoneLog(log.with_name("milestones.jsonl") if log else None)
        player.watcher = self
        self.thread = threading.Thread(target=player.run, daemon=True)

    def turnStarted(self):  # so a test can wait for the turn in flight to finish after a pause
        self.turnStart = time.monotonic()  # before busy, so a status that sees busy has a start
        with self.noteLock:
            self.busy = True

    def turnEnded(self):
        with self.noteLock:
            self.busy, self.doing = False, None

    def noteWorker(self):
        """Apply writes off the HTTP thread, waiting out a turn even while the model is paused."""
        while True:
            job = self.noteJobs.get()
            while True:
                with self.noteLock:
                    if not self.busy:
                        self.applyNote(job)
                        break
                time.sleep(0.1)

    def queueNote(self, change: str, body: dict) -> dict:
        """Queue an add, edit or drop; report applied only if it landed before the timeout."""
        if change != "drop" and not str(body.get("text") or "").strip():
            return {"state": "error", "error": "empty text"}
        if change != "add" and not str(body.get("id") or "").strip():
            return {"state": "error", "error": "empty id"}
        job = {"change": change, "body": body, "done": threading.Event(), "result": {}}
        self.noteJobs.put(job)
        job["done"].wait(NOTE_REPLY_SECONDS)
        return dict(job["result"]) or {"state": "queued"}

    def applyNote(self, job: dict):
        """One queued write under the turn lock; a refusal never kills the worker."""
        text = ""
        result = {"state": "applied"}
        try:
            body, mem = job["body"], self.player.memory
            if job["change"] == "add":
                text = mem.note(body["text"], self.player.turn, by="user")
                result["id"] = next(n["id"] for n in mem.data.get("notes", [])
                                    if notebook.squash(n.get("text", "")) == notebook.squash(text))
            elif job["change"] == "edit":
                text = mem.edit(body["id"], body["text"])
                result["id"] = body["id"]
            else:
                if not mem.dropId(body["id"]):
                    raise ValueError(f'no note with id "{body["id"]}"')
                result["id"] = body["id"]
        except (ValueError, KeyError, TypeError, StopIteration) as exc:
            result = {"state": "error", "error": str(exc) or "note write failed"}
        else:
            self.logNoteChange(job["change"], result["id"], text)
        job["result"] = result
        job["done"].set()

    def logNoteChange(self, change: str, noteId: str, text: str):
        """One log line per applied write; no turn field, so log readers skip nothing by accident."""
        log = self.player.cfg.logPath
        if not log:
            return
        record = {"kind": "note-change", "time": datetime.now().isoformat(timespec="seconds"),
                  "change": change, "id": noteId, "text": text}
        try:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except OSError as exc:
            print(f"note {change} not logged: {exc}")

    def notesPayload(self) -> dict:
        """The notes with their ids and the report's current window, for the page and agents."""
        with self.noteLock:
            entries = self.player.memory.data.get("notes") or []
            return {"notes": notebook.listing(entries, self.player.cfg.noteLimit)}

    def moving(self, verb, args):  # the page shows the think and command while the move runs
        # One fresh dict, never mutated: the HTTP thread reads it while this thread writes.
        self.doing = {"reply": self.player.brain.lastReply, "action": f"{verb} {' '.join(args)}".strip()}

    def observing(self):
        self.ageRequest()

    def observed(self, obs):  # the load notice rides in upstream's NOTE line, once
        if self.notice:
            obs.note = f"{self.notice} {obs.note}".strip()
            self.notice = None
        self.autosave(obs)
        self.milestones.observe(obs, self.player.client)

    def autosave(self, obs):
        """Save every autosaveEvery turns and on the first turn of a trainer battle; never fail the turn over it."""
        if self.autosaveEvery <= 0:
            return
        trainer = bool(obs.inBattle and obs.trainerBattle)
        first, self.wasTrainer = trainer and not self.wasTrainer, trainer
        if not (first or self.player.turn % self.autosaveEvery == 0) or offmap.beforeMap(obs.state):
            return  # a title-screen save would be the newest, and the next box boot loads the newest
        name = "auto-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            reply = stateCommand(f"SAVE {name}")
            if reply != "OK":
                return print(f"autosave {name} failed: {reply}")
            for old in sorted(self.states.glob("auto-*.ss0"), reverse=True)[self.autosaveKeep:]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            print(f"autosave {name} failed: {exc}")

    def ageRequest(self):
        """Count the turns the model has been shown the request; drop it after requestTurns (upstream never does)."""
        req = self.inbox.request
        if req is not self.requestSeen:
            self.requestSeen, self.requestShown = req, 0
        if req is None:
            return
        if self.requestShown >= self.requestTurns:
            with self.inbox._lock:  # not clear(): that would also drop a newer request still being judged
                if self.inbox._active is req:
                    self.inbox._active = None
            return
        self.requestShown += 1

    def requestBlock(self, text: str) -> str:
        left = self.requestTurns - self.requestShown
        return "\n".join([
            "A REQUEST FROM THE PERSON WATCHING YOU PLAY (a human, not the game)",
            f'  "{text}"',
            ("  Work on it now, before the objective below. If it can't be done from here, "
             "say why with `note` and go back to the objective."),
            f"  It stays here for {left} more turn{'s' if left != 1 else ''}." if left else "  This is its last turn here."])

    def loaded(self, name: str):
        """A state was loaded under the model: its recent turns happened in another game.

        The log and notes go back to the save's time, then progress is rebuilt from the game; never raises."""
        p = self.player
        with self.noteLock:  # a queued write must not land halfway through the cut or the save
            p.history.clear()
            p.actions.boxes.reset()  # the pages it kept were said in another game
            p.actions.names.given.clear()  # a load can go back to before a keyboard
            p.actions.looked.reset()
            p._failNote = ""
            p.memory.data.pop("failed", None)  # walks that failed after the save, or a world the save puts back
            p.memory.data.pop("fight_start", None)  # the fight before the save: setdefault would keep it into the next one
            p.memory.data.pop("last_heal", None)  # may be a heal after the save
            p.memory.data.pop("met_wild", None)  # levels met after the save
            p._nurseHeals = None  # the save's count differs: a rise from it is no heal
            p._pendingMove = p._pendingForget = None
            p._clearPursuit()  # an unfinished goto from after the save
            p.nav.loaded()
            p.maps.loaded()
            done = []
            try:
                savedAt = datetime.fromtimestamp((self.states / f"{name}.ss0").stat().st_mtime)
            except OSError as exc:
                savedAt = None
                done.append(f"log and notes left as they are ({exc})")
            if savedAt is not None:
                done.append(self.cutLog(savedAt))
                done.append(self.cutNotes(savedAt))
                done.append(self.cutLosses(savedAt))
                done.append(self.milestones.cut(savedAt))
            synced = self.rebuildProgress()  # after the turn counter: sync stamps completed objectives with it
            try:
                p.memory.save()
                if not synced:  # let the next turn's sync catch up
                    p.memory.data["fresh"] = True
            except OSError as exc:
                done.append(f"memory not saved ({exc})")
            print(f"load {name}: " + "; ".join(done))
            self.notice = (f"GAME LOADED FROM SAVE {name}: the game was put back to an earlier moment. "
                           "Your recent moves no longer apply; look at where you are now.")

    def cutLog(self, savedAt: datetime) -> str:
        """Move log lines from after the save to a side file; the turn counter becomes the last kept turn."""
        p, log = self.player, self.player.cfg.logPath
        if not log or not log.exists():
            return "no run log to cut"
        try:
            keep, moved, turn = [], [], 0
            for line in log.read_text(encoding="utf-8").splitlines(keepends=True):
                when, entry = after(line, savedAt)
                (moved if when else keep).append(line)
                if not when and isinstance(entry, dict) and isinstance(entry.get("turn"), int):
                    turn = entry["turn"]  # the last in file order, not the max: a branch's turns are not in order
            if moved:
                stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
                with (log.parent / f"run-abandoned-{stamp}.jsonl").open("a", encoding="utf-8") as fh:
                    fh.writelines(moved)
                temp = log.with_suffix(".jsonl.tmp")
                temp.write_text("".join(keep), encoding="utf-8")
                temp.replace(log)
        except (OSError, UnicodeDecodeError) as exc:  # a torn write: leave the log whole rather than rewrite it
            return f"run log not cut ({exc})"
        p.turn = p.memory.data["turns_played"] = turn
        return f"{len(moved)} log lines moved, turn counter {turn}"

    def cutNotes(self, savedAt: datetime) -> str:
        notes = self.player.memory.data.get("notes") or []
        # A person's notes are kept whatever their time: the model cannot undo them by loading.
        keep = [n for n in notes if n.get("by") == "user" or not after(n, savedAt)[0]]
        dropped = len(notes) - len(keep)
        self.player.memory.data["notes"] = keep
        return f"{dropped} later notes dropped"

    def cutLosses(self, savedAt: datetime) -> str:
        """Drop the trainers whose last loss was after the save: the loaded game never had it.

        An entry that also counts a loss from before the save goes whole, since its older losses are not kept apart."""
        losses = self.player.memory.data.get("losses") or {}
        later = [name for name, e in losses.items() if after(e, savedAt)[0]]
        for name in later:
            del losses[name]
        return f"{len(later)} later losses dropped"

    def rebuildProgress(self) -> bool:
        """Objective and completed list from the loaded game's RAM; False when the sync failed and the next turn's must catch up."""
        p = self.player
        before = p.memory.data.get("objective_id"), p.memory.data.get("objective_started_turn")
        # After _clearPursuit: a save drops the fresh mark. Who the player is, PP seen and notes stay.
        for key in PROGRESS:
            p.memory.data[key] = copy.deepcopy(p.memory.DEFAULTS[key])
        p.memory.data["fresh"] = True
        if not p.cfg.useObjectives or not len(p.book):
            return True
        try:
            state = game.state(p.client, rom=p.maps.rom)
            p.book.sync(state, p.memory, turn=p.turn, trainerReady=lambda tid: p._ready(state, tid),
                        setFlags=lambda: readSetFlags(p.client), setVars=lambda: readVars(p.client),
                        dexCaught=p.dexCaught)
        except Exception as exc:  # noqa: BLE001 - runs at box boot and in the HTTP handler: never raise
            print(f"load: could not rebuild progress from the game ({exc}); the next turn will")
            return False
        # The sync stamps the objective as new, which restarts "on this objective for N turns" in the middle of a loop.
        if p.memory.data.get("objective_id") == before[0] and before[1] is not None:
            p.memory.data["objective_started_turn"] = min(int(before[1]), p.turn)
        return True

    def status(self) -> dict:
        req, verdict = self.inbox.request, self.inbox.verdict
        shown = self.requestShown if req is self.requestSeen else 0  # ageRequest counts a new request from its first observe
        return {"running": self.thread.is_alive(), "paused": self.inbox.paused, "held": self.held,
                "busy": self.busy,
                "doing": self.doing, "busy_for": round(time.monotonic() - self.turnStart, 1) if self.busy else None,
                "turn": self.player.turn, "request": req.text if req else None,
                "verdict": verdict.__dict__ if verdict else None, "notice": self.notice,
                "request_turns_left": self.requestTurns - shown if req else None,
                "stuck": stuckCounts(self.player)}


def after(item, savedAt: datetime):
    """(strictly later than savedAt, the parsed entry) for a log line or a note; no parseable time is not later."""
    try:
        entry = json.loads(item) if isinstance(item, str) else item
        return datetime.fromisoformat(entry["time"]) > savedAt, entry
    except (ValueError, TypeError, KeyError):
        return False, None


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
            if self.path == "/notes":
                return self._send(200, runner.notesPayload())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            inbox = runner.inbox
            if self.path.startswith("/notes/"):
                change = self.path[len("/notes/"):]
                if change not in ("add", "edit", "drop"):
                    return self._send(404, {"error": "not found"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, AttributeError):
                    return self._send(400, {"error": "body must be JSON"})
                if not isinstance(body, dict):
                    return self._send(400, {"error": "body must be a JSON object"})
                reply = runner.queueNote(change, body)
                return self._send(400 if reply.get("state") == "error" else 200, reply)
            if self.path in ("/request", "/loaded"):
                key = "text" if self.path == "/request" else "name"
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    text = body.get(key) or ""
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
            elif self.path == "/hold":
                if not runner.held:
                    runner.holdResumes = not inbox.paused
                inbox.pause()
                runner.held = True
            elif self.path == "/release":
                if runner.held and runner.holdResumes:
                    inbox.resume()
                runner.held = runner.holdResumes = False
            elif self.path == "/resume" and runner.held:  # else the model plays on from a test state
                return self._send(409, {"error": "a test or a save holds the emulator: resume once it lets go"})
            elif self.path == "/pause":  # a Pause during a hold outlasts it
                inbox.pause()
                runner.holdResumes = False
            elif self.path in ("/pause", "/resume", "/stop", "/clear"):
                getattr(inbox, self.path[1:])()
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, runner.status())

        def log_message(self, format, *args):
            pass

    return Handler


def loadNewest(runner: Runner, states: Path):
    """Box boot: mGBA starts the ROM fresh, so put the game back at the newest save. Plays on from the title if it can't."""
    name = newestState(states)
    if name is None:
        return print(f"no saved state in {states}; playing from where the game is")
    try:
        reply = stateCommand(f"LOAD {name}", wait=30)  # savestate.lua may not be listening yet
    except OSError as exc:
        return print(f"could not load {name}: {exc}; playing from where the game is")
    if reply != "OK":
        return print(f"could not load {name}: {reply}; playing from where the game is")
    runner.loaded(name)
    print(f"loaded {name}")


# Every RAM address and screen id the harness reads was measured on LeafGreen (U) v1.1.
# The GBA header holds the game code at 0xAC and the version byte at 0xBC.
GAME_CODE, VERSION = b"BPGE", 1
# deploy/start.sh restarts the runner after any other non-zero exit. A wrong ROM stays wrong, so it stops on this one.
ROM_REFUSED = 3


def romProblem(romPath: str | None) -> str | None:
    """Why the runner can't play this ROM, or None for LeafGreen (U) v1.1."""
    if not romPath:
        return "set $ROM to the LeafGreen (U) v1.1 .gba path"
    try:
        with open(romPath, "rb") as f:
            header = f.read(0xC0)
    except OSError as exc:
        return f"could not read the ROM: {exc}"
    code, version = header[0xAC:0xB0], header[0xBC:0xBD]
    if (code, version) != (GAME_CODE, bytes([VERSION])):
        return (f"the ROM is game code {code.decode('ascii', 'replace')!r} version {version.hex() or '?'}, "
                f"not LeafGreen (U) v1.1 ({GAME_CODE.decode()} version {VERSION:02x}): "
                "the RAM addresses and screen ids the harness reads were measured on that one")
    return None


def main(argv=None) -> int:
    args = parseArgs(argv)
    if problem := romProblem(os.environ.get("ROM")):
        print(f"refusing to play: {problem}")
        return ROM_REFUSED
    cfg = configFor(args)
    try:
        player = player_ai.PlayerAI(cfg)
    except OSError as exc:
        print(f"Could not connect to mGBA on {cfg.mgbaHost}:{cfg.mgbaPort} - {exc}")
        return 1
    with player:
        runner = Runner(player, args.request_turns, args.autosave_every, args.autosave_keep, args.states)
        # Before the model: start.sh asks for the load only on a box's first start, and a model still down
        # then made it skip the load for good (2026-10-29), so the runner played on from the title.
        if args.load_newest:
            loadNewest(runner, args.states)
        player.brain.preload()
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handlerFor(runner))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        runner.thread.start()
        FeasibilityWorker(runner.inbox, Referee(cfg.model, ollamaHost=cfg.ollamaHost,
                                                timeout=cfg.modelTimeout),
                          getSituationReport=lambda: player.lastReport).start()
        runner.thread.join()  # upstream's loop returns on /stop, a lost emulator or a refused model call
        server.shutdown()
    return 0 if runner.inbox.stopped else 1


if __name__ == "__main__":
    sys.exit(main())
