"""Sweep repros for web/live.py: the page's save when the runner API is down, and two overlapping stills.

No sockets: runner and stateCommand are patched.
"""

import sys
import threading
import time
import urllib.error

import pytest

sys.path.insert(0, "/repo/web")
import conftest
import live

pytestmark = pytest.mark.noemu


@pytest.fixture(autouse=True)
def ownLock(monkeypatch, tmp_path):
    """The page takes the emulator lock, which this run's liveGame may hold: give it one of its own."""
    monkeypatch.setattr(conftest, "LOCK", str(tmp_path / "emu.lock"))


def handler():
    h = live.Handler.__new__(live.Handler)  # no request: only save/still run
    h.sent = []
    h.json = lambda code, body: h.sent.append((code, body))
    return h


def test_save_still_reaches_the_emulator_when_the_runner_is_down(monkeypatch):
    """A save needs no runner: SAVE is sent and the reply is 200."""
    commands = []

    def down(*_args, **_kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(live, "runner", down)
    monkeypatch.setattr(live, "stateCommand", lambda line: commands.append(line) or "OK")
    h = handler()
    try:
        h.save("orchard")
    except OSError:
        pass  # do_POST would turn this into a 502
    assert commands == ["SAVE orchard"]
    assert h.sent and h.sent[0][0] == 200


def test_control_save_with_a_runner_sends_save(monkeypatch):
    commands = []
    monkeypatch.setattr(live, "runner", lambda *a, **k: (200, {"paused": False, "busy": False}))
    monkeypatch.setattr(live, "stateCommand", lambda line: commands.append(line) or "OK")
    h = handler()
    h.save("orchard")
    assert commands == ["SAVE orchard"] and h.sent[0][0] == 200


def test_a_second_still_does_not_send_while_the_runner_is_unpaused(monkeypatch):
    """Two overlapping stills: no state command may be sent while the first has already resumed the runner."""
    lock = threading.Lock()
    world = {"paused": False, "busy": True}  # a turn is in flight when the first still starts
    events = []

    def fakeRunner(method, path, body=None):
        with lock:
            if path in ("/pause", "/hold"):
                world["paused"] = True
            elif path in ("/resume", "/release"):
                world["paused"] = False
                events.append("resume")
            elif path == "/status":
                return 200, dict(world)
            return 200, dict(world)

    def fakeState(line):
        with lock:
            events.append(("send", line, world["paused"]))
        return "OK"

    def turnEnds():
        time.sleep(0.5)  # noqa: TID251 a fake runner has no emulator
        world["busy"] = False

    monkeypatch.setattr(live, "runner", fakeRunner)
    monkeypatch.setattr(live, "stateCommand", fakeState)
    threading.Thread(target=turnEnds).start()
    first, second = handler(), handler()
    threads = [threading.Thread(target=first.still, args=("SAVE one",)),
               threading.Thread(target=second.still, args=("SAVE two",))]
    threads[0].start()
    # the second sees the runner already paused by the first, so it will not resume it itself
    time.sleep(0.1)  # noqa: TID251
    threads[1].start()
    for t in threads:
        t.join(10)

    sends = [e for e in events if isinstance(e, tuple)]
    assert sends and all(paused for _, _, paused in sends), events
