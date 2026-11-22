"""READINESS asks for a team: a lone sweeper rates RISKY, a party of one is NOT READY unless the trainer is "alone"
(the Route 22 rival), and the line names whom to train, to what level, with `train <slot>`, for a fight and for the
Elite Four run.

Live, on tests/states/cerulean_two_badges (a Lv36 Venusaur, a Lv9 Zubat, a Lv10 Sandshrew) and
tests/states/safari_center_koga (its Venusaur raised to Lv90): deploy/test-box.sh run tests/test_team_readiness.py
"""

import sys
from pathlib import Path

from one_turn import loadState, newPlayer

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "harness/battle"))
from damage_calc import GameData
from matchup import (
    ELITE_CHAIN,
    MAX_LEVEL_SEARCH,
    Roster,
    assess,
    bagCures,
    bagHeals,
    chainLevelsNeeded,
    levelsNeeded,
    projectToLevel,
    summarize,
    waysToReady,
)


def _cerulean():
    ai = newPlayer()
    loadState(ai, "cerulean_two_badges")
    venusaur, zubat, sandshrew = ai.client.game_state()["party"]
    return ai, venusaur, zubat, sandshrew, Roster.load(), GameData.load()


def test_a_lone_sweeper_is_risky_a_split_team_is_ready_and_one_pokemon_needs_an_alone_trainer():
    ai, venusaur, zubat, sandshrew, roster, data = _cerulean()
    # Venusaur sweeps Misty. The Zubat covers STARYU from about Lv28, so Lv20 leaves Venusaur alone and Lv30 does not.
    for party, trainer, verdict in [
        ([venusaur, projectToLevel(zubat, 20), sandshrew], "misty", "risky"),
        ([venusaur, projectToLevel(zubat, 30), sandshrew], "misty", "ready"),
        ([projectToLevel(sandshrew, 25)], "brock", "not_ready"),
        ([projectToLevel(sandshrew, 25)], "rival-route22", "ready"),
    ]:
        team, alone = roster.team(trainer, variant="bulbasaur"), roster.alone(trainer)
        report = assess(data, party, team, book=ai.moveBook, alone=alone)
        ways = waysToReady(data, party, team, (), ai.moveBook, alone=alone) if verdict != "ready" else None
        line = summarize(report, trainer, ways=ways)
        assert report["verdict"] == verdict, (trainer, line)
        if verdict == "risky":
            assert "slot 2 to Lv" in line and "`train 2`" in line, line
        if len(party) == 1 and verdict == "not_ready":
            assert "one Pokemon can't cover" in line, line


def test_levels_needed_names_a_member_for_a_fight_and_for_the_elite_four_run():
    ai, venusaur, zubat, sandshrew, roster, data = _cerulean()
    party = [venusaur, projectToLevel(zubat, 20), sandshrew]
    found = levelsNeeded(data, party, roster.team("misty"), book=ai.moveBook)
    assert found is not None and found[0] == 2 and 1 <= found[1] <= MAX_LEVEL_SEARCH, found

    loadState(ai, "safari_center_koga")
    state = ai.client.game_state()
    lead = [projectToLevel(state["party"][0], 90)] + state["party"][1:]
    ai.actions._metTrainers = lambda: set(ELITE_CHAIN)
    line = ai._chainLine({**state, "party": lead}, "lorelei")
    assert "NOT READY" in line, line
    heal = ai.actions.healAmounts()
    found = chainLevelsNeeded(data, lead, ELITE_CHAIN, roster, ai.memory.starter, bagHeals(state["bag"], heal),
                              ai.moveBook, bagCures(state["bag"], ai.actions.itemEffects), heal)
    if found is None:
        assert f"Training any one member for {MAX_LEVEL_SEARCH} levels does not make the run READY." in line, line
    else:
        assert f"slot {found[0]} to Lv{lead[found[0] - 1]['level'] + found[1]}" in line, (found, line)
        assert f"`train {found[0]}`" in line, line

