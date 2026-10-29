"""C-2: `switch` on a party menu left open with the cursor on Cancel (gPartyMenu.slotId 7) must still send out the
named Pokemon: UP from Cancel lands on the last party row, not on row 7 - 1."""

import pytest
from actions import _partyCursorTaps
from one_turn import gametime, loadState, newPlayer
from player_ai import slotOut
from teach import PARTY_SLOT

CANCEL = 7  # SLOT_CANCEL = PARTY_SIZE + 1


def _press(slot, key, count):
    """UpdatePartySelectionSingleLayout (pokefirered party_menu.c) for a menu that picks one."""
    if key == "UP":
        return count - 1 if slot == CANCEL else CANCEL if slot == 0 else slot - 1
    return 0 if slot == CANCEL else CANCEL if slot == count - 1 else slot + 1


@pytest.mark.noemu
@pytest.mark.parametrize("count", range(1, 7))
def test_party_cursor_taps_land_on_every_row_from_every_cursor_value(count):
    for here in [*range(count), CANCEL]:
        for row in range(count):
            key, taps = _partyCursorTaps(here, row, count)
            slot = here
            for _ in range(taps):
                slot = _press(slot, key, count)
            assert slot == row, (count, here, row, key, taps)


def test_switch_from_the_party_menu_lands_with_the_cursor_untouched():
    ai = newPlayer()
    loadState(ai, "battle_send_out")  # NOODLE the Zubat fainted, IVYSAUR (slot 1) alive and not out
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "party slot 1) is out now" in result, result
    assert slotOut(ai.client) == 0


def test_switch_from_the_party_menu_with_the_cursor_on_cancel_still_sends_the_named_one_out():
    ai = newPlayer()
    loadState(ai, "battle_send_out")
    ai.client.tap("UP")  # the cursor starts on slot 1, so UP wraps to Cancel
    gametime.sleep(ai.client, 0.5)
    assert ai.client.peek(PARTY_SLOT, 1)[0] == CANCEL, "cursor did not reach Cancel: the test checks nothing"
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "party slot 1) is out now" in result, result
    assert slotOut(ai.client) == 0, result
