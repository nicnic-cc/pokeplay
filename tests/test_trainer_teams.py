"""The boss teams in trainers.json: each equals what the ROM holds, every move is one the calculator knows, a rival's
variants hold the starter that beats yours, and the calculator judges Misty and the Champion for the party saved
in cerulean_two_badges.

Live, on tests/states/cerulean_two_badges: deploy/test-box.sh run tests/test_trainer_teams.py
"""

import os
import sys
from pathlib import Path

import pytest
from one_turn import loadState, newPlayer

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness/battle", ROOT / "harness/locationTracking", ROOT / "harness/mGBA"):
    sys.path.insert(0, str(p))
import game
import trainer_dump
from damage_calc import GameData
from matchup import Roster, assess
from objectives import starterOf

KEYS = list(trainer_dump.ENTRIES)
STARTERS = ("bulbasaur", "charmander", "squirtle")


def romPath() -> str:
    roms = sorted((ROOT / "rom").glob("*.gba"))
    if not os.environ.get("ROM") and not roms:
        pytest.skip("no ROM")
    return os.environ.get("ROM") or str(roms[0])


@pytest.mark.noemu
def test_every_entry_matches_the_rom_and_a_rival_holds_the_starter_that_beats_yours():
    assert trainer_dump.problems(trainer_dump.RomTables(romPath()), Roster.load().data) == []


@pytest.mark.noemu
@pytest.mark.parametrize("key", KEYS)
def test_every_team_loads_for_every_starter_and_its_moves_are_in_the_calculator(key):
    roster, data = Roster.load(), GameData.load()
    for starter in STARTERS:
        team = roster.team(key, variant=starter)
        assert team, f"{key} has no team for {starter}"
        for mon in team:
            assert mon["moves"], f"{key}: {mon['species']} has no moves"
            for move in mon["moves"]:
                data.move(move["name"])


def test_the_calculator_judges_misty_and_the_champion_for_the_saved_party():
    ai = newPlayer()
    loadState(ai, "cerulean_two_badges")
    party = game.state(ai.client, rom=ai.maps.rom)["party"]
    starter = starterOf(party)
    assert starter, party
    roster, data = Roster.load(), GameData.load()
    verdicts = {}
    for key in ("misty", "champion"):
        team = roster.team(key, variant=starter)
        report = assess(data, party, team)
        assert len(report["coverage"]) == len(team)
        assert all(c["best"]["yourMove"] for c in report["coverage"] if c["covered"])
        verdicts[key] = report["verdict"]
    assert verdicts["champion"] == "not_ready", verdicts


@pytest.mark.noemu
def test_assess_counts_the_pp_a_party_has_left_when_it_is_not_healed():
    roster, data = Roster.load(), GameData.load()
    team = roster.team("rival-silph", variant="bulbasaur")
    ace = max(roster.team("rival-silph", variant="charmander"), key=lambda mon: mon["level"])

    def party(pp: int) -> list:
        return [{**ace, "moves": [{**move, "pp": pp} for move in ace["moves"]]}]

    full = assess(data, party(99), team, healed=False)
    assert full["sweepers"][0]["log"] == assess(data, party(99), team, healed=True)["sweepers"][0]["log"]
    spent = assess(data, party(1), team, healed=False)["sweepers"][0]
    assert spent["hpLeft"] < full["sweepers"][0]["hpLeft"] or not spent["survives"]
    none = assess(data, party(0), team, healed=False)["sweepers"][0]
    assert not none["survives"] and "can't damage" in none["log"][0]
