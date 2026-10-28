"""An uncollected item ball on the way: the planner crosses it as "pick it up, then step on", and the walk picks it
up when the step onto it is refused.

Live, on tests/states/hideout_b4f_pacing (Rocket Hideout B3F (15, 18), the lift key in the bag, B2F's moon stone not
taken): the lift's door on B2F is reached only past that ball. deploy/test-box.sh run tests/test_item_balls.py
"""

from one_turn import loadState, newPlayer

B3F, ELEVATOR, B4F = "1-44-RocketHideout_B3F", "1-46-RocketHideout_Elevator", "1-45-RocketHideout_B4F"


def _moonStones(state) -> int:
    return sum(e["quantity"] for e in state["bag"]["items"] if e["name"] == "MOON STONE")


def test_the_hideout_lift_is_reached_past_the_moon_stone():
    ai = newPlayer()
    loadState(ai, "hideout_b4f_pacing")
    obs = ai.observe()
    pf, nav = ai.nav.pf, ai.nav
    caps = nav.inferCapabilities(obs.state)
    for toMap, tile in ((ELEVATOR, (2, 5)), (B4F, (19, 5))):  # the lift, and Giovanni's end of B4F
        assert pf.planToTiles(B3F, (15, 18), toMap, [tile], capabilities=caps, warpStack=[])["found"], toMap
    stones = _moonStones(obs.state)

    result = nav.goToTile(ELEVATOR, (2, 5))

    assert result["status"] == "arrived", result
    assert (nav.locate() or {}).get("mapName") == ELEVATOR
    assert _moonStones(ai.client.game_state()) == stones + 1
