"""The page's dashboard endpoints (web/live.py on :8090): resume through /control, save and load through /games.

No model turns: tests/conftest.py holds the runner for the run, so these are quick.
No /pause here: a pause during the hold reads as the user's, and the runner would stay paused after the run.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import runnerStatus

sys.path.insert(0, "/app")
import game
import gametime

PAGE = "http://127.0.0.1:8090"
STATES = Path(__file__).parent / "states"

pytestmark = pytest.mark.skipif(runnerStatus() is None, reason="no runner on :8091 (start the box with MODEL and OLLAMA_HOST)")


def page(path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode()
    method = "GET" if body is None and path == "/status" else "POST"
    req = urllib.request.Request(PAGE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=200) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_resume_reaches_the_held_runner():
    code, status = page("/control", {"state": "running"})
    assert code == 409 and "holds the emulator" in status["error"], "the runner's refusal comes back through the page"
    status = page("/status")[1]
    assert status["paused"] and status["held"]


def test_bad_state_names_are_refused():
    for name in ["../etc/passwd", "a b", "x/y"]:
        assert page("/games/new", {"name": name})[0] == 400, name
    assert page("/games/no_such_state_here/load")[0] == 404


def test_save_then_load_returns_to_the_same_tile(pageUnlocked):
    if not (STATES / "bedroom.ss0").exists():
        pytest.skip("no tests/states/bedroom.ss0: remake it with tests/make_states.py")
    Path("/data/states").mkdir(parents=True, exist_ok=True)
    (Path("/data/states") / "test_bedroom.ss0").write_bytes((STATES / "bedroom.ss0").read_bytes())
    sys.path.insert(0, "/app/mGBA")
    from mgba_client import MGBAClient
    assert page("/games/test_bedroom/load")[0] == 200
    with MGBAClient() as client:
        gametime.sleep(client, 0.3)
        before = vars(game.position(client))
        assert page("/games/new", {"name": "test_page"})[0] == 200
        assert (Path("/data/states") / "test_page.ss0").exists()
        for _ in range(3):
            client.tap("DOWN")
            gametime.sleep(client, 0.4)
        assert vars(game.position(client)) != before, "the walk should have moved the player"
        code, status = page("/games/test_page/load")
        assert code == 200 and status["paused"] and status["held"], "a load inside the run's hold leaves it held"
        assert "test_page" in status["notice"], "the model's next report should say a save was loaded"
        gametime.sleep(client, 0.3)
        assert vars(game.position(client)) == before


def test_request_reaches_the_runner():
    code, status = page("/request", {"text": "Look around the room"})
    assert code == 200 and status["request"] == "Look around the room"
    assert page("/request", {"text": "  "})[0] == 400


def test_clear_drops_the_request():
    assert page("/request", {"text": "Look around the room"})[0] == 200
    code, status = page("/clear")
    assert code == 200 and status["request"] is None


def test_request_drops_after_its_turns(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
    from types import SimpleNamespace

    from run import Runner
    player = SimpleNamespace(step=lambda: None, observe=lambda: SimpleNamespace(note="", liveRequest=""),
                             run=lambda: None, turn=0,
                             cfg=SimpleNamespace(logPath=tmp_path / "run.jsonl"))
    runner = Runner(player, requestTurns=2)
    runner.inbox.submit("Look around the room")
    pending = runner.inbox.takePending()
    assert pending is not None
    runner.inbox.accept(pending)
    shown = []
    for _ in range(4):
        runner.observing()
        shown.append(runner.status()["request_turns_left"])
    assert shown == [1, 0, None, None], "shown for 2 turns, then dropped"


def test_turns_send_summaries_and_reports_on_demand():
    def get(path):
        with urllib.request.urlopen(PAGE + path, timeout=20) as response:
            return response.status, json.load(response)

    code, summaries = get("/turns")
    assert code == 200 and summaries
    assert all("report" not in row for row in summaries)
    expected = {"turn", "time", "map", "tile", "action", "result", "reply", "notes", "has_report"}
    assert all(expected <= set(row) for row in summaries)
    assert get("/turns?since=9999-12-31T23:59:59")[1] == []
    row = next(item for item in summaries if item["has_report"])
    path = "/report?turn=" + str(row["turn"]) + "&time=" + row["time"]
    code, detail = get(path)
    assert code == 200 and detail["report"]


def test_state_reports_facing():
    with urllib.request.urlopen(PAGE + "/state", timeout=20) as response:
        state = json.load(response)
    assert "facing" in state["player"]
    assert state["player"]["facing"] in (None, "Up", "Down", "Left", "Right")
