"""Every name in harness/objectives.json resolves: a map, flag, item, species or trainer that is misspelled makes a
condition that can never hold and strands the model on that objective for good.

Walks done, skip_if and the detail parts' until, with all/any/not nested. A key this file does not know fails it, so a
new kind of condition cannot slip past unchecked. Reads only the ROM and the json files:
deploy/test-box.sh run tests/test_walkthrough_resolves.py

OBJECTIVES_UNDER_TEST=<path> checks another copy of the walkthrough, to show the test failing on a mutated one.
"""

import json
import os
import sys
from itertools import pairwise
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/locationTracking"), str(REPO / "harness/battle")]
import player_ai
import rommaps
import tiles
from notes import squash
from objectives import OBJECTIVES_FILE, Objective, flagIds, varId
from trainer_dump import MOVE_NAMES

TRAINERS_FILE = REPO / "harness/battle/trainers.json"
MAP_NAMES_FILE = REPO / "harness/mapnames.json"
OBJECTIVE_KEYS = {"id", "title", "detail", "hint", "completion", "done", "skip_if", "trainer", "foes", "places", "route",
                  "reopens"}
PLACES_KEYS = {"hide", "reason"}
DETAIL_PART_KEYS = {"text", "until", "after"}
NUMBER_KEYS = {"badges", "party", "level", "money", "dex_caught"}
NAME_KEYS = {"has", "lacks", "species", "knows", "flag"}
NESTED_KEYS = {"all", "any", "not"}
CONDITION_KEYS = NUMBER_KEYS | NAME_KEYS | NESTED_KEYS | {"map", "ready_for", "var"}


def asList(value):
    return value if isinstance(value, list) else [value]


class Known:
    """What a name may be, read once from the files and the ROM."""

    def __init__(self, maps: rommaps.RomMaps):
        groups = json.loads(MAP_NAMES_FILE.read_text())
        self.groups = groups
        self.mapNames = {f"{b}-{n}-{name}" for b, names in enumerate(groups) for n, name in enumerate(names)}
        self.items = {squash(maps._itemName(i)) for i in range(400)}
        self.species = {squash(maps.species.speciesName(i)) for i in range(1, 440)}
        self.moves = {squash(rommaps._decode(maps.rom, MOVE_NAMES - tiles.ROM_BASE + 13 * i, 13) or "") for i in range(1, 355)}
        self.trainers = set(json.loads(TRAINERS_FILE.read_text()))
        # friendly names of two maps with a door or an edge between them: how a route's maps follow each other
        self.links = {(player_ai.friendlyMapName(a), player_ai.friendlyMapName(c["toMap"]))
                      for a, conns in maps.connections.items() for c in conns if c.get("toMap")}
        self.places = [(name, category) for data in maps.tileData.values()
                       for key, name in data["objects"].items() for category in [data["objectCategories"][key]]]
        self.places += [(name, "item") for data in maps.tileData.values() for name in data["items"].values()]
        self.places += [(player_ai.friendlyMapName(name), player_ai.EXIT_CATEGORY) for name in maps.maps]

    def isMap(self, target) -> bool:
        if isinstance(target, str):
            return target in self.mapNames
        if isinstance(target, list) and len(target) == 2 and all(isinstance(v, int) for v in target):
            bank, number = target
            return 0 <= bank < len(self.groups) and 0 <= number < len(self.groups[bank])
        return False

    def isPlace(self, pattern: str) -> bool:
        """Matched the way a destination is hidden at play: Objective.hides, against every name the planner lists."""
        hider = Objective(id="probe", title="probe", places={"hide": [pattern]})
        return any(hider.hides(name, category) for name, category in self.places)


@pytest.fixture(scope="module")
def known() -> Known:
    roms = sorted((REPO / "rom").glob("*.gba"))
    if not roms:
        pytest.skip("no ROM in rom/")
    return Known(rommaps.RomMaps(str(roms[0])))


def conditionProblems(condition, known: Known, where: str) -> list[str]:
    if not isinstance(condition, dict) or not condition:
        return [f"{where}: a condition must be a non-empty object, got {condition!r}"]
    problems = []
    for key, value in condition.items():
        here = f"{where}.{key}"
        if key in ("all", "any"):
            parts = asList(value)
            problems += [p for i, part in enumerate(parts) for p in conditionProblems(part, known, f"{here}[{i}]")]
            problems += [] if parts else [f"{here}: no conditions in it"]
        elif key == "not":
            problems += conditionProblems(value, known, here)
        elif key in NUMBER_KEYS:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                problems.append(f"{here}: {value!r} is not a whole number")
        elif key == "map":
            isPair = isinstance(value, list) and len(value) == 2 and all(isinstance(v, int) for v in value)
            targets = [value] if isPair else asList(value)
            problems += [f"{here}: no map {t!r} in mapnames.json" for t in targets if not known.isMap(t)]
        elif key in NAME_KEYS:
            problems += nameProblems(key, asList(value), known, here)
        elif key == "var":
            problems += varProblems(value, here)
        elif key == "ready_for":
            if value not in known.trainers:
                problems.append(f"{here}: no trainer {value!r} in trainers.json")
        else:
            problems.append(f"{here}: unknown condition {key!r}, teach this test about it")
    return problems


def varProblems(value, where: str) -> list[str]:
    if not isinstance(value, dict) or not value:
        return [f"{where}: {value!r} is not {{var name: number}}"]
    problems = [f"{where}: no var {n!r} in flag_ids.json" for n in value if varId(n) is None]
    return problems + [f"{where}.{n}: {v!r} is not a whole number from 0 to 65535" for n, v in value.items()
                       if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 0xFFFF]


def nameProblems(key: str, names: list, known: Known, where: str) -> list[str]:
    if not names or not all(isinstance(n, str) and n for n in names):
        return [f"{where}: {names!r} is not a name or a list of names"]
    if key == "flag":
        return [f"{where}: no flag {n!r} in flag_ids.json" for n in names if flagIds(n) is None]
    # Exact on letters and digits: the bag match at play is fuzzy, which would let a misspelling through here.
    table, what = {"species": (known.species, "species"), "knows": (known.moves, "move")}.get(key, (known.items, "item"))
    return [f"{where}: no {what} {n!r} in the ROM" for n in names if squash(n) not in table]


def walkthroughProblems(walkthrough: dict, known: Known) -> list[str]:
    problems = []
    for position, objective in enumerate(walkthrough["objectives"]):
        where = objective.get("id") or f"#{position + 1}"
        problems += [f"{where}: unknown field {k!r}, teach this test about it" for k in objective.keys() - OBJECTIVE_KEYS]
        problems += conditionProblems(objective.get("done"), known, f"{where}.done")
        if "skip_if" in objective:
            problems += conditionProblems(objective["skip_if"], known, f"{where}.skip_if")
        detail = objective.get("detail", "")
        for i, part in enumerate(detail if isinstance(detail, list) else []):
            if isinstance(part, dict):
                problems += [f"{where}.detail[{i}]: unknown key {k!r}, teach this test about it"
                             for k in part.keys() - DETAIL_PART_KEYS]
                for key in ("until", "after"):
                    if key in part:
                        problems += conditionProblems(part[key], known, f"{where}.detail[{i}].{key}")
        trainer = objective.get("trainer")
        if trainer and trainer not in known.trainers:
            problems.append(f"{where}.trainer: no trainer {trainer!r} in trainers.json")
        for i, foe in enumerate(objective.get("foes") or []):
            if foe.get("trainer") not in known.trainers:
                problems.append(f"{where}.foes[{i}]: no trainer {foe.get('trainer')!r} in trainers.json")
            problems += conditionProblems(foe.get("until"), known, f"{where}.foes[{i}].until")
        route = objective.get("route") or []
        problems += [f"{where}.route: {a!r} and {b!r} are not next to each other on the map"
                     for a, b in pairwise(route) if (a, b) not in known.links]
        places = objective.get("places") or {}
        problems += [f"{where}.places: unknown key {k!r}, teach this test about it" for k in places.keys() - PLACES_KEYS]
        problems += [f"{where}.places.hide: nothing the planner lists matches {p!r}"
                     for p in places.get("hide") or [] if not known.isPlace(p)]
    return problems


def walkthrough() -> dict:
    return json.loads(Path(os.environ.get("OBJECTIVES_UNDER_TEST", OBJECTIVES_FILE)).read_text())


def test_everyNameInTheWalkthroughResolves(known):
    assert walkthroughProblems(walkthrough(), known) == []


# Each replaces one field of the first objective and names what the failure must point at.
MUTATIONS = {
    "a misspelled map": ("done", {"map": "4-3-PalletTown_ProfessorOakLab"}, "ProfessorOakLab"),
    "a map bank that is not there": ("done", {"map": [99, 0]}, "[99, 0]"),
    "a map in a list that is not there": ("done", {"map": ["4-3-PalletTown", "nowhere"]}, "nowhere"),
    "a misspelled flag": ("skip_if", {"flag": "FLAG_GOT_HM011"}, "FLAG_GOT_HM011"),
    "a misspelled var": ("done", {"var": {"VAR_MAP_SCENE_POKEMON_TOWER_6": 1}}, "VAR_MAP_SCENE_POKEMON_TOWER_6"),
    "a var with no number": ("done", {"var": {"VAR_MAP_SCENE_POKEMON_TOWER_6F": "calmed"}}, "calmed"),
    "a misspelled item": ("done", {"has": "OAKS PARCLE"}, "OAKS PARCLE"),
    "a species that is not there": ("done", {"all": [{"not": {"species": "BULBASOUR"}}]}, "BULBASOUR"),
    "a move that is not there": ("done", {"knows": "SURFF"}, "SURFF"),
    "a foe that is not in the roster": ("foes", [{"trainer": "rival-silpn"}], "rival-silpn"),
    "a trainer that is not in the roster": ("done", {"ready_for": "brok"}, "brok"),
    "a trainer field that is not in the roster": ("trainer", "brok", "brok"),
    "a route with a map skipped": ("route", ["Route 11", "Digletts Cave B 1F"], "not next to each other"),
    "a misspelled hide": ("places", {"hide": ["Oaks Labb"]}, "Oaks Labb"),
    "a name in an until": ("detail", [{"text": "x", "until": {"flag": "FLAG_NO_SUCH"}}], "FLAG_NO_SUCH"),
    "a name in an after": ("detail", [{"text": "x", "after": {"flag": "FLAG_NO_SUCH"}}], "FLAG_NO_SUCH"),
    "a condition key nobody taught the test": ("done", {"weather": "rain"}, "weather"),
    "an empty condition inside all": ("done", {"all": [{"badges": 1}, {}]}, "non-empty"),
    "a field nobody taught the test": ("until", {"badges": 1}, "until"),
}


@pytest.mark.parametrize("name", MUTATIONS)
def test_aWrongNameInTheWalkthroughFailsTheCheck(known, name):
    field, value, fragment = MUTATIONS[name]
    raw = json.loads(OBJECTIVES_FILE.read_text())
    raw["objectives"][0][field] = value
    problems = walkthroughProblems(raw, known)
    assert any(fragment in p for p in problems), f"{name} went through: {problems}"
