"""After a loss the game clears the Elite Four room flags but not the members' trainer flags: such a member stands
to be fought again, so they are not beaten for the labels, the places list or the intro check, and the objective
goes back to Lorelei.

Fake client, no emulator: deploy/test-box.sh run tests/test_elite_four_rematch.py
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness" / "locationTracking"):
    sys.path.insert(0, str(p))
from navigator import Navigator
from objectives import Memory, ObjectiveBook, flagIds, renderObjective

BRUNO_TRAINER = 411
LORELEI_TRAINER, LORELEI_ROOM = 410, 0x4B8
BROCK_TRAINER = 1


def _nav(*flags: int) -> Navigator:
    blob = bytearray(0x120)  # the flags range, in bit order
    for flag in flags:
        blob[flag // 8] |= 1 << flag % 8

    class _Client:
        def read(self, specs):
            return bytes(blob)

    return Navigator(connect=False, client=_Client())


def test_a_member_whose_room_flag_is_clear_is_not_standing_beaten():
    nav = _nav(0x500 + BRUNO_TRAINER, 0x500 + LORELEI_TRAINER, LORELEI_ROOM, 0x500 + BROCK_TRAINER)
    assert nav.standingTrainers() == {LORELEI_TRAINER, BROCK_TRAINER}
    assert BRUNO_TRAINER in (nav.beatenTrainers() or ())  # the raw read still says Bruno was met


def _flag(name: str) -> int:
    return (flagIds(name) or [])[0]


@pytest.mark.noemu
@pytest.mark.parametrize("setFlags, current", [
    ([], "beat-lorelei"),  # the loss cleared every room flag
    ([_flag("FLAG_DEFEATED_LORELEI")], "beat-bruno"),  # Lorelei beaten again since
    ([_flag("FLAG_SYS_GAME_CLEAR")], "sail-to-one-island"),  # past the game, the League is behind you even with its flags cleared
    (None, "beat-agatha"),  # flags unreadable: no undo can be told from that
])
def test_a_loss_puts_the_objective_back_on_the_first_member_not_beaten_again(tmp_path, setFlags, current):
    book = ObjectiveBook.load()
    memory = Memory(path=tmp_path / "memories.json", data=Memory.load(tmp_path / "none.json").data)
    memory.data.pop("fresh")
    agatha = book.indexOf("beat-agatha") or 0
    for objective in book.objectives[:agatha]:
        memory.complete(objective, turn=1)
    memory.index, memory.data["objective_id"] = agatha, "beat-agatha"
    state = {"player": {"badges": 8}} if setFlags is None else {"player": {"badges": 8}, "set_flags": setFlags}
    book.sync(state, memory, turn=2, announce=False)
    assert getattr(book.current(memory), "id", None) == current
    if current == "beat-lorelei":
        assert "Beat Lorelei" not in renderObjective(book, memory, turn=2).split("Already finished:")[1]
