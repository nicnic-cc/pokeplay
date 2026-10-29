"""Actions._requireActionMenu when the battle message appears between its two reads of the pages: it ends in an
ActionError, a return or a retry, never a TypeError (pages[None]).

No emulator: Actions is built without __init__ and its client and screen reads are stubs.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/battle")]
import actions


def _actions(monkeypatch):
    calls = []

    def pages(_client):
        calls.append(1)
        return ([], None) if len(calls) == 1 else (["Wild PIDGEY appeared!"], 0)

    monkeypatch.setattr(actions, "battlePages", pages)
    monkeypatch.setattr(actions, "battleMenu", lambda _callback2: "")
    monkeypatch.setattr(actions, "battleText", lambda _client: "Wild PIDGEY appeared!")
    a = actions.Actions.__new__(actions.Actions)
    client = SimpleNamespace(screen=lambda: {"callback2": None}, game_state=lambda: {"in_battle": True})
    vars(a).update(client=client, battleSaid=[], autoPresses=0, observation=None)
    a._gameDeadline = lambda _seconds: (lambda: True)
    a._gameSleep = lambda _seconds: None
    a._menuTap = lambda _button, times=1: None
    a._heardInBattle = lambda _text: None
    a._pagePrinted = lambda: True
    a._turnPage = lambda: None
    a._inBattle = lambda: True
    return a


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_page_that_appears_between_the_two_reads_is_no_typeerror(monkeypatch, run):
    a = _actions(monkeypatch)
    try:
        a._requireActionMenu()
    except actions.ActionError:
        pass
