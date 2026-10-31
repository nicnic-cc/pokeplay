"""Lifts (pokefirered *_Elevator maps): every floor a lift's panel offers is a planner link out of its doors, and
a floor the panel refuses without a flag is shut until it is set. Giovanni's end of Rocket Hideout B4F is reached
only by the lift, which needs the lift key. No connection in the ROM lands where a step sends the walk back out.

Reads the ROM, and plays tests/states/silph_elevator_5f_set for a walk onto a door: deploy/test-box.sh run tests/test_lifts.py
"""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking")]
import rommaps
import tiles
from one_turn import loadState, newPlayer
from pathfinder import Pathfinder

# floors per lift, counted in pokefirered's *_Elevator/scripts.inc: the panel's To* scripts
FLOORS = {"RocketHideout_Elevator": 3, "SilphCo_Elevator": 11, "CeladonCity_DepartmentStore_Elevator": 5,
          "TrainerTower_Elevator": 1}
LIFT_KEY = 677  # FLAG_CAN_USE_ROCKET_HIDEOUT_LIFT


@pytest.fixture(scope="module")
def maps() -> rommaps.RomMaps:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return rommaps.RomMaps(str(roms[0]))


@pytest.fixture(scope="module")
def planner(maps) -> Iterator[Pathfinder]:
    pf = Pathfinder()
    pf.tileData, pf.connections = maps.tileData, maps.connections
    pf.mapGraph.clear()  # Pathfinder() built it from rommaps.need()'s own connections, which show() never marks
    pf._buildMapGraph()
    pf._buildSemanticIndexes()
    pf._reachCache = {}
    yield pf
    maps.show(pf, set())
    tiles.setChanged({})


def _named(maps, suffix):
    return next(name for name in maps.names.values() if name.split("-", 2)[2] == suffix)


@pytest.mark.noemu
def test_every_floor_a_lift_offers_is_planned_to(maps, planner):
    maps.show(planner, {LIFT_KEY})
    found = {}
    for (bank, number), name in maps.names.items():
        rides = rommaps.lifts(maps.rom, bank, number)
        if not rides:
            continue
        found[name.split("-", 2)[2]] = len(rides)
        # where the walk stands inside: the lift's landing from its first floor
        inside = next(tuple(c["toTile"]) for conns in maps.connections.values() for c in conns if c["toMap"] == name)
        for line, to, tile, _, _ in rides:
            links = [c for c in maps.connections[name] if c["type"] == "lift" and c["line"] == line]
            landing = maps._walkedOn(to, tile)
            assert links and all(c["toMap"] == maps.names[to] and tuple(c["toTile"]) == landing for c in links), (name, line)
            plan = planner.planToTile(name, inside, maps.names[to], landing)
            assert plan["found"], (name, line, maps.names[to])
    assert found == FLOORS


@pytest.mark.noemu
def test_giovannis_end_of_b4f_needs_the_lift_key(maps, planner):
    # B2F's stairs from B1F's lower floor land beside B2F's lift door (pokefirered RocketHideout_B2F/map.json)
    b2f, b4f, start = _named(maps, "RocketHideout_B2F"), _named(maps, "RocketHideout_B4F"), (23, 12)
    landing = next(tuple(c["toTile"]) for c in maps.lifts if c["toMap"] == b4f)
    maps.show(planner, set())
    assert not planner.planToTile(b2f, start, b4f, landing)["found"]
    maps.show(planner, {LIFT_KEY})
    plan = planner.planToTile(b2f, start, b4f, landing)
    assert plan["found"]
    assert [m for m, _, _ in plan["path"]][-2:] == [_named(maps, "RocketHideout_Elevator"), b4f]


@pytest.mark.noemu
def test_no_connection_lands_on_a_tile_the_game_walks_off(maps):
    """Aimed at such a tile, a walk stepped back through the warp and called that arrived (a lift's floor, a gate)."""
    wrong = []
    for name, conns in maps.connections.items():
        layout = {to: tiles._layout(maps.rom, *to) for to in {maps.maps[c["toMap"]] for c in conns}}
        for c in conns:
            here = layout[maps.maps[c["toMap"]]]
            x, y = c["toTile"]
            behaviour = here[x, y][1] if (x, y) in here else None
            if behaviour == rommaps.DOOR or behaviour == rommaps.CAVE_DOOR and here.get((x, y + 1), (1, 0))[0] == 0:
                wrong.append((name, c["type"], c["toMap"], (x, y)))
    assert not wrong, f"{len(wrong)} connections, first: {wrong[:4]}"


def test_a_walk_onto_a_door_is_not_an_arrival():
    ai = newPlayer()
    loadState(ai, "silph_elevator_5f_set")
    fifth = _named(rommaps.need(), "SilphCo_5F")

    result = ai.nav.goToTile(fifth, (22, 3))

    assert result["status"] != "arrived", result
    assert "Elevator" in result["reason"], result
