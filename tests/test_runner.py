"""The play runner (harness/run.py) on the live box: pause holds turns, resume brings them back, a request reaches the model.

Needs the box started with MODEL and OLLAMA_HOST, and the model reachable. Leaves the runner paused for the next tests.
"""

import json
import shutil
import time
from pathlib import Path

import pytest
from conftest import api, pauseAndSettle, runnerStatus, stateCommand, waitFor

LOG = Path("/data/run.jsonl")
STATES = Path(__file__).parent / "states"

pytestmark = pytest.mark.skipif(runnerStatus() is None, reason="no runner on :8091 (start the box with MODEL and OLLAMA_HOST)")


@pytest.fixture(autouse=True)
def bedroom():
    if not (STATES / "bedroom.ss0").exists():
        pytest.skip("no tests/states/bedroom.ss0: remake it with tests/make_states.py")
    Path("/data/states").mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / "bedroom.ss0", "/data/states/test_bedroom.ss0")
    pauseAndSettle()
    assert stateCommand("LOAD test_bedroom") == "OK"
    yield
    pauseAndSettle()


def playOneTurn() -> dict:
    turn = api("/resume")["turn"]
    waitFor(lambda s: s["turn"] > turn, 180, "a turn")
    return pauseAndSettle()


def test_pause_holds_turns_and_resume_continues():
    held = playOneTurn()
    time.sleep(10)
    assert api("/status")["turn"] == held["turn"]
    playOneTurn()


def test_request_shows_in_the_next_report():
    api("/clear")
    api("/request", {"text": "Go down the stairs"})
    verdict = waitFor(lambda s: s["verdict"], 120, "the referee's verdict")["verdict"]
    assert verdict["accepted"], verdict
    logged = LOG.stat().st_size if LOG.exists() else 0
    playOneTurn()
    with LOG.open() as fh:
        fh.seek(logged)
        report = json.loads(fh.readline())["report"]
    assert "SOMETHING JUST CAME IN" in report and "Go down the stairs" in report
    api("/clear")
