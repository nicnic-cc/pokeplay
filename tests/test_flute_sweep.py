"""C-1: `bag yellow flute` on a confused Pokemon works (the game never removes a flute from the bag), so the result
must not say "none was used" just because the count did not drop."""

import game
import rommaps
from one_turn import gametime, loadState, newPlayer
from player_ai import BATTLER_STATUS2, STATUS2_CONFUSION

YELLOW_FLUTE = 40  # ITEMS pocket, cures confusion (battle_usage 1: opens the party menu)
SB1_ITEMS = 0x310  # first ITEMS slot: u16 id, u16 quantity xor the security key's low half
SB2_SECURITY_KEY = 0xF20


def _giveFlute(ai):
    c = ai.client
    sb1 = int.from_bytes(c.peek(0x03005008, 4), "little")
    sb2 = int.from_bytes(c.peek(0x0300500C, 4), "little")
    key = int.from_bytes(c.peek(sb2 + SB2_SECURITY_KEY, 4), "little") & 0xFFFF
    slot = YELLOW_FLUTE.to_bytes(2, "little") + (1 ^ key).to_bytes(2, "little")
    c.send(f"POKE|{sb1 + SB1_ITEMS:08X}|{slot.hex()}")
    c.send(f"POKE|{BATTLER_STATUS2:08X}|{STATUS2_CONFUSION.to_bytes(4, 'little').hex()}")
    assert [e["name"] for e in game.state(c, rom=rommaps.rom())["bag"]["items"]] == ["YELLOW FLUTE"]


def _confused(ai) -> bool:
    return bool(int.from_bytes(ai.client.peek(BATTLER_STATUS2, 4), "little") & STATUS2_CONFUSION)


def test_a_yellow_flute_on_a_confused_pokemon_is_not_reported_unused():
    ai = newPlayer()
    loadState(ai, "battle_action_menu")
    _giveFlute(ai)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["yellow", "flute"], obs)
    expired = gametime.deadline(ai.client, 20)  # the item text plays out and the confusion goes
    while not expired() and _confused(ai):
        gametime.sleep(ai.client, 0.5)
    assert not _confused(ai), f"the flute never worked, so the test checks nothing: {result}"
    assert "none was used" not in result, result
