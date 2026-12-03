"""bag <item> on the map: START, BAG, USE, the Pokemon (and its move), back to the map, and the result says what changed.

Live, on tests/states/route6_underground_loop (on the map, NOODLE the Venusaur at 107/116 HP, RAZOR LEAF at 7/25 PP)
and pewter (on the map, nobody hurt), with the item poked into the first ITEMS slot, as no saved map state holds a
POTION or an ETHER. A stone, live on tests/states/route13_moon_stones (the run's autosave of 2026-10-31: two MOON
STONEs, NIBBLE the Nidorino in slot 4, NIDORINA in slot 5): deploy/test-box.sh run tests/test_bag_map.py
"""

import game
import menus
import pytest
from battle_ram import FIELD_SCREENS
from one_turn import loadState, newPlayer, report

POTION, MAX_ETHER = 13, 35
SB1_ITEMS = 0x310  # first ITEMS slot: u16 id, u16 quantity xor the security key's low half
SB2_SECURITY_KEY = 0xF20


def _give(ai, item: int, count: int = 1):
    c = ai.client
    sb1 = int.from_bytes(c.peek(0x03005008, 4), "little")
    sb2 = int.from_bytes(c.peek(0x0300500C, 4), "little")
    key = int.from_bytes(c.peek(sb2 + SB2_SECURITY_KEY, 4), "little") & 0xFFFF
    c.send(f"POKE|{sb1 + SB1_ITEMS:08X}|{(item.to_bytes(2, 'little') + (count ^ key).to_bytes(2, 'little')).hex()}")


def _bag(ai, *words: str) -> str:
    obs = ai.observe()
    ai.actions.observation = obs
    return ai._perform("bag", list(words), obs)


def _count(ai, name: str) -> int:
    return sum(int(e["quantity"]) for e in game.state(ai.client, rom=ai.maps.rom)["bag"]["items"] if e["name"] == name)


def _onMap(ai) -> bool:
    return game.screen(ai.client).get("callback2") in FIELD_SCREENS and menus.read(ai.client) is None


def test_a_potion_on_the_map_heals_and_leaves_the_player_on_the_map():
    ai = newPlayer()
    loadState(ai, "route6_underground_loop")
    _give(ai, POTION)
    assert "BAG: POTION x1" in report(ai)
    result = _bag(ai, "potion")
    assert game.state(ai.client, rom=ai.maps.rom)["party"][0]["hp"] == 116 and "HP 107/116 -> 116/116" in result, result
    assert _count(ai, "POTION") == 0 and _onMap(ai), result


def test_a_max_ether_on_the_map_fills_the_move_named_and_is_spent_once():
    ai = newPlayer()
    loadState(ai, "route6_underground_loop")
    _give(ai, MAX_ETHER, 2)
    result = _bag(ai, "max", "ether", "razor", "leaf")
    moves = {m["name"]: m["pp"] for m in game.state(ai.client, rom=ai.maps.rom)["party"][0]["moves"]}
    assert moves == {"RAZOR LEAF": 25, "SLEEP POWDER": 15, "LEECH SEED": 10, "VINE WHIP": 10}, (result, moves)
    assert "RAZOR LEAF PP 7 -> 25" in result and _count(ai, "MAX ETHER") == 1 and _onMap(ai), result


@pytest.mark.parametrize("state, words, says", [
    ("pewter", ["potion"], "nobody in your party has lost HP"),
    # the Zubat is at full HP: the words after the item name the Pokemon, not a longer item name
    ("route6_underground_loop", ["potion", "zubat"], "would do nothing for NOODLE (ZUBAT)"),
])
def test_a_potion_nobody_named_needs_is_refused_before_any_press(state, words, says):
    ai = newPlayer()
    loadState(ai, state)
    _give(ai, POTION)
    taps = []
    tap = ai.client.tap
    ai.client.tap = lambda *a, **k: taps.append(a) or tap(*a, **k)
    result = _bag(ai, *words)
    assert says in result and taps == [] and _count(ai, "POTION") == 1, (result, taps)


def test_a_moon_stone_names_whom_it_evolves_waits_for_a_name_and_evolves_the_one_named():
    ai = newPlayer()
    loadState(ai, "route13_moon_stones")
    assert "MOON STONE x2 (evolves 4. NIBBLE (NIDORINO), 5. NIDORINA (NIDORINA))" in report(ai)
    taps = []
    tap = ai.client.tap
    ai.client.tap = lambda *a, **k: taps.append(a) or tap(*a, **k)
    result = _bag(ai, "moon", "stone")
    assert "say who gets MOON STONE" in result and taps == [], (result, taps)
    result = _bag(ai, "moon", "stone", "4")
    assert game.state(ai.client, rom=ai.maps.rom)["party"][3]["species"] == "NIDOKING" and "evolved into NIDOKING" in result, result
    assert _count(ai, "MOON STONE") == 1 and _onMap(ai), result
