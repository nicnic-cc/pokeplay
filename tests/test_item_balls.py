"""An uncollected item ball on the way: the planner crosses it as "pick it up, then step on", and the walk picks it
up when the step onto it is refused.

Live, on tests/states/hideout_b4f_pacing (Rocket Hideout B3F (15, 18), the lift key in the bag, B2F's moon stone not
taken, B4F's door grunts set beaten): the lift's door on B2F is reached only past that ball.
deploy/test-box.sh run tests/test_item_balls.py
"""

import struct

import game
from one_turn import loadState, newPlayer

B3F, ELEVATOR, B4F = "1-44-RocketHideout_B3F", "1-46-RocketHideout_Elevator", "1-45-RocketHideout_B4F"
SAVE_BLOCK1, FLAGS_AT = 0x03005008, 0xEE0  # gSaveBlock1Ptr, SaveBlock1.flags
# TRAINER_TEAM_ROCKET_GRUNT_16 and _17 beaten: the state has them unbeaten, so B4F's load script shuts Giovanni's end
DOOR_GRUNTS = (0x500 + 366, 0x500 + 367)


def _beatDoorGrunts(client):
    """Set by POKE, as tests/test_screens.py's setFlag."""
    for flag in DOOR_GRUNTS:
        at = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + FLAGS_AT + flag // 8
        client.send(f"POKE|{at:08X}|{client.peek(at, 1)[0] | 1 << flag % 8:02x}")


def _moonStones(state) -> int:
    return sum(e["quantity"] for e in state["bag"]["items"] if e["name"] == "MOON STONE")


def test_the_hideout_lift_is_reached_past_the_moon_stone():
    ai = newPlayer()
    loadState(ai, "hideout_b4f_pacing")
    _beatDoorGrunts(ai.client)
    obs = ai.observe()
    pf, nav = ai.nav.pf, ai.nav
    caps = nav.inferCapabilities(obs.state)
    for toMap, tile in ((ELEVATOR, (2, 5)), (B4F, (19, 5))):  # the lift, and Giovanni's end of B4F
        assert pf.planToTiles(B3F, (15, 18), toMap, [tile], capabilities=caps, warpStack=[])["found"], toMap
    stones = _moonStones(obs.state)

    result = nav.goToTile(ELEVATOR, (2, 5))

    assert result["status"] == "arrived", result
    assert (nav.locate() or {}).get("mapName") == ELEVATOR
    assert _moonStones(game.state(ai.client, rom=ai.maps.rom)) == stones + 1
