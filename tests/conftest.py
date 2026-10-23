"""Tests load their own states into the emulator the model plays: keep the live game safe around them.

If the runner is up, pause it and save the game as `pretest` first; afterwards load it back, clear any test request, resume.
A run made only of `noemu` tests skips all of that.
"""

import json
import socket
import time
import urllib.request

import pytest

API = "http://127.0.0.1:8091"


def api(path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    method = "GET" if path == "/status" else "POST"
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)


def runnerStatus() -> dict | None:
    try:
        return api("/status")
    except OSError:
        return None


def waitFor(check, timeout: float, what: str) -> dict:
    """Poll /status until check(status) holds; a model turn can take a while."""
    end, status = time.time() + timeout, {}
    while time.time() < end:
        status = api("/status")
        if check(status):
            return status
        time.sleep(0.5)
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}: {status}")


def pauseAndSettle() -> dict:
    api("/pause")
    return waitFor(lambda s: not s["busy"], 180, "the turn in flight to finish")


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


def pytest_configure(config):
    config.addinivalue_line("markers", "noemu: needs no emulator, so the live game is not paused for it")


@pytest.fixture(scope="session", autouse=True)
def liveGame(request):
    if all(item.get_closest_marker("noemu") for item in request.session.items) or runnerStatus() is None:
        yield
        return
    pauseAndSettle()
    assert stateCommand("SAVE pretest") == "OK"
    yield
    api("/pause")
    pauseAndSettle()
    assert stateCommand("LOAD pretest") == "OK"
    api("/loaded", {"name": "pretest"})  # else the model's next report names the last test save
    api("/clear")
    api("/resume")
