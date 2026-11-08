"""npcs.py and Navigator.occupied: people on screen are walked round, waited for, not taken for walls,
and named from the ROM's object index or their sprite.

Real Pallet Town grid, fake world and client, no emulator: deploy/test-box.sh run tests/test_npcs.py
"""

import struct
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking"):
    sys.path.insert(0, str(p))
import navigator as navmod
import npcs
import rommaps
import tiles
from navigator import BLOCKED_LIMIT, Navigator
from pathfinder import BLOCKED, Pathfinder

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

# Live slots read on tests/states/lab_starters.ss0 (Oak's lab, player at RAM (6, 4)) and nurse_welcome.ss0
# (Viridian Center, player at (7, 4)); the rest of each table is empty.
LAB = bytes.fromhex(
    "c180810000000b00ff0304330d0013000d000b000d000b002200003d0100000002000100"
    "0100800001370100010304330a0012000a0012000a00120011000000ff00000001000000"
    "01008000023003000203043309001100090011000900110022410000ff00000002000000"
    "01008000033701000303043312001100120011001200110011000000ff00000001000000"
    "01108000045c0800050304000f000b000f000b000f000b0011110000ff00000001000000"
    "01108000065c08000603040010000b0010000b0010000b0011110000ff00000001000000"
    "01108000075c08000703040011000b0011000b0011000b0011110000ff00000001000000"
    "0100800008480800080304330c000b000c000b000c000b0022110000ff00000002000000"
    "0100800009470800040304330d000a000d000a000d000a0011110000ff00000001000000"
    "011080000a5e0800090304000b0008000b0008000b00080011110000ff00000001000000"
    "011080000b5e08000a0304000c0008000c0008000c00080011110000ff00000001000000")
NURSE = bytes.fromhex(
    "c180010000000b00ff0405330e000f000e000b000e000b002200003d0100000002000100"
    "c100800001400800010405330e0009000e0009000e000900111100000000000001000000"
    "01018000023d08000204053313000c0013000c0013000c0011110000ff00000001000000"
    "0101800003130100030405330b000e000b000e000b000e0033110000ff00000003000000"
    "01018000041202000404053309000a0009000b0009000b0011110000ff00000001000000")
LAB_MAP, NURSE_MAP = "4-3-PalletTown_ProfessorOaksLab", "5-4-ViridianCity_PokemonCenter_1F"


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

    def __init__(self, player, people=(), leaveAt=None, eventAt=None, stepIn=None):
        self.player, self.people = tuple(player), [tuple(p) for p in people]
        self.leaveAt, self.eventAt = leaveAt, eventAt   # clock when people go; tile where a script stops you
        self.stepIn = stepIn  # (player tile, person tile): someone walks in once the player gets there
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
        if self.stepIn and self.player == self.stepIn[0]:
            self.people.append(self.stepIn[1])
            self.stepIn = None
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
    built = []

    def build(world: World) -> Navigator:
        monkeypatch.setattr(navmod.time, "sleep", world.sleep)
        nav = Navigator.__new__(Navigator)
        nav.pf, nav.client, nav.facing, nav._learned = PF, world, None, (None, [])
        built.append(nav)
        nav.warpStack, nav.collectedItems = [], set()
        nav.observe, nav._step, nav._boxUp = world.observe, world.step, lambda: world.box
        monkeypatch.setattr(nav, "inferCapabilities", lambda _s: set())
        monkeypatch.setattr(nav, "_gameState", dict)
        monkeypatch.setattr(nav, "_battleStarting", lambda: False)  # these worlds never hold a battle
        return nav
    yield build
    for nav in built:  # PF is shared: a learned step must not reach the next test
        nav._forgetLearned(None)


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
    # 7 left and 5 down is the screen's corner, 12 tiles by Manhattan: it is listed, as the screen shows it
    corner = (3, 19, 13, 22)
    assert "PEOPLE NEAR YOU" in npcs.report(npcs.read(Dump(), corner), corner)


def test_a_person_the_object_table_missed_is_learned_as_a_wall(make):
    nav = make(World((12, 8), people=[(12, 5)]))
    nav.occupied = lambda ram: set()
    result = walk(nav)
    assert result["status"] == "arrived", result  # the bump is learned as a wall and walked round
    assert nav._learned == (TOWN, [[12, 6, "Up"]])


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


def test_a_person_who_steps_in_the_way_is_not_learned_as_a_wall(make):
    world = World((12, 8), stepIn=((12, 6), (12, 5)))
    nav = make(world)
    result = walk(nav)
    assert result["status"] == "arrived", result
    assert world.refused == 1 and nav._learned == (None, [])


def names(raw, ram, mapName, beaten=lambda: set()):
    people = npcs.parse(raw, ram[0], ram[1])
    return people, npcs.labels(people, mapName, (0, 0), PF.objectIndex, PF.objectTrainers, beaten)


def test_people_are_named_from_the_index_else_by_their_sprite():
    ram = (4, 3, 6, 4)
    people, said = names(LAB, ram, LAB_MAP)
    report = npcs.report(people, ram, said)
    assert "- Professor Oak, 1 up, facing you" in report, report
    assert "- Rival, 1 left, facing up" in report, report
    assert report.count("an item ball,") == 3 and "an item ball, 2 right\n" in report, report  # things face no one
    ram = (5, 4, 7, 4)
    people, said = names(NURSE, ram, NURSE_MAP)
    report = npcs.report(people, ram, said)
    assert "- Nurse, 2 up, facing you" in report, report  # her index entry is the counter tile in front of her
    assert "- a youngster, 5 left, facing down" in report, report
    _, said = names(NURSE, ram, None)  # no fix: sprite words only
    assert said[1] == "a nurse"


def test_things_are_listed_apart_from_people():
    ram = (4, 3, 6, 4)
    people, said = names(LAB, ram, LAB_MAP)
    peopleBlock, thingsBlock = npcs.report(people, ram, said).split("\n\n")
    assert peopleBlock.startswith("PEOPLE NEAR YOU") and "item ball" not in peopleBlock, peopleBlock
    assert thingsBlock.startswith("THINGS NEAR YOU") and thingsBlock.count("- an item ball,") == 3, thingsBlock
    assert "Professor Oak" not in thingsBlock, thingsBlock
    people = [p for p in people if npcs.isThing(p)]
    assert npcs.report(people, ram, said).startswith("THINGS NEAR YOU")  # no empty people block


def test_a_beaten_trainer_says_so():
    (mapName, col, row), ids = next(iter(PF.objectTrainers.items()))
    person = npcs.Person(1, 18, (col, row), (col, row), (col, row), "Down")
    calls = []

    def label(beaten):
        return npcs.labels([person], mapName, (0, 0), PF.objectIndex, PF.objectTrainers,
                           lambda: calls.append(1) or beaten)[1]

    assert label({ids[0]}).endswith(" (beaten)")
    assert not label(set()).endswith("(beaten)") and not label(None).endswith("(beaten)")
    assert len(calls) == 3
    calls.clear()
    names(NURSE, (5, 4, 7, 4), NURSE_MAP, lambda: calls.append(1))
    assert not calls  # no trainer on screen: no flags read


def test_a_bump_names_who_is_in_the_way(make, monkeypatch):
    world = World((12, 6), people=[(12, 5)])
    nav = make(world)
    x, y = world.ram(world.player)
    monkeypatch.setattr(nav, "_ramPos", lambda *_a: (BANK, NUMBER, x, y))
    monkeypatch.setattr(nav, "locate", lambda: {"mapName": TOWN, "tile": world.player})
    said = nav.blockedBy("Up")
    assert said.startswith("stopped: a girl is standing at (12, 5)"), said  # slot() draws everyone as gfx 7


def test_a_boulder_that_stays_says_what_is_beyond_it(make, monkeypatch):
    world = World((12, 6), people=[(12, 5)])
    nav = make(world)
    x, y = world.ram(world.player)
    monkeypatch.setattr(nav, "_ramPos", lambda *_a: (BANK, NUMBER, x, y))
    monkeypatch.setattr(nav, "locate", lambda: {"mapName": TOWN, "tile": world.player})
    real = npcs.read
    monkeypatch.setattr(npcs, "read", lambda *a: [replace(p, gfx=rommaps.BOULDER) for p in real(*a)])
    monkeypatch.setattr(tiles, "blockedBy", lambda ram, way: "hit something solid")
    said = nav.blockedBy("Up")
    assert "did not move (pushed up, it would hit something solid)" in said and said.endswith("once you leave the floor"), said
    monkeypatch.setattr(tiles, "blockedBy", lambda ram, way: None)
    assert len("walked 0 of 1 tile(s) Up, then stopped: " + said) < 180  # the history line keeps it whole
    assert "check it with A" in nav.blockedBy("Up")  # nothing explains the stay: the old line


class Game:
    """The last-talked variable and the object table, as the client reads them."""

    def __init__(self, raw, talked):
        self.raw, self.talked = raw, talked

    def read_range(self, addr, length):
        return struct.pack("<H", self.talked) if addr == npcs.LAST_TALKED else self.raw[:length]


def facing(raw, way, bank=None, number=None):
    """raw with the player turned way, every slot moved to map (bank, number) when given."""
    out = bytearray(raw)
    turn = {v: k for k, v in npcs.FACING.items()}[way]
    for i in range(len(out) // npcs.SLOT):
        at = i * npcs.SLOT
        if out[at + 8] == npcs.PLAYER_ID:
            out[at + 0x18] = (out[at + 0x18] & 0xF0) | turn
        if bank is not None:
            out[at + 0xA], out[at + 9] = bank, number
    return bytes(out)


class Saved:
    def __init__(self):
        self.data, self.saves = {}, 0

    def save(self):
        self.saves += 1


def test_people_not_talked_to_are_marked_until_the_game_says_they_were():
    ram, memory = (4, 3, 6, 4), Saved()
    game = Game(facing(LAB, "Down"), 4)  # the lab state was saved just after Oak spoke; nobody is below
    people, said = names(LAB, ram, LAB_MAP)
    met = npcs.Met()
    met.check(game, memory, people, ram, boxUp=False)
    report = npcs.report(people, ram, said, met.ids(memory, ram))
    assert "- Professor Oak (not talked to yet), 1 up" in report, report  # a first read is old news
    assert "an item ball, 2 right" in report  # things are never marked
    game.talked = 5
    met.check(game, memory, people, ram, boxUp=True)
    assert met.ids(memory, ram) == set()  # a ball is not a person
    game.talked = 8
    met.check(game, memory, people, ram, boxUp=False)  # the value changed: the rival was talked to
    game.talked = 4
    met.check(game, memory, people, ram, boxUp=True)
    assert met.ids(memory, ram) == {4, 8} and memory.data["talked"] == {"4-3": [8, 4]} and memory.saves == 2
    after = npcs.report(people, ram, said, met.ids(memory, ram))
    assert "Oak (not talked" not in after and "Rival (not talked" not in after  # the far scientists are listed too
    far = (4, 3, 6, 8)  # Oak is 5 away: a box up now is someone else's
    other, kept = npcs.Met(), Saved()
    other.check(game, kept, people, far, boxUp=True)
    assert other.ids(kept, far) == set()


def test_the_person_faced_when_a_box_opens_was_talked_to_whatever_their_local_id():
    memory, met = Saved(), npcs.Met()
    lab, there = (4, 3, 6, 4), (5, 7, 6, 5)  # there: another map whose Oak has the same local id
    game = Game(facing(LAB, "Up"), 4)
    met.check(game, memory, npcs.parse(game.raw, 4, 3), lab, boxUp=True)
    assert met.ids(memory, lab) == {4}
    game.raw = facing(LAB, "Up", 5, 7)  # the game's last-talked value stays 4: only the faced person tells
    people = npcs.parse(game.raw, 5, 7)
    met.check(game, memory, people, there, boxUp=True)  # 2 up: across a counter
    assert met.ids(memory, there) == {4}
    far = (5, 8, 6, 6)
    game.raw = facing(LAB, "Up", 5, 8)
    met.check(game, memory, npcs.parse(game.raw, 5, 8), far, boxUp=True)
    assert met.ids(memory, far) == set()  # 3 up is out of reach
    met.check(game, memory, people, there, boxUp=True)
    assert memory.saves == 2  # a mark already kept is not saved again
    said = {4: "Professor Oak", 8: "a lass (beaten)", 1: "an aide", 5: "an item ball"}
    report = npcs.report(people, there, said, {4, 8})
    assert "- Professor Oak (talked to), 2 up" in report, report
    assert "- a lass (beaten), 1 up, 1 left" in report and "- an item ball, 1 up, 2 right" in report, report


def test_a_follow_plans_beside_where_the_person_stands_now(make, monkeypatch):
    import follow
    world = World((6, 10), people=[(5, 15)])  # Pallet Town: the sign at (5, 14) is above them
    nav = make(world)
    monkeypatch.setattr(nav, "_ramPos", lambda *_a: (BANK, NUMBER, *world.ram(world.player)))
    nav.pf.avoid = {}
    plan = follow.planTo(nav, 1)
    first = plan(TOWN, world.player, set())
    assert first["target"]["tile"] == [5, 15] and first["path"][-1][1:] == (4, 15), first  # nearest free side; up is the sign
    assert first["interact"] == {"face": "Right", "press": "A"}
    world.people = [(9, 15)]  # they walked off: the next pass plans to where they are now
    assert plan(TOWN, world.player, set())["target"]["tile"] == [9, 15]
    world.people = []
    assert not plan(TOWN, world.player, set())["found"]


def test_an_examine_stands_where_the_sign_can_be_read(make, monkeypatch):
    import follow
    world = World((6, 10))
    nav = make(world)
    monkeypatch.setattr(nav, "_ramPos", lambda *_a: (BANK, NUMBER, *world.ram(world.player)))
    nav.pf.avoid = {}
    sign = world.ram((5, 14))  # Pallet Town's sign: solid, so the walk ends beside it
    plan = follow.planBeside(nav, lambda _ram: sign, ("Up",))(TOWN, world.player, set())
    assert plan["path"][-1][1:] == (5, 15) and plan["interact"] == {"face": "Up", "press": "A"}, plan
    anySide = follow.planBeside(nav, lambda _ram: sign)(TOWN, world.player, set())
    assert anySide["path"][-1][1:] == (5, 13), anySide  # the nearest side, from above


def test_a_walk_to_something_on_screen_never_leaves_its_map():
    """A door on Silph Co 5F was reached only through 3F: the walk left, replanned to the door's tile numbers on 3F,
    pressed A at nothing and said it had walked to the door."""
    import follow
    import rommaps
    fifth, third, door = "1-51-SilphCo_5F", "1-49-SilphCo_3F", (7, 18)
    maps = rommaps.need()
    maps.show(PF, set())
    ram = [(*maps.maps[fifth], 9, 19)]
    nav = SimpleNamespace(pf=PF, warpStack=[], _ramPos=lambda: ram[0])
    plan = follow.planBeside(nav, lambda _ram: door, them="a door")
    assert not plan(fifth, (9, 19), set())["found"]
    ram[0] = (*maps.maps[third], 8, 19)
    assert not plan(third, (8, 19), set())["found"]
    maps.show(PF, set())


def test_a_thing_no_walk_reaches_is_not_listed(monkeypatch):
    """Silph Co 5F's blinking lights sit behind a wall: `examine` answered no_route to them every turn (2026-11-01)."""
    import follow
    import rommaps
    fifth = "1-51-SilphCo_5F"
    maps = rommaps.need()
    maps.show(PF, set())
    monkeypatch.setattr(npcs, "read", lambda *_a: [])
    nav = SimpleNamespace(pf=PF, warpStack=[], client=None)
    for tile, lost, shown in (((15, 7), {("sign", (15, 10))}, "blinking lights, 3 down"), ((29, 2), set(), "a sign")):
        ram = (*maps.maps[fifth], *tile)
        nav._ramPos = lambda ram=ram: ram
        hidden = follow.stranded(nav, ram, {"mapName": fifth, "tile": tile}, set())  # the pad's lights; the floor sign
        assert hidden == lost, hidden
        listed = npcs.report([], ram, signs=follow.signs(ram), hidden=hidden)
        assert (shown in listed) == (not lost), listed
    maps.show(PF, set())


def test_a_person_no_walk_reaches_is_not_listed(monkeypatch):
    """Silph Co 11F's old man stands in the room behind the Card Key door: `talk` answered no_route every turn (2026-11-01)."""
    import follow
    import rommaps
    eleventh = "1-57-SilphCo_11F"
    maps = rommaps.need()
    maps.show(PF, set())
    gfx = next(iter(npcs.PEOPLE))
    nav = SimpleNamespace(pf=PF, warpStack=[], client=None)
    for tile, at, lost in (((9, 5), (9, 9), True), ((9, 5), (9, 4), False)):  # behind the shut door; in the hall
        ram = (*maps.maps[eleventh], *tile)
        nav._ramPos = lambda ram=ram: ram
        old = npcs.Person(7, gfx, at, at, at, "Down")
        monkeypatch.setattr(npcs, "read", lambda *_a, old=old: [old])
        hidden = follow.stranded(nav, ram, {"mapName": eleventh, "tile": tile}, set())
        assert (("object", 7) in hidden) == lost, hidden
        listed = npcs.report([old], ram, hidden=hidden)
        assert ("PEOPLE NEAR YOU" in listed) == (not lost), listed
    maps.show(PF, set())


def test_a_door_block_is_one_thing_and_one_read_covers_it(monkeypatch):
    """Silph Co 5F's door by the pad is 2 by 2: as four lines one was always not looked at yet. Only doors merge."""
    import follow
    import rommaps
    import tiles
    maps = rommaps.need()
    fifth = maps.maps["1-51-SilphCo_5F"]
    pad = (*fifth, 10, 20)
    found = follow.signs(pad)
    doors = [s for s in found if s[1] in {(7, 18), (8, 18), (7, 19), (8, 19)}]
    assert len(doors) == 1 and set(doors[0][3]) == {(7, 18), (8, 18), (7, 19), (8, 19)}, found
    monkeypatch.setattr(npcs, "playerFacing", lambda _client: "Up")
    looked = npcs.Looked()
    looked.check(None, [], found, (*fifth, 7, 20))  # faces (7, 19), not the tile the line names
    assert {("sign", t) for t in doors[0][3]} <= looked.ids((*fifth, 7, 20))
    for (bank, number) in maps.maps.values():
        events = tiles.mapEvents(maps.rom, bank, number)["signs"]
        words = tiles.signWords(maps.rom, bank, number)
        blocks = follow._blocks({e["tile"] for e in events if words[e["tile"]] == "door"})
        assert all(words[t] == "door" for block in blocks.values() for t in block)
        others = {e["tile"] for e in events if words[e["tile"]] != "door"}
        assert not others & set(blocks), (bank, number)


def test_signs_on_screen_are_read_from_the_rom_and_listed_as_things():
    import follow
    ram = (BANK, NUMBER, 5, 10)
    found = follow.signs(ram)
    assert [(label, faces) for label, _, faces, *_ in found] == [("a sign", None)] * 3, found
    assert follow.signs((BANK, NUMBER, 5, 40)) == []  # off screen
    block = npcs.report([], ram, signs=found)
    assert block.startswith("THINGS NEAR YOU  (to look at one: examine <thing>)") and block.count("- a sign,") == 3


def test_things_a_box_opened_on_are_marked_for_this_visit_only():
    lab = (4, 3, 7, 4)  # one left of the item ball 2 right of where the lab state stands
    people, said = names(LAB, lab, LAB_MAP)
    ball = next(p for p in people if npcs.isThing(p) and p.tile == (8, 4))
    # the sign reads only from below
    signs = [("a trash can", (7, 5), None, ((7, 5),), False), ("a sign", (6, 4), ("Up",), ((6, 4),), False)]
    looked = npcs.Looked()
    looked.check(Game(facing(LAB, "Right"), 4), people, signs, lab)
    looked.check(Game(facing(LAB, "Down"), 4), people, signs, lab)
    looked.check(Game(facing(LAB, "Left"), 4), people, signs, lab)  # beside the sign, not below it
    assert looked.ids(lab) == {("object", ball.localId), ("sign", (7, 5))}
    report = npcs.report(people, lab, said, signs=signs, looked=looked.ids(lab))
    assert "- an item ball (looked at), 1 right\n" in report and "- a trash can (looked at), 1 down" in report, report
    assert "- a sign (not looked at yet), 1 left" in report and report.count("(not looked at yet)") == 5, report  # the far Pokedex is on screen too
    out = (4, 4, 7, 4)
    assert looked.ids(out) == set() and looked.ids(lab) == set()  # left and came back
    looked.check(Game(facing(LAB, "Down"), 4), people, signs, lab)
    looked.reset()  # a Load
    assert looked.ids(lab) == set()


def test_a_read_that_stands_outlives_the_map_until_the_objective_changes(monkeypatch, tmp_path):
    """Silph Co 5F's pad is reached only through 9F, so a door read for one visit drew the model off it every time."""
    lab, out = (4, 3, 7, 4), (4, 4, 7, 4)
    people, said = names(LAB, lab, LAB_MAP)
    signs = [("a door", (7, 5), None, ((7, 5),), True), ("a sign", (6, 4), None, ((6, 4),), False)]
    monkeypatch.setattr(npcs, "visitStamp", lambda _client: ("", 1))
    looked = npcs.Looked(tmp_path / "looked.json")
    looked.forObjective("first")
    looked.check(Game(facing(LAB, "Down"), 4), people, signs, lab)
    looked.check(Game(facing(LAB, "Right"), 4), people, signs, lab)
    assert looked.ids(out) == set() and looked.ids(lab) == {("sign", (7, 5))}  # left and came back
    report = npcs.report(people, lab, said, signs=signs, looked=looked.ids(lab))
    assert "a door" not in report and "- a sign (not looked at yet)" in report, report
    assert "- an item ball (not looked at yet), 1 right" in report, report  # an object is never dropped: it can change
    restarted = npcs.Looked(tmp_path / "looked.json")
    restarted.forObjective("first")
    assert restarted.ids(lab) == {("sign", (7, 5))}
    restarted.forObjective("second")
    assert restarted.ids(lab) == set()


def test_a_sign_stands_read_unless_a_map_load_changes_it_or_it_asks():
    """Every sign in the ROM: the cans and the lift panels answer by what a load left, and a slot machine is used."""
    import follow
    import rommaps
    import tiles
    maps = rommaps.need()
    stays = {}
    for name, (bank, number) in maps.maps.items():
        lasting = rommaps.lastingSigns(maps.rom, bank, number)
        for tile, word in tiles.signWords(maps.rom, bank, number).items():
            stays.setdefault((word, name), []).append(tile not in lasting)
    assert sum(sum(stayed) for (word, _), stayed in stays.items() if word == "slot machine") == 19
    assert all(all(stayed) for (word, name), stayed in stays.items() if word == "panel" or
               word == "trash can" and "VermilionCity_Gym" in name)
    assert not any(any(stayed) for (word, name), stayed in stays.items() if word == "door" and "SilphCo" in name)
    fifth = maps.maps["1-51-SilphCo_5F"]
    found = {tile: (label, block) for label, tile, _, block, _ in follow.signs((*fifth, 22, 10))}
    assert found[23, 8] == ("a painting", ((23, 8), (24, 8))), found
    assert found[21, 8] == ("blinking lights", ((20, 8), (21, 8))), found
