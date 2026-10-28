"""The Safari Zone: its battle menu (BALL, BAIT, ROCK, RUN), no ball at a species already caught, its steps left
on the map, and a walk out through its gate.

No state reaches the Safari Zone, so these set its flag and counts by POKE, which makes any wild battle a Safari
battle (pokefirered BattleSetup_StartWildBattle). tests/states/safari_battle_start is tests/states/moon_b2f_hm01 with
the Safari on, at a wild PARAS's first page: deploy/test-box.sh run tests/test_safari.py
"""

import struct

import player_ai
import pytest
from battle_ram import DEX_OWNED
from offmap import SAVE_BLOCK2_PTR
from one_turn import loadState, newPlayer, play
from pathfinder import Pathfinder, safariMap

SAVE_BLOCK1, FLAGS_AT, FLAG_SYS_SAFARI_MODE = 0x03005008, 0xEE0, 0x800
PARAS = 46  # its species id and national dex number


def safariOn(client, steps: int, balls: int = 30):
    at = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + FLAGS_AT + FLAG_SYS_SAFARI_MODE // 8
    client.send(f"POKE|{at:08X}|{client.peek(at, 1)[0] | 1 << FLAG_SYS_SAFARI_MODE % 8:02x}")
    client.send(f"POKE|{player_ai.SAFARI_COUNTS:08X}|{struct.pack('<BxH', balls, steps).hex()}")


@pytest.fixture(scope="module")
def planner() -> Pathfinder:
    return Pathfinder()


@pytest.mark.noemu
@pytest.mark.parametrize("start, tile", [("11-5-FuchsiaCity_PokemonCenter_1F", (7, 4)), ("1-63-SafariZone_Center", (16, 27))])
def test_train_never_walks_to_safari_grass(planner, start, tile):
    """With Cut, the Safari Zone was the nearest grass from Fuchsia's Pokemon Center, and `train` walked in (run turn 14320)."""
    plan = planner.planToTrain(start, tile, capabilities={"cut"})
    assert plan["found"] and not safariMap(plan["target"]["map"]), plan.get("target") or plan["reason"]


@pytest.fixture
def ai():
    ai = newPlayer()
    loadState(ai, "safari_battle_start")
    play(ai, ["a"])  # past "Wild PARAS appeared!" to "What will ... throw?"
    return ai


def test_the_report_offers_the_safari_menu_and_not_the_fight(ai):
    obs = ai.observe()
    report = obs.render(ai.cfg, ai.history)
    assert obs.safariBattle and "SAFARI ZONE BATTLE" in report and "CALCULATOR" not in report, report
    assert {"bag", "run"} <= obs.legalVerbs() and not {"use", "switch"} & obs.legalVerbs()
    assert "Safari Zone battle" in play(ai, ["use", "razor", "leaf"])


@pytest.mark.parametrize("words, slot, thrown", [("safari ball", 0, 1), ("bait", 1, 0), ("rock", 2, 0)])
def test_bag_picks_its_line_on_the_safari_menu(ai, words, slot, thrown):
    before = player_ai.safariCounts(ai.client)["balls"]
    result = play(ai, ["bag", *words.split()])
    assert ai.client.peek(player_ai.BATTLE_CURSORS, 1)[0] == slot, result
    assert player_ai.safariCounts(ai.client)["balls"] == before - thrown, result


def test_a_ball_at_a_species_already_caught_is_refused(ai):
    """The model threw a Safari Ball at a second NIDORINO two turns after catching one (run turn 14016)."""
    at = struct.unpack("<I", ai.client.peek(SAVE_BLOCK2_PTR, 4))[0] + DEX_OWNED + (PARAS - 1) // 8
    ai.client.send(f"POKE|{at:08X}|{ai.client.peek(at, 1)[0] | 1 << (PARAS - 1) % 8:02x}")
    assert "YOU ALREADY HAVE A PARAS" in ai.observe().render(ai.cfg, ai.history)
    before = player_ai.safariCounts(ai.client)["balls"]
    result = play(ai, ["bag", "safari", "ball"])
    assert "already have a PARAS" in result and player_ai.safariCounts(ai.client)["balls"] == before, result


def test_run_leaves_a_safari_battle(ai):
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("run", [], obs)
    assert "Got away safely!" in result, result


def test_places_beyond_the_steps_left_are_not_offered():
    """With 12 steps left on Mt Moon B2F, every place listed is farther: goto refuses each and says why."""
    ai = newPlayer()
    loadState(ai, "moon_b2f_hm01")
    safariOn(ai.client, steps=12)
    obs = ai.observe()
    report = obs.render(ai.cfg, ai.history)
    assert "Safari Zone: 12 steps and 30 Safari Balls left" in report, report
    assert not any(e["found"] for e in obs.destinations if e["steps"] and e["steps"] > 12)
    far = next(e for e in obs.destinations if e.get("beyondSafari") and e["category"] == player_ai.EXIT_CATEGORY)
    assert "the Safari Zone has 12 left" in play(ai, ["goto", far["name"]])


def test_a_walk_out_answers_yes_at_the_gate():
    """The gate asks "leave the SAFARI ZONE early?", the model answered NO to its `goto Fuchsia City`, and the game
    walked it back in, three times (run turns 14025-14033). tests/states/safari_center_koga is that turn's autosave."""
    ai = newPlayer()
    loadState(ai, "safari_center_koga")
    result = play(ai, ["goto", "fuchsia", "city"])
    assert "arrived" in result, result
    assert player_ai.safariCounts(ai.client) is None, result  # the Safari is over
