"""The lock a warp sets for a moment is no hold: a walk that ends on a cave entrance leaves the next report with
its places and goto, not "THE GAME IS HOLDING YOU". A menu that keeps the lock still holds:
test_held_menu_talk.py. tests/states/cave_probe_auto stands in Vermilion City.
deploy/test-box.sh run tests/test_arrival_lock.py
"""

from one_turn import loadState, newPlayer, play


def test_a_cave_entrance_arrival_is_not_a_hold():
    ai = newPlayer()
    loadState(ai, "cave_probe_auto")
    play(ai, ["goto", "Route 11"])
    play(ai, ["goto", "Digletts Cave South Entrance"])
    obs = ai.observe()  # straight after the walk returns: the warp's lock is still to come
    text = obs.render(ai.cfg, ai.history)
    assert not obs.held and "THE GAME IS HOLDING YOU" not in text, text[:600]
    assert "PLACES YOU CAN WALK TO" in text and "goto <place>" in text
