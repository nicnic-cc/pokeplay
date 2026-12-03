"""buy <item> [count] in a mart: the clerk, BUY, the row, the count, YES and back to the map; and what it refuses.

Live, on tests/states/pewter_mart (inside Pewter City Mart at its door, $5,624): deploy/test-box.sh run tests/test_buy.py
"""

import game
import menus
import pytest
from battle_ram import BAG_POCKETS, FIELD_SCREENS
from one_turn import loadState, newPlayer


def _buy(ai, *words: str) -> str:
    obs = ai.observe()
    ai.actions.observation = obs
    return ai._perform("buy", list(words), obs)


def _have(ai, item: int) -> int:
    bag = game.state(ai.client, rom=ai.maps.rom)["bag"]
    return sum(int(e["quantity"]) for key, _ in BAG_POCKETS for e in bag.get(key) or [] if e["id"] == item)


def _onMap(ai) -> bool:
    return game.screen(ai.client).get("callback2") in FIELD_SCREENS and menus.read(ai.client) is None


def _money(ai) -> int:
    return int(game.state(ai.client, rom=ai.maps.rom)["player"]["money"])


@pytest.mark.parametrize("words, name, count", [
    (["potion", "2"], "POTION", 2),
    (["poke", "ball", "12"], "POKE BALL", 12),  # past 10: RIGHT adds ten, then UP
])
def test_buy_adds_the_count_and_takes_the_rom_price(words, name, count):
    ai = newPlayer()
    loadState(ai, "pewter_mart")
    ware = next(w for w in ai.maps.marts("6-3-PewterCity_Mart", *ai._save)[0].stock if w.name == name)
    had, money = _have(ai, ware.item), _money(ai)
    result = _buy(ai, *words)
    assert _have(ai, ware.item) == had + count and _money(ai) == money - count * ware.price, result
    assert _onMap(ai) and not ai.client.peek(0x03000EB1, 1)[0], result  # no box, no menu


@pytest.mark.parametrize("words, says", [
    (["moon", "stone"], "this mart does not sell 'moon stone'"),
    (["escape", "rope", "20"], "you can pay for 10"),  # $11,000 of $5,624
])
def test_buy_refuses_before_any_press(words, says):
    ai = newPlayer()
    loadState(ai, "pewter_mart")
    taps = []
    tap = ai.client.tap
    ai.client.tap = lambda *a, **k: taps.append(a) or tap(*a, **k)
    result = _buy(ai, *words)
    assert says in result and taps == [], (result, taps)
