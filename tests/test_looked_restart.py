"""A runner restart keeps the (looked at) marks of the visit in progress, and a Load still drops them (npcs.Looked).

Live, on tests/states/vermilion_gym_open (Vermilion Gym, a "Nope!" box up, trash cans around):
deploy/test-box.sh run tests/test_looked_restart.py
"""

import tempfile
from pathlib import Path

import player_ai
from one_turn import loadState, play


def _player(folder: Path) -> player_ai.PlayerAI:
    """A PlayerAI on folder's data files, as the runner builds one after a restart."""
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = folder / "m.json", folder / "run.jsonl", folder / "shot.png"
    return player_ai.PlayerAI(cfg)


def _looked(ai) -> set:
    ai.observe()
    return set(ai.actions.looked.ids(ai.nav._ramPos()))


def test_a_restart_keeps_the_marks_and_a_load_drops_them():
    folder = Path(tempfile.mkdtemp())
    ai = _player(folder)
    loadState(ai, "vermilion_gym_open")
    for _ in range(5):  # the "Nope!" box the state was saved under
        if not ai.nav.controlsLocked():
            break
        play(ai, ["b"])
    assert not ai.nav.controlsLocked()
    assert not _looked(ai)
    play(ai, ["examine", "trash can"])
    marks = _looked(ai)
    assert marks

    restarted = _player(folder)
    assert _looked(restarted) == marks
    assert restarted.observe().people.count("(looked at)") == len(marks)

    loadState(restarted, "vermilion_gym_open")
    assert not _looked(_player(folder))
