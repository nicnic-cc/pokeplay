"""Sweep repros for web/live.py: the page's save when the runner API is down, and two overlapping stills.

No sockets: runner and stateCommand are patched.
"""

import sys
import threading
import time
import urllib.error

import pytest

sys.path.insert(0, "/repo/web")
import emulator_lock
import live

pytestmark = pytest.mark.noemu


@pytest.fixture(autouse=True)
def ownLock(monkeypatch, tmp_path):
    """The page takes the emulator lock, which this run's liveGame may hold: give it one of its own."""
    monkeypatch.setattr(emulator_lock, "LOCK", str(tmp_path / "emu.lock"))


class OfflineHandler(live.Handler):
    """No request: record what the handler sends."""

    def __init__(self):
        self.sent = []

    def json(self, code, body):
        self.sent.append((code, body))

    def send(self, code, kind, body):
        self.sent.append((code, kind, body))


def handler():
    return OfflineHandler()


def test_the_page_is_the_dashboard_at_root():
    h = handler()
    for path in ("/", "/?x=1", "/app.js?v=pp2", "/style.css?v=pp2", "/favicon.svg?v=pp3"):
        h.path = path
        h.do_GET()
    assert [s[0] for s in h.sent] == [200] * 5
    assert b"pokeplay" in h.sent[0][2] and b"Field Log" in h.sent[0][2]
    assert h.sent[1][2] == (live.HERE / "dashboard" / "index.html").read_bytes()
    assert h.sent[2][2] == (live.HERE / "dashboard" / "app.js").read_bytes()
    assert h.sent[3][2] == (live.HERE / "dashboard" / "style.css").read_bytes()
    assert h.sent[4][2] == live.FAVICON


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


def test_a_request_with_no_verdict_is_still_pending_not_accepted(monkeypatch):
    """The referee did not answer in SETTLE_SECONDS: the request stays pending, so the page must not say accepted."""
    monkeypatch.setattr(live, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(live, "runner", lambda *a, **k: (200, {"text": "walk to Route 3"}))
    h = handler()
    h.submit(b'{"text": "walk to Route 3"}')
    (code, body), = h.sent
    assert code == 504
    assert "still pending" in body["error"]


def test_a_request_with_a_verdict_comes_back_as_the_runner_sent_it(monkeypatch):
    verdict = {"verdict": {"accepted": True}}
    monkeypatch.setattr(live, "runner", lambda *a, **k: (200, verdict))
    h = handler()
    h.submit(b'{"text": "walk to Route 3"}')
    assert h.sent == [(200, verdict)]
