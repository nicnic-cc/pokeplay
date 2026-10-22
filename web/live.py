"""The page: the live game screen, the model's last turns and its memories file.

The page fetches one JPEG at a time: Safari shows a broken image for an MJPEG stream that Chrome plays.
"""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8090
FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error",
          "-f", "x11grab", "-draw_mouse", "0", "-video_size", "720x480", "-framerate", "30", "-i", ":99",
          "-c:v", "mjpeg", "-q:v", "4", "-f", "mjpeg", "pipe:1"]

HERE = Path(__file__).resolve().parent
LOG = Path(os.environ.get("LOG", "/data/run.jsonl"))
MEMORIES = Path(os.environ.get("MEMORIES", "/data/memories.json"))
TURNS = 20
TAIL_BYTES = 512 * 1024  # a turn is a few KB; reading the whole log every poll would grow with the run

frame = b""
newFrame = threading.Condition()


def lastTurns() -> list:
    """The last TURNS records of the run log; a line cut by the seek or still being written is skipped."""
    try:
        with LOG.open("rb") as fh:
            fh.seek(max(0, LOG.stat().st_size - TAIL_BYTES))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except FileNotFoundError:
        return []
    turns = []
    for line in lines[-TURNS - 1:]:
        try:
            turns.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return turns[-TURNS:]


def memories():
    try:
        return json.loads(MEMORIES.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def capture():
    """Run ffmpeg forever and keep the latest JPEG; restart it if it dies."""
    global frame
    while True:
        proc = subprocess.Popen(FFMPEG, stdout=subprocess.PIPE)
        assert proc.stdout is not None
        buf = b""
        while chunk := os.read(proc.stdout.fileno(), 65536):
            buf += chunk
            # A JPEG runs from FFD8 to FFD9; ffmpeg's mjpeg output has no thumbnails to confuse this.
            while (start := buf.find(b"\xff\xd8")) != -1 and (end := buf.find(b"\xff\xd9", start)) != -1:
                with newFrame:
                    frame = buf[start:end + 2]
                    newFrame.notify_all()
                buf = buf[end + 2:]
        proc.wait()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: one connection carries every frame

    def do_GET(self):
        if self.path == "/":
            self.send(200, "text/html; charset=utf-8", (HERE / "index.html").read_bytes())
        elif self.path == "/turns":
            self.send(200, "application/json", json.dumps(lastTurns()).encode())
        elif self.path == "/memories":
            self.send(200, "application/json", json.dumps(memories()).encode())
        elif self.path.startswith("/frame.jpg"):
            with newFrame:
                newFrame.wait(timeout=5)
                jpeg = frame
            self.send(200, "image/jpeg", jpeg)
        else:
            self.send_error(404)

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
