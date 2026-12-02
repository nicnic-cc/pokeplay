"""`train` gives the lead back after the fight, and `train team <level>` walks the team up.

Live, on tests/states/moon_b2f_hm01 (IVYSAUR Lv30 in slot 1, ZUBAT Lv9 in slot 2). A box cannot play a wild battle, so
goTrain is stubbed and the level gain faked: what stays unchecked here is the real level-up loop.
deploy/test-box.sh run tests/test_train_team.py
"""

import game
import pytest
from one_turn import loadState, newPlayer  # puts the harness and battle/ on the path
from test_train_member import _train


def _order(ai) -> list:
    return [mon["species"] for mon in game.state(ai.client, rom=ai.maps.rom)["party"]]


def _stubWalk(ai, status: str) -> list:
    calls = []
    result = {"status": status, "goal": "train", "steps": 0, "reason": "stub"}
    ai.nav.goTrain = lambda *a, **kw: calls.append(kw) or result
    return calls


@pytest.mark.parametrize("status, backAt", [("no_encounter", "train"), ("encountered", "heal")])
def test_the_old_lead_goes_back_when_the_training_ends(status, backAt):
    """A battle is the model's: after one the lead returns at the next command that leaves the grass."""
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    calls = _stubWalk(ai, status)
    ai.nav.goHeal = lambda *a, **kw: {"status": "healed", "goal": "heal", "steps": 0, "reason": "stub"}
    result = _train(ai, "2")
    assert len(calls) == 1, calls
    if backAt == "heal":
        assert _order(ai) == ["ZUBAT", "IVYSAUR"], result
        result = ai._perform("heal", [], ai.observe())
    assert _order(ai) == ["IVYSAUR", "ZUBAT"] and "NOODLE (IVYSAUR) Lv30 leads now" in result, result


def test_train_team_swaps_each_member_in_and_ends_in_the_starting_order(monkeypatch):
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    calls = _stubWalk(ai, "encountered")
    gained = []
    real = game.state

    def game_state(*a, **kw):
        state = real(*a, **kw)
        for mon in state.get("party") or []:
            if gained and mon["species"] == "ZUBAT":
                mon["level"] = 12
        return state

    monkeypatch.setattr(game, "state", game_state)
    first = _train(ai, "team", "12")
    assert _order(ai) == ["ZUBAT", "IVYSAUR"] and len(calls) == 1, first
    gained.append(True)
    last = _train(ai, "team", "12")
    assert _order(ai) == ["IVYSAUR", "ZUBAT"] and len(calls) == 1, last
    assert "the team is trained" in last and "NOODLE (IVYSAUR) Lv30" in last, last

