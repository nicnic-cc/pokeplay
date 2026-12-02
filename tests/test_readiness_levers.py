"""Readiness counts what the party carries: healing items, sleep and Leech Seed, and lists the ways to READY.

Live, on tests/states/safari_center_koga (a Lv56 Venusaur with SLEEP POWDER and LEECH SEED, no healing items in the
bag): deploy/test-box.sh run tests/test_readiness_levers.py
"""

import sys
from pathlib import Path

from one_turn import loadState, newPlayer

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "harness/battle"))
import game
from damage_calc import GameData
from matchup import Roster, assess, projectToLevel, waysToReady
from rommaps import Mart

SUPER_POTION = 22


def _koga():
    ai = newPlayer()
    loadState(ai, "safari_center_koga")
    party = game.state(ai.client, rom=ai.maps.rom)["party"]
    return ai, party, Roster.load().team("koga"), GameData.load()


def test_super_potions_raise_the_hp_the_sweep_ends_on_and_the_log_names_each_use():
    ai, party, team, data = _koga()
    ware = ai.maps.ware(SUPER_POTION)
    bag = [(ware.name, ai.actions.healAmounts()[SUPER_POTION], 5)]
    # At Lv56 the lead never gets to where a hit would end it, so no item is used: step down to where it does.
    for level in range(party[0]["level"], 40, -1):
        lead = [projectToLevel(party[0], level)]
        without = assess(data, lead, team, healed=False)["sweepers"][0]
        if not without["survives"]:
            break
    with_items = assess(data, lead, team, healed=False, heals=bag)["sweepers"][0]
    assert with_items["hpLeft"] > without["hpLeft"], (level, with_items["log"])
    assert any(f"you use {ware.name}" in line for line in with_items["log"]), with_items["log"]


def test_sleep_powder_and_leech_seed_raise_the_hp_the_sweep_ends_on():
    ai, party, team, data = _koga()
    names = {m["name"] for m in party[0]["moves"]}
    assert {"SLEEP POWDER", "LEECH SEED"} <= names, names
    bare = [{**party[0], "moves": [m for m in party[0]["moves"] if m["name"] not in ("SLEEP POWDER", "LEECH SEED")]}]
    with_moves = assess(data, party[:1], team, book=ai.moveBook)["sweepers"][0]
    without = assess(data, bare, team, book=ai.moveBook)["sweepers"][0]
    assert with_moves["hpLeft"] > without["hpLeft"], (with_moves["log"], without["log"])


def test_the_ways_to_ready_name_a_visited_mart_and_none_without_one():
    ai, party, team, data = _koga()
    wares = [ai.maps.ware(item) for item in (13, 22, 21, 20, 19)]
    marts = [("LavenderTown_Mart", Mart(1, (0, 0), wares))]
    heal = ai.actions.healAmounts()
    # alone: under the team rule a party of one is never READY.
    # Without the move book the Lv56 lead is not READY, and a big heal in the bag is what turns a fainting sweep around.
    for level in range(party[0]["level"], 45, -1):
        lead = [projectToLevel(party[0], level)]
        ways = waysToReady(data, lead, team, (), None, marts, 9100, heal, lambda name: "Lavender", alone=True)
        if any(w["kind"] == "item" for w in ways):
            break
    item = next(w for w in ways if w["kind"] == "item")
    price = {w.name: w.price for w in wares}
    assert item["item"] in price and 1 <= item["count"] <= 10 and item["map"] == "Lavender", ways
    assert item["price"] == item["count"] * price[item["item"]] and item["money"] == 9100, ways
    assert not [w for w in waysToReady(data, lead, team, (), None, [], 9100, heal, alone=True) if w["kind"] == "item"]
