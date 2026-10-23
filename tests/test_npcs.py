"""harness/npcs.py, Navigator.occupied and hooks.install: people on screen are walked round, waited for, not taken for walls.

Real Pallet Town grid, fake world and client, no emulator: docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_npcs.py
"""

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
VENDOR = ROOT / "vendor" / "aiPlaysPokemon"
for p in (ROOT / "harness", VENDOR, VENDOR / "locationTracking"):
    sys.path.insert(0, str(p))
import hooks
import navigator as navmod
import npcs
import player_ai
from navigator import BLOCKED_LIMIT, Navigator
from pathfinder import BLOCKED, Pathfinder

hooks.install(player_ai)  # sets Navigator.occupied, as harness/run.py does
PF = Pathfinder()
TOWN = "3-0-PalletTown"
BANK, NUMBER = 3, 0
DELTA = (3, 2)  # planner tile minus RAM tile; nonzero so a missed offset shows
STEP = {"Up": (0, -1), "Down": (0, 1), "Left": (-1, 0), "Right": (1, 0)}
ADDR, SLOT = 0x02036E38, 0x24

# All 16 slots read live on Route 1 (3.19), player at RAM (13, 32): the player (map bytes stale, 3.0),
# one walking person, and inactive slots holding leftovers.
ROUTE1 = bytes.fromhex(
    "c180010000000b00ff0003330d00360014002700140027002200003d0100000002000100"
    "0300000001440300011303330d0023000d0022000d002300221100001100000002000000"
    "00400000031b02000200033314001800150018001500180022260000ff00000002000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
    "0000000000000000ffffff0000000000000000000000000000000000ff00000000000000"
)


def slot(x, y, local, prev=None, flags=0x1, facing=1, group=BANK, number=NUMBER) -> bytes:
    """One gObjectEvents slot at RAM tile (x, y); the game stores coords +7."""
    px, py = prev or (x, y)
    s = bytearray(SLOT)
    struct.pack_into("<I", s, 0, flags)
    s[5], s[8], s[9], s[0xA] = 7, local, number, group
    struct.pack_into("<6h", s, 0xC, x + 7, y + 7, x + 7, y + 7, px + 7, py + 7)
    s[0x18] = facing
    return bytes(s)


class World:
    """Player and people on the real Pallet Town grid, in planner tiles."""

    def __init__(self, player, people=(), leaveAt=None, eventAt=None):
        self.player, self.people = tuple(player), [tuple(p) for p in people]
        self.leaveAt, self.eventAt = leaveAt, eventAt   # clock when people go; tile where a script stops you
        self.clock, self.refused, self.box = 0.0, 0, False

    def ram(self, tile):
        return (tile[0] - DELTA[0], tile[1] - DELTA[1])

    def read_range(self, addr, length):
        assert addr == ADDR
        x, y = self.ram(self.player)
        raw = slot(x, y, 255, flags=0x000180C1)
        for i, p in enumerate(self.people, 1):
            raw += slot(*self.ram(p), i)
        return raw.ljust(length, b"\0")[:length]

    def observe(self):
        x, y = self.ram(self.player)
        state = {"map_bank": BANK, "map_number": NUMBER, "x": x, "y": y, "in_battle": False}
        return {"mapName": TOWN, "tile": self.player}, state

    def step(self, direction):
        dc, dr = STEP[direction]
        nxt = (self.player[0] + dc, self.player[1] + dr)
        if self.player == self.eventAt:
            self.refused, self.box = self.refused + 1, True
            return "blocked"
        if nxt in self.people or PF.tileData[TOWN]["tiles"][nxt[1]][nxt[0]] == BLOCKED:
            self.refused += 1
            return "blocked"
        self.player = nxt
        return "moved"

    def sleep(self, seconds):
        self.clock += seconds
        if self.leaveAt is not None and self.clock >= self.leaveAt:
            self.people = []


@pytest.fixture
def make(monkeypatch):
    def build(world: World) -> Navigator:
        monkeypatch.setattr(navmod.time, "sleep", world.sleep)
        nav = Navigator.__new__(Navigator)
        nav.pf, nav.client, nav.facing, nav._lastBlocked = PF, world, None, None
        nav.warpStack, nav.collectedItems = [], set()
        nav.observe, nav._step, nav._boxUp = world.observe, world.step, lambda: world.box
        monkeypatch.setattr(nav, "inferCapabilities", lambda _s: set())
        monkeypatch.setattr(nav, "_gameState", dict)
        return nav
    return build


def walk(nav, goal=(12, 2)):
    return nav.goToTile(TOWN, goal, maxSteps=60)


class Dump:
    def read_range(self, addr, length):
        return ROUTE1[:length]


def test_people_are_read_from_the_real_table():
    people = npcs.parse(ROUTE1, 3, 19)
    assert [(p.localId, p.tile, p.prev, p.facing) for p in people] == [(1, (6, 27), (6, 28), "Up")]
    assert npcs.parse(ROUTE1, 3, 0) == []  # the player slot's stale map must not make it a person


def test_only_people_on_screen_are_seen():
    # The person is 7 left; at (6, 27) they are 5 up from (13, 32), off the top edge, and 4 up from (13, 31).
    assert npcs.read(Dump(), (3, 19, 13, 32)) == []
    assert [p.localId for p in npcs.read(Dump(), (3, 19, 13, 31))] == [1]
    assert npcs.read(Dump(), (3, 19, 14, 31)) == []  # 8 left, off the side


def test_without_the_hook_people_stay_invisible_as_upstream(make):
    nav = make(World((12, 8), people=[(12, 5)]))
    nav.occupied = None
    result = walk(nav)
    assert result["status"] == "stuck" and "blocked 4x" in result["reason"], result


def test_a_person_on_the_path_is_walked_round(make):
    world = World((12, 8), people=[(12, 5)])
    result = walk(make(world))
    assert result["status"] == "arrived", result
    assert world.refused == 0


def test_a_blocked_exit_is_waited_out(make):
    world = World((12, 8), people=[(12, 1), (13, 1)], leaveAt=2)  # both tiles of the way north
    result = walk(make(world), goal=(12, 0))
    assert result["status"] == "arrived", result
    assert world.clock >= 2


def test_people_who_never_move_end_the_walk_and_are_named(make):
    world = World((12, 8), people=[(12, 1), (13, 1)])
    result = walk(make(world), goal=(12, 0))
    assert result["status"] != "arrived"
    assert world.clock <= BLOCKED_LIMIT * 5  # bounded wait, not a hang
    assert "(12, 1)" in result["reason"] or "(13, 1)" in result["reason"], result


def test_a_scripted_stop_with_a_box_ends_the_walk_at_once(make):
    world = World((12, 8), eventAt=(12, 6))
    result = walk(make(world))
    assert result["status"] == "interrupted", result
    assert world.refused == 1


def test_a_person_ahead_is_not_evidence_against_the_map_offset(monkeypatch):
    here = (10, 10)
    for people, recorded in (([(10, 9)], False), ([], True)):
        world = World((here[0] + DELTA[0], here[1] + DELTA[1]), people=[(10 + DELTA[0], 9 + DELTA[1])] if people else [])
        monkeypatch.setattr(navmod.time, "sleep", lambda _s: None)
        nav = Navigator.__new__(Navigator)
        nav.client, nav.facing, nav._lastBlocked = world, "Up", None
        nav._tap = lambda *_a, **_k: None
        monkeypatch.setattr(nav, "_ramPos", lambda *_a: (BANK, NUMBER) + here)
        assert nav._step("Up") == "blocked"
        assert (nav._lastBlocked is not None) == recorded
