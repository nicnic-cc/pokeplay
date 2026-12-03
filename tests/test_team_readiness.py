"""READINESS asks for a team: a lone sweeper rates RISKY, a party of one is NOT READY unless the trainer is "alone"
(the Route 22 rival), and the line names whom to train, to what level, with `train <slot>`, for a fight and for the
Elite Four run. The run asks for a team too: a foe only one member beats one-on-one rates it RISKY, and its line
names the member whose training gives the most foes a second answer.

Live, on tests/states/cerulean_two_badges (a Lv36 Venusaur, a Lv9 Zubat, a Lv10 Sandshrew) and
tests/states/safari_center_koga (its Venusaur raised to Lv90): deploy/test-box.sh run tests/test_team_readiness.py
"""

import sys
from pathlib import Path

from one_turn import loadState, newPlayer

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "harness/battle"))
import game
from damage_calc import GameData
from matchup import (
    ELITE_CHAIN,
    MAX_LEVEL_SEARCH,
    Roster,
    assess,
    assessChain,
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
    venusaur, zubat, sandshrew = game.state(ai.client, rom=ai.maps.rom)["party"]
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
    state = game.state(ai.client, rom=ai.maps.rom)
    lead = [projectToLevel(state["party"][0], 90)] + state["party"][1:]
    ai.actions._metTrainers = lambda: set(ELITE_CHAIN)
    line = ai._chainLine({**state, "party": lead}, "lorelei")
    assert "NOT READY" in line, line
    heal = ai.actions.healAmounts()
    found = chainLevelsNeeded(data, lead, ELITE_CHAIN, roster, ai.memory.starter, ai.moveBook,
                              bagCures(state["bag"], ai.actions.itemEffects), heal)
    if found is None:
        assert f"Training any one member for {MAX_LEVEL_SEARCH} levels gives no more foes a second answer." in line, line
    else:
        assert f"slot {found[0]} to Lv{lead[found[0] - 1]['level'] + found[1]}" in line, (found, line)
        assert f"`train {found[0]}`" in line, line


def test_a_run_with_a_foe_only_the_lead_beats_is_risky_and_names_whom_to_train_for_a_second_answer():
    """Lorelei beat a Lv90 lead with five weak ones behind it six times: the lead slept and no one else could finish.
    With the state's NIDORINO at Lv55 and NIDORINA at Lv65, the lead wins Lorelei and Bruno but most of their foes have
    no second answer. Raising NIDORINA backs the most, more than raising NIDORINO by the most levels searched."""
    ai = newPlayer()
    loadState(ai, "safari_center_koga")
    state = game.state(ai.client, rom=ai.maps.rom)
    party = state["party"]
    roster, data, run, heal = Roster.load(), GameData.load(), ("lorelei", "bruno"), ai.actions.healAmounts()
    # the bag and the foes' items as the line reads them
    bag = {"heals": bagHeals(state["bag"], heal), "book": ai.moveBook,
           "cures": bagCures(state["bag"], ai.actions.itemEffects), "amounts": heal}
    weak = [projectToLevel(party[0], 90), *party[1:3], projectToLevel(party[3], 55), projectToLevel(party[4], 65),
            party[5]]
    report = assessChain(data, weak, run, roster, "bulbasaur", **bag)
    assert report["verdict"] == "risky" and report["backed"] < report["foes"] == 10, report
    assert f"only {report['backed']} of 10 foes have a second answer" in report["summary"], report["summary"]

    def backedWith(slot: int, extra: int) -> int:
        raised = [*weak[:slot - 1], projectToLevel(weak[slot - 1], weak[slot - 1]["level"] + extra), *weak[slot:]]
        return assessChain(data, raised, run, roster, "bulbasaur", **bag)["backed"]

    found = chainLevelsNeeded(data, weak, run, roster, "bulbasaur", bag["book"], bag["cures"], bag["amounts"])
    assert found is not None and found[0] == 5 and found[2] == backedWith(5, found[1]) > report["backed"], found
    assert backedWith(5, found[1] - 1) < found[2] and backedWith(4, MAX_LEVEL_SEARCH) < found[2], found
    ai.actions._metTrainers = lambda: {"bruno"}
    line = ai._chainLine({**state, "party": weak}, "lorelei")
    assert "RISKY" in line and f"slot 5 to Lv{65 + found[1]}" in line and "`train 5`" in line, line
    assert f"{found[2]} of 10 foes have one" in line, line
