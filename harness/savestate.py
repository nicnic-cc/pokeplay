"""One line to the savestate server (harness/mGBA/savestate.lua): the runner's autosave and boot load, the page's
save and load, and the test scripts. The server answers OK or ERR|why; each caller keeps its own timeout.
"""

import socket
import time

SAVESTATE = ("127.0.0.1", 54322)  # mGBA/savestate.lua


def stateCommand(line: str, wait: float = 0.0, timeout: float = 10.0) -> str:
    """One line to the savestate server; it answers OK or ERR|why. wait: seconds to keep retrying a refused connection."""
    end = time.monotonic() + wait
    while True:
        try:
            s = socket.create_connection(SAVESTATE, timeout=timeout)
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
