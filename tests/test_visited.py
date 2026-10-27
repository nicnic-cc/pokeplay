"""Places visited: every map stood on is kept in Memory, walk-through maps too, and PLACES marks the exits to the rest.

Live, on tests/states (intro_oak, route6_underground_loop). deploy/test-box.sh run tests/test_visited.py
"""

import player_ai
from objectives import mapKey
from one_turn import loadState, play


def _ai(tmp_path) -> player_ai.PlayerAI:
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp_path / "m.json", tmp_path / "run.jsonl", tmp_path / "s.png"
    return player_ai.PlayerAI(cfg)


def test_the_intro_is_not_a_visit(tmp_path):
    ai = _ai(tmp_path)
    loadState(ai, "intro_oak")
    ai.observe()
    assert ai.nav._lastMap.startswith("0-0-")  # the intro reads as a real map
    assert "0-0" not in ai.memory.visited()


def test_a_goto_records_the_maps_it_walks_through_and_marks_the_exits_not_been_to(tmp_path):
    ai = _ai(tmp_path)
    loadState(ai, "route6_underground_loop")
    result = play(ai, ["goto", "Vermilion", "City", "Pokemon", "Center", "1F"])
    obs = ai.observe()

    assert "arrived" in result and obs.fix["mapName"] == "9-1-VermilionCity_PokemonCenter_1F"
    assert {"3-24", "3-5", "9-1"} <= ai.memory.visited()  # Route 6, Vermilion City walked through, the center
    places = obs._places(ai.cfg.destinationLimit)
    exits = [x for x in places.splitlines() if f"[{player_ai.EXIT_CATEGORY}" in x]
    for line in exits:
        mapName = line.split("] on ")[1].removesuffix(player_ai.NOT_BEEN)
        assert line.endswith(player_ai.NOT_BEEN) == (mapKey(mapName) not in ai.memory.visited()), line
    assert any(x.endswith(player_ai.NOT_BEEN) for x in exits) and not all(x.endswith(player_ai.NOT_BEEN) for x in exits)
