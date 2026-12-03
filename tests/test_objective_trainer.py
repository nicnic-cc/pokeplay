"""The current objective's trainer in PLACES YOU CAN WALK TO: listed past destinationLimit with no tag, found by his ROM
trainer ids (trainers.json "ids"), and named when no route reaches him.

Live, on tests/states/hideout_b4f_pacing (Rocket Hideout B3F, the objective is to beat Giovanni on B4F, about 130
steps off once its door grunts are set beaten), and ROM-only checks. deploy/test-box.sh run tests/test_objective_trainer.py
"""

import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/battle")]
import game
import player_ai
import rommaps
from matchup import Roster
from objectives import ObjectiveBook
from pathfinder import Pathfinder

# Objective trainers no object on any map carries: their battle starts from a trigger as the player walks up.
NO_STANDING_OBJECT = {"rival-route22", "rival-pokemon-tower", "rival-route22-late", "champion", "giovanni-silph"}
SAVE_BLOCK1, FLAGS_AT = 0x03005008, 0xEE0  # gSaveBlock1Ptr, SaveBlock1.flags
# TRAINER_TEAM_ROCKET_GRUNT_16 and _17 beaten: the state has them unbeaten, so B4F's load script shuts Giovanni's end
DOOR_GRUNTS = (0x500 + 366, 0x500 + 367)


def _beatDoorGrunts(client):
    """Set by POKE, as tests/test_screens.py's setFlag."""
    for flag in DOOR_GRUNTS:
        at = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + FLAGS_AT + flag // 8
        client.send(f"POKE|{at:08X}|{client.peek(at, 1)[0] | 1 << flag % 8:02x}")


def test_giovanni_is_listed_past_the_cap():
    from one_turn import loadState, newPlayer

    ai = newPlayer()
    loadState(ai, "hideout_b4f_pacing")
    _beatDoorGrunts(ai.client)
    obs = ai.observe()
    objective = ai.book.current(ai.memory)
    assert objective is not None and objective.trainer == "giovanni-hideout"
    reachable = [e for e in obs.destinations if e["found"]]
    at = next(i for i, e in enumerate(reachable) if e.get("objective"))
    assert reachable[at]["name"] == "BOSS GIOVANNI" and at >= ai.cfg.destinationLimit

    places = obs._places(ai.cfg.destinationLimit)

    assert "BOSS GIOVANNI  [trainer] on 1-45-RocketHideout_B4F" in places, places


def test_the_rival_on_7f_is_judged_as_the_party_is_now_on_the_giovanni_objective():
    from one_turn import loadState, newPlayer

    ai = newPlayer()
    loadState(ai, "live_silph_now")  # Venusaur Lv69 with Solar Beam at 0 PP and Razor Leaf at 8
    state = game.state(ai.client, rom=ai.maps.rom)
    ai.memory.data["starter"] = "bulbasaur"
    objective = next(o for o in ai.book.objectives if o.id == "beat-giovanni-silph")
    lines = ai._foeLines(state, objective)
    assert len(lines) == 1 and lines[0].startswith(
        "READINESS vs RIVAL, with your party's HP and PP as they are now: NOT READY"), lines


@pytest.mark.noemu
def test_every_objective_trainer_stands_on_some_map():
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    maps = rommaps.RomMaps(str(roms[0]))
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf._buildSemanticIndexes()
    carried, roster = {t for ids in pf.objectTrainers.values() for t in ids}, Roster.load()
    standing = {o.trainer for o in ObjectiveBook.load().objectives
                if o.trainer and "ready_for" not in o.done and set((roster.get(o.trainer) or {})["ids"]) & carried}
    wanted = {o.trainer for o in ObjectiveBook.load().objectives if o.trainer and "ready_for" not in o.done}
    assert wanted - standing == NO_STANDING_OBJECT


def _places(*entries) -> str:
    obs = player_ai.Observation(turn=1, state={}, fix=None)
    obs.destinations = list(entries)
    return obs._places(10)


GIOVANNI = {"kind": "object", "category": "trainer", "name": "BOSS GIOVANNI", "map": "1-45-RocketHideout_B4F",
            "tile": (19, 4), "found": False, "steps": None, "objective": True}
DOOR = {"kind": "exit", "category": "exit", "name": "Route 1", "map": "3-19-Route1", "tile": (0, 0), "found": True,
        "steps": 3}


@pytest.mark.noemu
def test_an_objective_with_no_route_is_said_and_none_without_one():
    said = "Not listed: BOSS GIOVANNI on Rocket Hideout B 4F: no route there from here is known."
    assert said in _places(DOOR, GIOVANNI)
    assert "GIOVANNI" not in _places(DOOR)
    assert "GIOVANNI" not in _places(DOOR, {**GIOVANNI, "objective": False})


@pytest.mark.noemu
def test_a_ready_for_objective_pins_no_trainer():
    ai = cast(player_ai.PlayerAI, SimpleNamespace(roster=Roster.load(), nav=SimpleNamespace(pf=SimpleNamespace(
        objectTrainers={("6-2-PewterCity_Gym", 6, 5): [414]}))))
    book = {o.id: o for o in ObjectiveBook.load().objectives}
    for objective, marked in (("train-for-brock", False), ("beat-brock", True)):
        found = [{"kind": "object", "map": "6-2-PewterCity_Gym", "tile": (6, 5)}]
        player_ai.PlayerAI._markObjectiveTrainer(ai, found, book[objective])
        assert bool(found[0].get("objective")) == marked, objective
