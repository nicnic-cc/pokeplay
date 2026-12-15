"""Tests load their own states into the emulator the model plays: keep the live game safe around them.

If the runner is up, hold it (/hold) and save the game as `pretest` first; afterwards load it back, clear any test request, /release.
A /pause during the run counts as the user's Pause and keeps the runner paused after it, so tests never send one.
A run made only of `noemu` tests skips all of that. emulatorLock keeps two runs (pytest, one_turn.py) from loading over each other.
"""

import fcntl
import json
import sys
import time
import urllib.request
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))
from emulator_lock import emulatorLock  # re-export for one_turn.py and hold.py
from savestate import stateCommand as _stateCommand

stateCommand = partial(_stateCommand, timeout=5)  # the test scripts' own timeout; one_turn.py and hold.py re-export it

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
    end, status = time.time() + timeout, {}  # noqa: TID251 a wait on the runner and the model, not the game
    while time.time() < end:  # noqa: TID251
        status = api("/status")
        if check(status):
            return status
        time.sleep(0.5)  # noqa: TID251
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}: {status}")


def pytest_configure(config):
    config.addinivalue_line("markers", "noemu: needs no emulator, so the live game is not paused for it")


STATES = Path(__file__).resolve().parent / "states"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """A clone has only the intro states that make_states.py makes: a test that opens any other state skips, naming it.
    One rule here, so a new test that reads a state needs no skip of its own."""
    report = yield
    error = call.excinfo.value if call.excinfo else None
    if isinstance(error, FileNotFoundError) and error.filename and Path(error.filename).resolve().parent == STATES:
        name = Path(error.filename).name
        report.outcome = "skipped"
        report.longrepr = (str(item.path), item.location[1] or 0,
                           f"Skipped: no tests/states/{name}: a state from a played game, tests/make_states.py makes only the intro states")
    return report


@pytest.fixture(scope="session", autouse=True)
def liveGame(request):
    if all(item.get_closest_marker("noemu") for item in request.session.items):
        yield
        return
    with emulatorLock() as lock:
        if runnerStatus() is None:
            yield lock
            return
        astray = False  # the emulator holds a test's game, not the live one
        try:  # from /hold on, whatever fails still ends in /release
            api("/hold")  # pauses, and /resume is refused until /release
            waitFor(lambda s: not s["busy"], 180, "the turn in flight to finish")
            assert stateCommand("SAVE pretest") == "OK"
            astray = True
            yield lock
            assert stateCommand("LOAD pretest") == "OK"
            astray = False
            api("/loaded", {"name": "pretest"})  # else the model's next report names the last test save
            api("/clear")
        finally:
            if astray:
                api("/pause")  # the model must not play on from a test's game
            api("/release")  # resumes only if the runner was playing and nobody paused since: a test must not /pause


@pytest.fixture(autouse=True)
def romTilesUnchanged():
    """An earlier test's RomMaps.show() leaves tiles' changed tiles set for the whole process, and a RomMaps built
    after it bakes them into its blockedSteps and forced: a split run, one process per box, hides it."""
    if tiles := sys.modules.get("tiles"):  # not imported yet: nothing set
        tiles.setChanged({})


@pytest.fixture(scope="module", autouse=True)
def romMapsFresh():
    """Every Pathfinder shares rommaps.need()'s grids, and show() painted them for an earlier file's game. Per file,
    not per test: a file's planner and the RomMaps navigator calls must stay one, or lift marks miss the planner."""
    if rommaps := sys.modules.get("rommaps"):  # not imported yet: nothing built
        rommaps.load.cache_clear()


@pytest.fixture
def pageUnlocked(liveGame):
    """The page refuses save, load and presses while a test run has the emulator lock: let go of it for one test."""
    if liveGame is None:
        yield
        return
    fcntl.flock(liveGame, fcntl.LOCK_UN)
    try:
        yield
    finally:
        fcntl.flock(liveGame, fcntl.LOCK_EX)
