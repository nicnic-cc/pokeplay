"""A map objective ticks for a map one command walked through and left, not only for the map the turn ends on.

Live, on tests/states/route6_underground_loop (Route 6, on the way to Vermilion City): one goto walks through
Vermilion City into its Pokemon Center. deploy/test-box.sh run tests/test_passed_map.py
"""

import game
import player_ai
from one_turn import loadState, play


def test_a_goto_through_the_objectives_town_ticks_it(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp_path / "m.json", tmp_path / "run.jsonl", tmp_path / "s.png"
    ai = player_ai.PlayerAI(cfg)
    loadState(ai, "route6_underground_loop")
    at = ai.book.indexOf("reach-vermilion")
    ai.memory.data.update(trainer_id=game.state(ai.client, rom=ai.maps.rom)["player"]["trainer_id"], objective_index=at,
                          objective_id="reach-vermilion", fresh=False,
                          completed=[{"id": o.id, "title": o.title} for o in ai.book.objectives[:at]])
    ai.observe()
    assert ai.memory.data["objective_id"] == "reach-vermilion"

    result = play(ai, ["goto", "Vermilion", "City", "Pokemon", "Center", "1F"])
    obs = ai.observe()

    assert "arrived" in result and obs.fix["mapName"] == "9-1-VermilionCity_PokemonCenter_1F"
    assert ai.memory.data["objective_id"] != "reach-vermilion"
