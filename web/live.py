"""The page: the live game screen, the model's last turns and its memories file.

The page fetches one PNG at a time: Safari shows a broken image for an MJPEG stream that Chrome plays.
"""

import contextlib
import html
import importlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness" / "mGBA"))
import atlas
import notes as notebook
from mgba_client import MGBAClient

emulatorLock = importlib.import_module("conftest").emulatorLock  # the lock tests take while their own game is loaded

PORT = 8090
NOTE_LIMIT = 6  # player_ai.Config.noteLimit: how many notes the report shows now
# mGBA draws at exactly 3x, so every third pixel is the game's own; the page scales it back up with image-rendering: pixelated.
# PNG, since JPEG smears pixel art's hard edges and the browser magnifies the smear 3x. 240x160 PNG: about 5 KiB a frame.
FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error",
          "-f", "x11grab", "-draw_mouse", "0", "-video_size", "720x480", "-framerate", "30", "-i", ":99",
          "-vf", "scale=240:160:flags=neighbor", "-c:v", "png", "-f", "image2pipe", "pipe:1"]
PNG_START = b"\x89PNG\r\n\x1a\n"
PNG_END = b"IEND\xaeB`\x82"

HERE = Path(__file__).resolve().parent
LOG = Path(os.environ.get("LOG", "/data/run.jsonl"))
MEMORIES = Path(os.environ.get("MEMORIES", "/data/memories.json"))
MILESTONES = LOG.with_name("milestones.jsonl")
STATES = Path(os.environ.get("STATES", "/data/states"))  # same variable and default as harness/mGBA/savestate.lua
RUNNER = "http://127.0.0.1:8091"
SAVESTATE = ("127.0.0.1", 54322)
MGBA = ("127.0.0.1", 54321)  # upstream's mgba_server.lua takes any number of clients
BUTTONS = {"up", "down", "left", "right", "a", "b", "start", "select"}
NAME = re.compile(r"[A-Za-z0-9_-]+")
ATLAS_MAP = re.compile(r"/atlas/map/(\d+)/(\d+)\.png")  # harness/atlas.py's img field
ATLAS_BORDER = re.compile(r"/atlas/border/(\d+)/(\d+)\.png")  # its border field
SETTLE_SECONDS = 120  # a model turn in flight can take this long before a load may touch the emulator
TURNS = 20
TAIL_BYTES = 512 * 1024  # a turn is a few KB; reading the whole log every poll would grow with the run

HARNESS = HERE.parent / "harness"
PAGE_FILES = {"index.html": "text/html; charset=utf-8", "style.css": "text/css", "app.js": "text/javascript"}
# A file URL gives browsers a fresh favicon entry after the page moves to /.
FAVICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
           b'<rect width="16" height="16" fill="#142d14"/>'
           b'<rect x="3" y="3" width="10" height="10" fill="#8bac0f"/>'
           b'<rect x="6" y="6" width="4" height="4" fill="#142d14"/></svg>')
MAP_NAMES = json.loads((HARNESS / "mapnames.json").read_text())
OBJECTIVES = HARNESS / "objectives.json"
SAVEBLOCK2 = 0x0300500C  # gSaveBlock2Ptr, as in mgba_server.lua; play time is a u16 of hours then minutes and seconds at +0x0E
STATE_SECONDS = 2  # GAME_STATE walks the party and the bag inside mGBA's frame: one read serves every open dashboard
TEST_SAVE = re.compile(r"^(test_|pretest$)")  # saves made by tests/ stay off the page's games list

frame = b""
newFrame = threading.Condition()
asked = -float("inf")  # when a page last asked for a frame
IDLE_SECONDS = 10  # ffmpeg grabs and encodes at 30 fps for a third of a core: it stops this long after the last page leaves
stateLock = threading.Lock()
stateCache = (0.0, {})
stilling = threading.Lock()  # one save or load at a time: a second would read the runner paused and never resume it
TESTING = (409, {"error": "a test run (pytest, one_turn.py, hold.py) has the emulator: save, load and presses wait until it ends"})


def parsedTurns() -> list:
    """Every complete turn in the log tail; a cut or half-written line is skipped."""
    try:
        with LOG.open("rb") as fh:
            fh.seek(max(0, LOG.stat().st_size - TAIL_BYTES))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except FileNotFoundError:
        return []
    turns = []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and entry.get("kind") == "note-change":
            continue  # note writes are not turns: a blank card would appear for each
        turns.append(entry)
    return turns


def lastTurns() -> list:
    """The last TURNS records of the run log, for the grid and save names."""
    return parsedTurns()[-TURNS:]


def dashTurns(since: str | None = None) -> list:
    """Summaries for the page, oldest after the cursor first and without reports."""
    turns = parsedTurns()
    if since:
        turns = [t for t in turns if str(t.get("time") or "") > since][:TURNS]
    else:
        turns = turns[-TURNS:]
    out = []
    for t in turns:
        row = {k: t.get(k) for k in ("turn", "time", "map", "tile", "action", "result", "reply")}
        report = t.get("report") or ""
        row["notes"] = [line[6:] for line in report.split("\n") if line.startswith("NOTE: ")]
        row["has_report"] = bool(report)
        out.append(row)
    return out


def dashReport(turn: str, stamp: str) -> str | None:
    """One full report by turn and time, since loads repeat turn numbers."""
    for t in parsedTurns():
        if str(t.get("turn")) == turn and t.get("time") == stamp:
            return t.get("report") or ""
    return None


def memories():
    try:
        return json.loads(MEMORIES.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def dashNotes() -> dict:
    """The notes from memories.json with the report's current window marked."""
    entries = (memories() or {}).get("notes") or []
    return {"notes": notebook.listing(entries, NOTE_LIMIT)}


def capture():
    """Run ffmpeg while someone asks for frames and keep the latest PNG; restart it if it dies."""
    global frame
    while True:
        while time.monotonic() - asked > IDLE_SECONDS:
            time.sleep(0.2)
        proc = subprocess.Popen(FFMPEG, stdout=subprocess.PIPE)
        assert proc.stdout is not None
        buf = b""
        while time.monotonic() - asked <= IDLE_SECONDS and (chunk := os.read(proc.stdout.fileno(), 65536)):
            buf += chunk
            # A PNG runs from its signature to its IEND chunk, whose 8 bytes (with the fixed CRC) never vary.
            while (start := buf.find(PNG_START)) != -1 and (end := buf.find(PNG_END, start)) != -1:
                with newFrame:
                    frame = buf[start:end + len(PNG_END)]
                    newFrame.notify_all()
                buf = buf[end + len(PNG_END):]
        proc.terminate()
        proc.stdout.close()  # still open, ffmpeg's last write on SIGTERM blocks on the full pipe and wait() never returns
        proc.wait()


def nextFrame() -> bytes:
    """The next frame; after an idle spell it waits for ffmpeg to start."""
    global asked
    asked = time.monotonic()
    with newFrame:
        newFrame.wait(timeout=5)
        return frame


def runner(method: str, path: str, body: bytes | None = None) -> tuple[int, dict]:
    """Call the runner's control API; its error statuses come back as (code, json), an unreachable runner raises OSError."""
    req = urllib.request.Request(RUNNER + path, data=body, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def stateCommand(line: str) -> str:
    """One line to the savestate server (harness/mGBA/savestate.lua); it answers OK or ERR|why."""
    with socket.create_connection(SAVESTATE, timeout=10) as s:
        s.sendall(line.encode() + b"\n")
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = s.recv(1024)
            if not chunk:
                break
            reply += chunk
    return reply.decode("utf-8", "replace").strip()


def tap(button: str) -> str:
    """One press through mgba_server.lua; it answers OK or ERR|why."""
    with socket.create_connection(MGBA, timeout=10) as s:
        s.sendall(f"TAP|{button.upper()}\n".encode())
        return s.recv(200).decode("utf-8", "replace").strip()


def savedStates() -> list:
    """(name, mtime) of each saved state, newest first."""
    try:
        found = [(f.stem, f.stat().st_mtime) for f in STATES.glob("*.ss0")]
    except OSError:
        return []
    return sorted(found, key=lambda s: s[1], reverse=True)


def stateNames() -> list:
    return [name for name, _ in savedStates()]


# The page (web/dashboard/, from NousResearch/pokemon-agent) reads these shapes; app.js names each field it uses.

def mapName(bank: int, number: int) -> str:
    try:
        return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", MAP_NAMES[bank][number])
    except (IndexError, TypeError):
        return f"map {bank}-{number}"


def dashState() -> dict:
    """The game for app.js renderStats; raises OSError or MGBAError while mGBA has no game loaded."""
    global stateCache
    with stateLock:
        if time.monotonic() - stateCache[0] < STATE_SECONDS:
            return stateCache[1]
        with MGBAClient() as c:
            s = c.game_state()
            pos = c.position()
            sb2 = int.from_bytes(c.peek(SAVEBLOCK2, 4), "little")
            played = c.peek(sb2 + 0x0E, 4) if sb2 else b"\0\0\0\0"
        p = s.get("player", {})
        party = [dict(m, types=[t for t in dict.fromkeys((m.get("type1"), m.get("type2"))) if t]) for m in s.get("party", [])]
        state = {
            "player": {"position": {"x": p.get("x"), "y": p.get("y")}, "money": p.get("money"), "badge_count": p.get("badges", 0),
                       "badges": p.get("badge_names") or [], "facing": pos.get("facing"),
                       "play_time": f"{int.from_bytes(played[:2], 'little')}:{played[2]:02}:{played[3]:02}"},
            "map": {"map_name": mapName(p.get("map_bank"), p.get("map_number")),
                    "bank": p.get("map_bank"), "number": p.get("map_number")},
            "party": party,
        }
        if s.get("in_battle"):
            enemy = (s.get("battle") or {}).get("enemy_active") or {}
            # The RAM read has no wild/trainer flag; only a trainer brings more than one.
            state["battle"] = {"in_battle": True, "type": "trainer" if s.get("enemy_party_count", 0) > 1 else "battle", "enemy": enemy}
            battle = s.get("battle") or {}
            if battle.get("double"):
                # battlers 1 and 3 are the foes; one that fainted for good is absent
                state["battle"].update(type="double", foes=[b for b in battle.get("battlers") or ()
                                                            if b.get("battler") in (1, 3) and not b.get("absent")])
        stateCache = (time.monotonic(), state)
        return state


def dashObjectives() -> list:
    """The objective now and the two after it, for app.js renderObjectives; done ones show as milestones."""
    book = json.loads(OBJECTIVES.read_text(encoding="utf-8"))["objectives"]
    at = (memories() or {}).get("objective_index") or 0
    return [{"text": o["title"], "tier": "primary" if i == at else "secondary", "done": False}
            for i, o in enumerate(book) if at <= i < at + 3]


def dashMilestones() -> list:
    """The runner's events plus finished objectives, oldest first, for app.js's MILESTONES panel and counters."""
    events = []
    try:
        entries = MILESTONES.read_text(encoding="utf-8").splitlines()
    except OSError:
        entries = []
    for line in entries:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("time") and event.get("text"):
            events.append(event)
    for done in (memories() or {}).get("completed") or []:
        events.append({"time": done.get("time") or "", "turn": done.get("turn"),
                       "kind": "badge" if re.search("badge", done.get("title") or "", re.IGNORECASE) else "objective",
                       "text": done.get("title") or "", "map": done.get("map") or ""})
    return sorted(events, key=lambda e: e.get("time") or "")


def dashGame() -> dict:
    m = memories() or {}
    return {"id": str(m.get("trainer_id") or ""), "name": f"{(m.get('player') or 'no name yet').strip()} · {m.get('starter') or 'no starter yet'}",
            "game": "LeafGreen", "stats": {"turns": m.get("turns_played", 0)}, "hermes_session_id": os.environ.get("MODEL")}


def gridSvg() -> bytes:
    """The newest turn's after-action screen map as an image, falling back to the report block in older logs."""
    for t in reversed(lastTurns()):
        grid = t.get("grid") or {}
        text = (grid.get("text") if isinstance(grid, dict) else grid) or t.get("report") or ""
        lines = text.split("\n")
        if any(line.startswith("THE SCREEN AS TEXT") for line in lines):
            start = next(i for i, line in enumerate(lines) if line.startswith("THE SCREEN AS TEXT")) + 1
            # A blank (off-map) tile is itself a space and a row's end is stripped, so a split on " " loses tiles
            # and whole rows. Tiles sit at the even positions. The legend is the first line that breaks that shape.
            rows = []
            for line in lines[start:]:
                if (line and len(line) % 2 == 0) or any(c != " " for c in line[1::2]):
                    break
                rows.append(list(line[::2]))
            name = grid.get("map") if isinstance(grid, dict) else None
            caption = f"turn {t.get('turn')} · {name or t.get('map', '')}"
            break
    else:
        rows, caption = [], "no screen map in the last turns (a text box or a battle was up)"
    cell, colours = 32, {"@": "#e8a33d", "P": "#d9482f", "O": "#b07a2a", "#": "#3a3a3a", ".": "#1b1b1b", "D": "#4f7bd6", "?": "#6f9b1e", " ": "#111"}
    # The caption sets the width when there are few or no rows: 14px monospace is about 8.4px a character.
    width = max(max([len(r) for r in rows] + [15]) * cell, int(len(caption) * 8.4) + 12)
    height = len(rows) * cell + 28
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" font-family="monospace">',
             f'<rect width="{width}" height="{height}" fill="#111"/>']
    for y, row in enumerate(rows):
        for x, mark in enumerate(row):
            parts.append(f'<rect x="{x * cell}" y="{y * cell}" width="{cell - 1}" height="{cell - 1}" fill="{colours.get(mark, "#2c2c2c")}"/>')
            if mark not in ".# ":
                parts.append(f'<text x="{x * cell + cell / 2}" y="{y * cell + cell * 0.7}" font-size="18" fill="#eee" text-anchor="middle">{html.escape(mark)}</text>')
    parts.append(f'<text x="6" y="{height - 9}" font-size="14" fill="#aaa">{html.escape(caption)}</text></svg>')
    return "".join(parts).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: one connection carries every frame

    def do_GET(self):
        path = self.path.split("?", 1)[0]  # app.js links assets with a cache-busting query
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

        def arg(name: str) -> str | None:
            return (query.get(name) or [None])[0]

        if path == "/turns":
            self.send(200, "application/json", json.dumps(dashTurns(arg("since"))).encode())
        elif path == "/report":
            report = dashReport(arg("turn") or "", arg("time") or "")
            if report is None:
                self.json(404, {"error": "no turn with that time"})
            else:
                self.json(200, {"report": report})
        elif path == "/memories":
            self.send(200, "application/json", json.dumps(memories()).encode())
        elif path == "/notes":
            self.json(200, dashNotes())
        elif path == "/status":
            self.forward("GET", "/status")
        elif path == "/favicon.svg":
            self.send(200, "image/svg+xml", FAVICON)
        elif self.path.startswith("/frame.png"):
            self.send(200, "image/png", nextFrame())
        elif path == "/state":
            try:
                self.json(200, dashState())
            except (OSError, RuntimeError, ValueError) as e:
                self.json(502, {"error": f"no game state from mGBA: {e}"})
        elif path == "/screenshot/grid":
            self.send(200, "image/svg+xml", gridSvg())
        elif path == "/atlas":
            try:
                self.json(200, atlas.build())
            except (OSError, RuntimeError, ValueError) as e:
                self.json(502, {"error": f"no atlas from the ROM: {e}"})
        elif (found := ATLAS_BORDER.fullmatch(path)):
            bank, number = found.group(1), found.group(2)
            try:
                art = atlas.border(int(bank), int(number))
            except (OSError, RuntimeError, ValueError) as e:
                self.json(502, {"error": f"no map border from the ROM: {e}"})
            else:
                if art is None:
                    self.json(404, {"error": f"no map {bank}-{number} in the atlas"})
                else:
                    self.send(200, "image/png", art)
        elif (found := ATLAS_MAP.fullmatch(path)):
            bank, number = found.group(1), found.group(2)
            try:
                art = atlas.image(int(bank), int(number))
            except (OSError, RuntimeError, ValueError) as e:
                self.json(502, {"error": f"no map art from the ROM: {e}"})
            else:
                if art is None:
                    self.json(404, {"error": f"no map {bank}-{number} in the atlas"})
                else:
                    self.send(200, "image/png", art)
        elif path == "/control":
            self.json(200, self.control())
        elif path == "/objectives":
            self.json(200, {"objectives": dashObjectives()})
        elif path == "/milestones":
            self.json(200, {"milestones": dashMilestones()})
        elif path == "/games/current":
            self.json(200, {"active": dashGame()})
        elif path == "/games":
            saved = [(n, t) for n, t in savedStates() if not TEST_SAVE.match(n)]
            self.json(200, {"active": None, "games": [
                {"id": n, "name": n, "meta": "saved " + time.strftime("%Y-%m-%d %H:%M", time.localtime(t))} for n, t in saved]})
        else:
            self.pageGet(path)

    def pageGet(self, path: str):
        """One page at /; old dashboard links land there instead of serving a second copy."""
        if path == "/dashboard" or path.startswith("/dashboard/"):
            tail = path[len("/dashboard/"):] if path.startswith("/dashboard/") else ""
            return self.redirect("/" + tail if tail in PAGE_FILES and tail != "index.html" else "/")
        if path == "/index.html":
            return self.redirect("/")
        name = "index.html" if path == "/" else path[1:]
        if name not in PAGE_FILES:
            return self.send_error(404)
        self.send(200, PAGE_FILES[name], (HERE / "dashboard" / name).read_bytes())

    def redirect(self, target: str):
        self.send_response(301)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def control(self) -> dict:
        """The runner as app.js's running or paused; it has no stopped, so an unreachable runner shows as one."""
        try:
            return {"state": "paused" if runner("GET", "/status")[1].get("paused") else "running"}
        except (OSError, ValueError):
            return {"state": "stopped"}

    def gamePost(self, raw: bytes):
        """START and PAUSE, SAVE (app.js's new game) and a save picked in LOAD (its load game)."""
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        body = body if isinstance(body, dict) else {}
        if self.path == "/control":
            want = {"running": "/resume", "paused": "/pause"}.get(str(body.get("state")))
            if want is None:
                return self.json(400, {"error": "state must be running or paused: the runner has no stop", **self.control()})
            try:
                code, data = runner("POST", want)
            except (OSError, ValueError) as e:
                return self.json(502, {"error": f"runner unreachable: {e}", **self.control()})
            return self.json(code, {**({"error": data["error"]} if "error" in data else {}), **self.control()})
        if self.path == "/games/new":
            name = (body.get("name") or "").strip() or self.defaultSaveName()
        elif self.path.startswith("/games/") and self.path.endswith("/load"):
            name = self.path[len("/games/"):-len("/load")]
        else:
            return self.json(404, {"error": "not found"})
        if not NAME.fullmatch(name):
            return self.json(400, {"error": "name must be letters, digits, _ or -"})
        try:
            if self.path == "/games/new":
                return self.save(name)
            self.load(name)
        except (OSError, ValueError) as e:
            self.json(502, {"error": f"{type(e).__name__}: {e}"})

    def defaultSaveName(self) -> str:
        """Place and time, like the dashboard's blank save name."""
        turns = lastTurns()
        place = re.sub(r"^\d+-\d+-|[^A-Za-z0-9_-]", "", turns[-1].get("map") or "") if turns else ""
        return f"{place or 'save'}-{time.strftime('%H%M')}"

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path in ("/pause", "/resume", "/clear", "/notes/add", "/notes/edit", "/notes/drop"):
            return self.forward("POST", self.path, raw)
        if self.path == "/control" or self.path.startswith("/games/"):
            return self.gamePost(raw)
        if self.path not in ("/request", "/press"):
            return self.json(404, {"error": "not found"})
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = None
        if not isinstance(body, dict):
            return self.json(400, {"error": 'body must be a JSON object like {"button": ...}'})
        if self.path == "/request":
            return self.submit(raw)
        return self.press(body.get("button"))

    def save(self, name: str):
        problem, reply = self.still(f"SAVE {name}")
        if problem:
            return self.json(*problem)
        if reply != "OK":
            return self.json(502, {"error": reply})
        self.json(200, {"ok": True, "name": name})

    def load(self, name: str):
        if name not in stateNames():
            return self.json(404, {"error": f"no state named {name}"})
        def tell():
            code, data = runner("POST", "/loaded", json.dumps({"name": name}).encode())
            if code != 200:
                raise ValueError(f"the game loaded {name} but the runner refused it: {data.get('error', code)}")

        problem, reply = self.still(f"LOAD {name}", tell)
        if problem:
            return self.json(*problem)
        if reply != "OK":
            return self.json(502, {"error": reply})
        self.json(200, runner("GET", "/status")[1])

    def press(self, button):
        """A human's press: the model is paused first and stays paused, so the two never press over each other."""
        if button not in BUTTONS:
            return self.json(400, {"error": f"button must be one of {', '.join(sorted(BUTTONS))}"})
        with stilling, contextlib.ExitStack() as stack:
            try:
                stack.enter_context(emulatorLock(wait=False))
            except BlockingIOError:
                return self.json(*TESTING)
            try:
                if not runner("GET", "/status")[1].get("paused", True):
                    runner("POST", "/pause")
                end = time.time() + SETTLE_SECONDS
                while runner("GET", "/status")[1].get("busy") and time.time() < end:
                    time.sleep(0.3)
                if runner("GET", "/status")[1].get("busy"):
                    return self.json(504, {"error": f"the turn in flight did not finish in {SETTLE_SECONDS} s"})
            except (OSError, ValueError):
                pass  # no runner: nothing plays, so the press can go straight in
            try:
                reply = tap(button)
            except OSError as e:
                return self.json(502, {"error": f"mGBA unreachable: {e}"})
        if reply != "OK":
            return self.json(502, {"error": reply})
        self.json(200, {"ok": True, "button": button})

    def still(self, command: str, then=None) -> tuple[tuple | None, str]:
        """(problem, reply): wait out the turn in flight, send command (then `then` if OK), put the runner back.

        problem is (code, body) for the page when nothing was sent: a test run has the emulator, or the turn ran on.
        A save or load in mid-turn would catch an action half done, its log line neither before nor after.
        With the runner down there is no turn to wait out; a load still needs it to hear `then`, so that raises.
        The emulator lock is held to the end: a test that loads its own game waits until this is done."""
        with stilling, contextlib.ExitStack() as stack:
            try:
                stack.enter_context(emulatorLock(wait=False))
            except BlockingIOError:
                return TESTING, ""
            try:
                joined = runner("GET", "/status")[1].get("held")  # a test run's hold (pageUnlocked): its /release is not ours
            except OSError:
                if then:
                    raise
                return None, stateCommand(command)
            if not joined:
                runner("POST", "/hold")  # pauses; /release resumes only if it was playing and nobody paused since
            try:
                end = time.time() + SETTLE_SECONDS
                while runner("GET", "/status")[1].get("busy") and time.time() < end:
                    time.sleep(0.3)
                settled = not runner("GET", "/status")[1].get("busy")
                problem = None if settled else (504, {"error": f"the turn in flight did not finish in {SETTLE_SECONDS} s"})
                reply = stateCommand(command) if settled else ""
                if reply == "OK" and then:
                    then()
            finally:
                if not joined:
                    runner("POST", "/release")
            return problem, reply

    def submit(self, raw: bytes):
        """Forward, then wait for the feasibility verdict: the runner only shows the request as active once judged."""
        try:
            code, data = runner("POST", "/request", raw)
            end = time.time() + SETTLE_SECONDS
            while code == 200 and data.get("verdict") is None and time.time() < end:
                time.sleep(0.5)
                data = runner("GET", "/status")[1]
        except (OSError, ValueError) as e:
            return self.json(502, {"error": f"runner unreachable: {e}"})
        self.json(code, data)

    def forward(self, method: str, path: str, body: bytes | None = None):
        try:
            code, data = runner(method, path, body)
        except (OSError, ValueError) as e:
            return self.json(502, {"error": f"runner unreachable: {e}"})
        self.json(code, data)

    def json(self, code: int, body: dict):
        self.send(code, "application/json", json.dumps(body).encode())

    def send(self, code: int, kind: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=capture, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
