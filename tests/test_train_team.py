"""`train` gives the lead back after the fight, `train team <level>` walks the team up, and grass is picked by the member.

Live, on tests/states/moon_b2f_hm01 (IVYSAUR Lv30 in slot 1, ZUBAT Lv9 in slot 2). A box cannot play a wild battle, so
goTrain is stubbed and the level gain faked: what stays unchecked here is the real level-up loop.
deploy/test-box.sh run tests/test_train_team.py
"""

import pytest
from one_turn import loadState, newPlayer  # puts the harness and battle/ on the path
from test_train_member import _train

from matchup import projectToLevel  # isort: skip
from pursuit import survivesGrass  # isort: skip


def _order(ai) -> list:
    return [mon["species"] for mon in ai.client.game_state()["party"]]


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
    assert calls[0]["member"]["species"] == "ZUBAT", calls
    if backAt == "heal":
        assert _order(ai) == ["ZUBAT", "IVYSAUR"], result
        result = ai._perform("heal", [], ai.observe())
    assert _order(ai) == ["IVYSAUR", "ZUBAT"] and "NOODLE (IVYSAUR) Lv30 leads now" in result, result


def test_train_team_swaps_each_member_in_and_ends_in_the_starting_order():
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    calls = _stubWalk(ai, "encountered")
    gained = []
    real = ai.client.game_state

    def game_state(*a, **kw):
        state = real(*a, **kw)
        for mon in state.get("party") or []:
            if gained and mon["species"] == "ZUBAT":
                mon["level"] = 12
        return state

    ai.client.game_state = game_state
    first = _train(ai, "team", "12")
    assert _order(ai) == ["ZUBAT", "IVYSAUR"] and calls[0]["member"]["species"] == "ZUBAT", first
    gained.append(True)
    last = _train(ai, "team", "12")
    assert _order(ai) == ["IVYSAUR", "ZUBAT"] and len(calls) == 1, last
    assert "the team is trained" in last and "NOODLE (IVYSAUR) Lv30" in last, last


def test_a_member_far_below_the_wild_levels_is_not_sent_into_them():
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    lead = ai.client.game_state()["party"][0]
    fix, _ = ai.nav.observe()
    assert fix is not None
    here = fix["mapName"]
    assert not survivesGrass(projectToLevel(lead, 2), ai.nav.pf.encountersOn(here), "grass")
    assert survivesGrass(lead, ai.nav.pf.encountersOn(here), "grass")
    out = ai.nav.goTrain(maxSteps=30, member=projectToLevel(lead, 2))
    assert out["status"] == "no_route" and out["steps"] == 0, out
