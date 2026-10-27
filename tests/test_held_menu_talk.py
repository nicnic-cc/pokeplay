"""A field menu with no text box (START) or the stuck check's guess at a hidden box is not a talk or a look: facing someone or a sign then marks nobody as talked to and nothing as looked at.

Live, on tests/states/lab_starters (Oak one up, the rival one left, nobody talked to by this run's memory) and
pallet_out (a sign one up, two left):
deploy/test-box.sh run tests/test_held_menu_talk.py
"""

from one_turn import loadState, newPlayer, play


def _met(ai) -> set:
    return set(ai.actions.met.ids(ai.memory, ai.nav._ramPos()))


def _facingTheRival():
    ai = newPlayer()
    loadState(ai, "lab_starters")
    ai.observe()
    play(ai, ["left"])  # turns toward the rival, whose tile blocks the step
    return ai, _met(ai)


def test_start_menu_facing_someone_marks_nobody():
    ai, before = _facingTheRival()
    play(ai, ["start"])
    assert ai.observe().held
    assert _met(ai) == before


def test_control_a_text_box_facing_someone_marks_them():
    ai, before = _facingTheRival()
    play(ai, ["a"])
    assert not ai.observe().held
    assert _met(ai) > before


def _looked(ai) -> set:
    return set(ai.actions.looked.ids(ai.nav._ramPos()))


def _facingTheSign():
    ai = newPlayer()
    loadState(ai, "pallet_out")  # the sign is one up, two left
    ai.observe()
    for button in ("left", "left", "left", "up"):  # the first turns the player, the last bumps the sign open
        play(ai, [button])
    for _ in range(5):  # read it to the end, then forget that it was looked at
        if not ai.nav.controlsLocked():
            break
        play(ai, ["b"])
    assert not ai.nav.controlsLocked()
    ai.actions.looked.reset()
    return ai


def test_start_menu_facing_a_sign_marks_nothing_looked_at():
    ai = _facingTheSign()
    play(ai, ["start"])
    assert ai.observe().held
    assert _looked(ai) == set()


def test_control_a_sign_box_marks_it_looked_at():
    ai = _facingTheSign()
    play(ai, ["a"])
    assert not ai.observe().held
    assert _looked(ai)


def test_the_stuck_checks_guessed_box_marks_nobody_talked_to():
    """Bumping Oak (up) and the rival (left) freezes two ways: observe guesses a hidden box, which is no talk."""
    ai = newPlayer()
    loadState(ai, "lab_starters")
    ai.observe()
    before = _met(ai)
    play(ai, ["move", "left"])
    play(ai, ["move", "up"])
    obs = ai.observe()
    assert obs.dialogOpen and "Several turns" in obs.note
    assert _met(ai) == before
