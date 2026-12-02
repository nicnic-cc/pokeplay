"""bag in battle with a medicine: refused when nobody in the party would take it, used on one who would when someone does.

Live, on tests/states/battle_two_noodles (nobody fainted, a REVIVE in the bag), tests/states/battle_zubat_fainted
(the same battle later: NOODLE the Ivysaur out against a Paras, NOODLE the Zubat in slot 2 fainted, a REVIVE in the bag),
tests/states/battle_action_menu (an empty bag, the one Ivysaur at full HP and OK) and tests/states/battle_bag_on_key_items
(a POTION in the bag, the Ivysaur at 24/71). tests/states/miguel_last_foe holds the last battle's
battle order (slot 2 first, slot 1 out) until the party menu opens: a confusion cure still goes to the one out. The ROM's item effect table is checked for every medicine against
pokefirered src/data/pokemon/item_effects.h: deploy/test-box.sh run tests/test_bag_items.py
"""

import game
from one_turn import gametime, loadState, newPlayer
from player_ai import BATTLER_STATUS2, STATUS2_CONFUSION, battleMenu, battleOrder, medicineTargets, readItemEffects


def _party(ai) -> list:
    return ai.observe().state.get("party") or []


def test_revive_is_refused_when_nobody_has_fainted():
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["revive"], obs)
    assert "nobody in your party has fainted" in result, result
    assert all(int(e.get("quantity") or 0) == 1 for e in ai.observe().state["bag"]["items"]
               if e.get("name") == "REVIVE")


def test_revive_goes_to_the_fainted_party_member():
    ai = newPlayer()
    loadState(ai, "battle_zubat_fainted")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["revive"], obs)
    assert "party slot 2" in result, result
    expired = gametime.deadline(ai.client, 20)  # the item text and the foe's turn play out
    while not expired():
        if _party(ai)[1].get("hp", 0) > 0:
            break
        gametime.sleep(ai.client, 0.5)
    assert _party(ai)[1].get("hp", 0) > 0, result


# The first 6 bytes of each item's entry in pokefirered's gItemEffectTable, by item id.
POKEFIRERED_EFFECTS = {
    13: "000000000400", 14: "000000100000", 15: "000000080000", 16: "000000040000", 17: "000000200000",
    18: "000000020000", 19: "0000003f0400", 20: "000000000400", 21: "000000000400", 22: "000000000400",
    23: "0000003f0000", 24: "000000004400", 25: "000000004400", 26: "000000000400", 27: "000000000400",
    28: "000000000400", 29: "000000000400", 30: "0000000004e0", 31: "0000000004e0", 32: "0000003f00e0",
    33: "0000000044e0", 34: "000000001800", 35: "000000001800", 36: "000000000800", 37: "000000000800",
    38: "0000003f0000", 39: "000000200000", 40: "000000010000", 41: "800000000000", 44: "000000000400",
    45: "400000004400", 63: "0000000001e0", 64: "0000000002e0", 65: "0000000000e1", 66: "0000000000e2",
    67: "0000000000e8", 68: "0000004044e0", 69: "0000000020e0", 70: "0000000000e4", 71: "0000000000f0",
    73: "000000800060", 74: "200000000060", 75: "010000000060", 76: "001000000060", 77: "000100000060",
    78: "000010000060", 79: "000001000060", 93: "000000008000", 94: "000000008000", 95: "000000008000",
    96: "000000008000", 97: "000000008000", 98: "000000008000", 133: "000000020000", 134: "000000200000",
    135: "000000100000", 136: "000000080000", 137: "000000040000", 138: "000000001800", 139: "000000000400",
    140: "000000010000", 141: "0000003f0000", 142: "000000000400",
}

# One invented Pokemon per condition; slot 0 is the one in battle, and it is confused.
PARTY = [{"hp": 30, "max_hp": 30, "status": "OK"}, {"hp": 10, "max_hp": 30, "status": "OK"},
         {"hp": 0, "max_hp": 30, "status": "OK"}] + [
         {"hp": 30, "max_hp": 30, "status": s} for s in ("SLP", "PSN", "TOX", "BRN", "FRZ", "PAR")]
STATUSED = (3, 4, 5, 6, 7, 8)
# Who each medicine reaches in PARTY, by its kind in item_effects.h; None: bag cannot judge it, so lets it through.
REACHES = {
    **dict.fromkeys([13, 20, 21, 22, 26, 27, 28, 29, 30, 31, 44, 139, 142], (1,)),  # HP
    **dict.fromkeys([24, 25, 33], (2,)),                                             # revives
    **dict.fromkeys([14, 135], (4, 5)), **dict.fromkeys([15, 136], (6,)), **dict.fromkeys([16, 137], (7,)),
    **dict.fromkeys([17, 39, 134], (3,)), **dict.fromkeys([18, 133], (8,)),
    **dict.fromkeys([23, 32, 38, 141], (0, *STATUSED)), 19: (0, 1, *STATUSED),      # every status, FULL RESTORE
    **dict.fromkeys([40, 140], (0,)), 41: (),                                        # confusion, love
    **dict.fromkeys([34, 35, 36, 37, 138, 45, 63, 64, 65, 66, 67, 68, 69, 70, 71,  # PP, SACRED ASH, vitamins,
                     73, 74, 75, 76, 77, 78, 79, 93, 94, 95, 96, 97, 98], None),    # X items, stones
}


def test_the_rom_effect_table_matches_pokefirered_for_every_item():
    ai = newPlayer()
    loadState(ai, "battle_action_menu")
    assert {k: v.hex() for k, v in readItemEffects(ai.client).items()} == POKEFIRERED_EFFECTS


def test_every_medicine_reaches_whom_the_game_lets_it():
    assert set(REACHES) == set(POKEFIRERED_EFFECTS)
    for item, effect in POKEFIRERED_EFFECTS.items():
        reached = medicineTargets(bytes.fromhex(effect), PARTY, 0, STATUS2_CONFUSION)
        assert (reached if reached is None else tuple(reached)) == REACHES[item], item


def _refusal(item: str, itemId: int) -> str:
    """bag `item` on battle_action_menu's lone Ivysaur at full HP and OK, the item put in the observed bag only."""
    ai = newPlayer()
    loadState(ai, "battle_action_menu")
    obs = ai.observe()
    obs.state["bag"]["items"] = [{"name": item, "id": itemId, "quantity": 1, "battle_usage": 1}]
    ai.actions.observation = obs
    result = ai._perform("bag", [item.lower()], obs)
    assert battleMenu(game.screen(ai.client).get("callback2")) == "", "the bag opened"
    return result


def test_a_potion_is_refused_with_the_party_at_full_hp():
    assert "nobody in your party has lost HP" in _refusal("POTION", 13)


def test_a_status_heal_is_refused_with_nobody_statused():
    assert "nobody in your party is poisoned" in _refusal("ANTIDOTE", 14)


def test_a_potion_heals_the_hurt_party_member():
    ai = newPlayer()
    loadState(ai, "battle_bag_on_key_items")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("bag", ["potion"], obs)
    assert "party slot 1" in result, result
    expired = gametime.deadline(ai.client, 20)  # the item text and the foe's turn play out
    while not expired():
        if _party(ai)[0].get("hp", 0) > 24:
            break
        gametime.sleep(ai.client, 0.5)
    assert _party(ai)[0].get("hp", 0) > 24, result


def test_a_confusion_cure_goes_to_the_one_out_while_the_battle_order_is_stale():
    ai = newPlayer()
    loadState(ai, "miguel_last_foe")
    assert battleOrder(ai.client)[0] != 0, "the order is no longer stale: this test checks nothing"
    peek = ai.client.peek
    ai.client.peek = lambda addr, n=16: (STATUS2_CONFUSION.to_bytes(4, "little") if addr == BATTLER_STATUS2
                                         else peek(addr, n))  # the one out is confused
    obs = ai.observe()
    obs.state["bag"]["items"] = [{"name": "PERSIM BERRY", "id": 140, "quantity": 1, "battle_usage": 1}]
    ai.actions.observation = obs
    result = ai._perform("bag", ["persim", "berry"], obs)
    assert "party slot 1" in result, result
