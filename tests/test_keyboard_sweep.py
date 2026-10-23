"""Naming keyboard: a key tapped twice in a row types twice (sweep S2-6).

Runs in the box against the live emulator: docker exec -w /repo pp pytest tests/test_keyboard_sweep.py
"""

import test_screens  # puts /app on the path

harness = test_screens.ai  # the module-scoped PlayerAI fixture, under its own name here


def test_same_key_tapped_three_times_types_three_letters(harness):
    test_screens.load("intro_naming")
    kb = test_screens.naming_screen.Keyboard(harness.client)
    before = kb._name() or ""
    for _ in range(3):
        kb._tap("A")  # the cursor opens on the letter A
    assert (kb._name() or "")[len(before):] == "AAA"
