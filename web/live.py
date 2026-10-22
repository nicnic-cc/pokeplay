"""Live view: one ffmpeg grabs the virtual screen, this hands its frames to any number of browsers.

The page fetches one JPEG at a time: Safari shows a broken image for an MJPEG stream that Chrome plays.
"""

import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8090
FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error",
          "-f", "x11grab", "-draw_mouse", "0", "-video_size", "720x480", "-framerate", "30", "-i", ":99",
          "-c:v", "mjpeg", "-q:v", "4", "-f", "mjpeg", "pipe:1"]

PAGE = b"""<!doctype html><meta charset="utf-8"><title>pokeplay</title>
<style>body{margin:0;background:#111;display:grid;place-items:center;min-height:100vh}
img{width:min(100vw,720px);image-rendering:pixelated}</style>
<img alt="game">
<script>
// Fetch frames one after another; the server holds each request until a new frame exists.
// fetch() after "load", not img.src: image loads keep the page "loading" and Chrome's tab spinner on.
const img = document.querySelector("img");
async function loop() {
  for (;;) {
    try {
      const blob = await (await fetch("/frame.jpg", { cache: "no-store" })).blob();
      const old = img.src;
      img.src = URL.createObjectURL(blob);
      await img.decode();
      if (old) URL.revokeObjectURL(old);
    } catch {
      await new Promise(r => setTimeout(r, 1000));
    }
  }
}
addEventListener("load", loop);
</script>"""

frame = b""
newFrame = threading.Condition()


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
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)
        elif self.path.startswith("/frame.jpg"):
            with newFrame:
                newFrame.wait(timeout=5)
                jpeg = frame
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpeg)
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=capture, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
