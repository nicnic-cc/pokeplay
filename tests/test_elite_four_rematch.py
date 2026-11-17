"""After a loss the game clears the Elite Four room flags but not the members' trainer flags: such a member stands
to be fought again, so they are not beaten for the labels, the places list or the intro check.

Fake client, no emulator: deploy/test-box.sh run tests/test_elite_four_rematch.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).parent.parent
for p in (ROOT / "harness", ROOT / "harness" / "locationTracking"):
    sys.path.insert(0, str(p))
from navigator import Navigator

BRUNO_TRAINER = 411
LORELEI_TRAINER, LORELEI_ROOM = 410, 0x4B8
BROCK_TRAINER = 1


def _nav(*flags: int) -> Navigator:
    def read(first, last):
        return {"set": [hex(f) for f in flags if first <= f <= last]}
    return Navigator(connect=False, client=SimpleNamespace(flags=read))


def test_a_member_whose_room_flag_is_clear_is_not_standing_beaten():
    nav = _nav(0x500 + BRUNO_TRAINER, 0x500 + LORELEI_TRAINER, LORELEI_ROOM, 0x500 + BROCK_TRAINER)
    assert nav.standingTrainers() == {LORELEI_TRAINER, BROCK_TRAINER}
    assert BRUNO_TRAINER in (nav.beatenTrainers() or ())  # the raw read still says Bruno was met
