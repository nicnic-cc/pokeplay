"""
Objectives and memory: what the player is supposed to be doing, and where it
writes down how far it has got.

Two files, both plain JSON so you can read and edit them without the harness:

  objectives.json   an ordered walkthrough. Each entry is a piece of intent
                    ("go to the Viridian Mart and pick up Oak's Parcel") plus a
                    machine-checkable completion condition. Hand-authored.
  memories.json     what the player has worked out for itself: which objective
                    it is on, when it finished the earlier ones, which starter
                    this run took, and any notes it chose to write down.
                    Written by the harness every turn.

Everything that changes from one playthrough to the next lives in memories.json
and nowhere else, so a test run resets by deleting it - or, better, by loading a
clean save, which resets it for you (Memory.matchPlayer). Anything derivable
from the save is derived rather than recorded, for exactly that reason: see
starterOf.

Why conditions instead of asking the model "are you done yet?": a model that
grades its own homework declares victory and moves on, and a model with no
sense of progress does the same three things forever. The condition is read
from RAM - you have the parcel or you don't - so progress is a fact, not an
opinion, and the model can be told plainly how many turns it has been stuck.

The condition language is small on purpose. Every key is a plain fact about the
game state, numbers mean "at least", and dicts combine with all/any/not:

    {"badges": 1}                          at least one badge
    {"party": 1}                           at least one Pokemon
    {"level": 12}                          strongest Pokemon is Lv12+
    {"money": 3000}
    {"has": "OAK'S PARCEL"}                anywhere in the bag
    {"lacks": "OAK'S PARCEL"}
    {"species": "IVYSAUR"}                 in the party
    {"knows": "CUT"}                       a party member knows the move
    {"map": "4-3-PalletTown_ProfessorOaksLab"}    by name, or [bank, num]; also a map walked
                                           through since the last check (Navigator.takeEntered)
    {"flag": "rival_route22"}              a named story flag out of the save
    {"flag": "visited_mt_moon"}            a fly-map flag: lasting proof of a visit
    {"flag": "FLAG_GOT_HM01"}              any flag by its decomp name (flag_ids.json), also a
                                           trainer's: "TRAINER_LEADER_BROCK" is set once he is beaten
    {"var": {"VAR_MAP_SCENE_POKEMON_TOWER_6F": 1}}
                                           a game variable by its decomp name (flag_ids.json "vars") is at
                                           least that number: for an event that sets no flag, and a var that
                                           only counts up. Every name in the dict has to hold
    {"ready_for": "brock"}                 the damage calculator says you'd win
    {"dex_caught": 10}                     the Kanto Pokedex counts 10+ caught, as the game's aides do
    {"all": [...]}  {"any": [...]}  {"not": {...}}

Several keys in one dict all have to hold, so {"party": 1, "badges": 1} is an
implicit `all`.

Alongside `done`, an objective may carry:

  skip_if   durable proof that it is already behind you, used when the harness
            works out where an existing save has got to, and in play by an
            objective whose `done` is only a map. See Objective.looksPast for
            why both exist and Objective.isDone for that one kind.
  places    {"hide": [names or categories], "reason": "..."} - destinations to
            keep off the menu while this objective is current, and what to say
            when the player asks for one anyway. See Objective.hides.

  route     [map names, in order] - the maps the way to the goal runs through, each next to the one before.
            The report shows it with the next map from where the player stands. See player_ai._routeBlock.

  foes      [{"trainer": id, "until": condition}] - a trainer met on the way, whose READINESS line shows as the
            party is now (hurt, with the PP it has left) until the condition holds. See player_ai._foeLines.

  reopens   true for a goal the game itself can undo: once finished, it is current again when `done` reads false
            (a loss to the Elite Four clears their room flags and starts the run again from Lorelei).

`detail` is a string, or a list of parts joined with spaces. A part is a
string, or {"text": "...", "until": condition} for a step the save can prove
done: the text shows until the condition holds. "after": condition shows a part only once the
condition holds (a step the text could not name earlier), and may sit beside "until". See Objective.detailText.

Usage:
    python objectives.py                # what am I on, against the live game?
    python objectives.py list           # the whole walkthrough, with pass/fail
    python objectives.py check <id>     # test one objective's condition

    from objectives import ObjectiveBook, Memory
    book, memory = ObjectiveBook.load(), Memory.load()
    finished = book.sync(state, memory, turn=12, trainerReady=fn)
"""

from __future__ import annotations

import copy
import difflib
import functools
import json
import struct
import sys
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

import game
import notes as notebook
import rommaps
from notes import squash as _squash

HERE = Path(__file__).resolve().parent
OBJECTIVES_FILE = HERE / "objectives.json"
FLAG_IDS_FILE = HERE / "flag_ids.json"
MEMORIES_FILE = HERE / "memories.json"
# gSaveBlock1Ptr, and pokefirered's SaveBlock1.vars (include/global.h) with the id of its first var.
SAVE_BLOCK1_PTR, VARS_AT, VARS_START, VARS_COUNT = 0x03005008, 0x1000, 0x4000, 0x100

# Bag item names come out of the ROM's own character set, where the accented
# characters have no ASCII equivalent - POKe BALL arrives as "POK? BALL". Names
# are matched on letters and digits only, and then fuzzily, so objectives can be
# written the way a person would spell them.
ITEM_MATCH_RATIO = 0.82

# Notes are the model's own working memory; keeping every one would eventually
# fill the prompt with a year of trivia.
MAX_NOTES = 40

# Memory.recordFail: a failed walk command per map. Age and cap decided 2026-10-27 (user).
FAIL_TURNS = 100   # turns after its last failure that a record holds
FAIL_CAP = 8       # records per map, the oldest dropped
FAIL_WHY = 120     # characters of the result kept

# The three starter lines, whole. Your rival builds every one of his teams
# around the starter that beats yours, so which one you took is a fact the
# roster has to branch on - see Roster.team's `variant` in battle/matchup.py.
# Full evolution lines because "which did I pick" still has to be answerable
# at Lv36, when the answer in the party is called VENUSAUR.
STARTER_LINES = {
    "BULBASAUR": "bulbasaur", "IVYSAUR": "bulbasaur", "VENUSAUR": "bulbasaur",
    "CHARMANDER": "charmander", "CHARMELEON": "charmander",
    "CHARIZARD": "charmander",
    "SQUIRTLE": "squirtle", "WARTORTLE": "squirtle", "BLASTOISE": "squirtle",
}


def starterOf(party: list) -> str:
    """Which starter this party says you chose, or "" if it can't tell.

    Derived from the party rather than written down when you pick it, because
    the moment of choosing is exactly the thing the harness may not have been
    watching. memories.json gets rebuilt from a mid-playthrough save
    (ObjectiveBook.sync's fast-forward) and wiped whenever the trainer id
    changes (Memory.matchPlayer), and a recorded-at-the-time answer would be
    permanently blank down both of those paths - including the one you walk
    every time you delete memories.json to restart a test.

    Party order decides ties, which costs nothing in practice: you cannot hold
    two starter lines until long after the rival's teams stop being a guess.
    """
    for pokemon in party or []:
        line = STARTER_LINES.get(str(pokemon.get("species") or "").strip().upper())
        if line:
            return line
    return ""


def _itemsMatch(wanted: str, owned: str) -> bool:
    a, b = _squash(wanted), _squash(owned)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= ITEM_MATCH_RATIO


# --------------------------------------------------------------------------
# Story flags by name
# --------------------------------------------------------------------------


@functools.cache
def _flagTable() -> dict:
    return json.loads(FLAG_IDS_FILE.read_text())


def flagIds(name: str) -> list[int] | None:
    """The flag ids behind a name, or None when the name is not one.

    A name is a decomp name (FLAG_GOT_HM01, or a trainer's: TRAINER_LEADER_BROCK) with one id, or
    one of the short names game.NAMED_FLAGS has, with the ids any one of which counts.
    Reads flag_ids.json only, so it needs no running game. Rebuilt by flag_ids.py.
    """
    table = _flagTable()
    if name in table["short"]:
        return list(table["short"][name])
    if name in table["flags"]:
        return [table["flags"][name]]
    return None


def varId(name: str) -> int | None:
    """The var id behind a decomp name (VAR_MAP_SCENE_POKEMON_TOWER_6F), or None when the name is not one."""
    return _flagTable()["vars"].get(name)


def readSetFlags(client) -> set[int]:
    """Every flag id set in the game behind client, 0x000-0x8FF: story, trainer and system flags."""
    return set(game.flags(client))


def readVars(client) -> dict[int, int]:
    """Every saved var by id, 0x4000-0x40FF: the u16 vars[] of SaveBlock1, which moves between saves."""
    (block1,) = struct.unpack("<I", bytes(client.read_range(SAVE_BLOCK1_PTR, 4)))
    raw = bytes(client.read_range(block1 + VARS_AT, 2 * VARS_COUNT))
    return {VARS_START + i: v for i, (v,) in enumerate(struct.iter_unpack("<H", raw))}


def _noSetFlags():
    raise RuntimeError("the caller gave no set flags")


def _noVars():
    raise RuntimeError("the caller gave no vars")


@functools.cache
def _moveBook():
    """The ROM's move names, to catch a misspelled `knows`. None without the dump: the condition still evaluates."""
    try:
        from move_learn import LearnError, MoveBook
    except ImportError:
        return None
    try:
        return MoveBook.load()
    except LearnError:
        return None


# --------------------------------------------------------------------------
# Evaluation context
# --------------------------------------------------------------------------


class Context:
    """Everything a condition is allowed to look at."""

    def __init__(self, state: dict, trainerReady=None, setFlags=None, passed=(), setVars=None, dexCaught=None):
        """setFlags: the set flag ids, or a function that reads them, called the first time a name needs it.
        Without it the state's own "set_flags" list, and without that a flag name the state lacks reads false and says so.
        setVars: var id -> value, or a function that reads them, called the first time a var name needs it. Without it
        the state's own "vars" dict, and without that a var condition reads false and says so.
        passed: names of maps walked through since the last check, which a map condition counts as well as this one.
        dexCaught: the Kanto caught count, or a function that reads it. Without it a dex_caught condition reads false."""
        self.state = state or {}
        self.passed = tuple(passed)
        self.player = self.state.get("player", {}) or {}
        self.party = self.state.get("party", []) or []
        self.flags = self.state.get("flags", {}) or {}
        self._trainerReady = trainerReady
        self._setFlags: Any = setFlags if setFlags is not None else self.state.get("set_flags", _noSetFlags)
        self._vars: Any = setVars if setVars is not None else self.state.get("vars", _noVars)
        self._dexCaught = dexCaught

    def _setIds(self) -> set | None:
        """The set flag ids, read once per context. None when the game can't be read."""
        if callable(self._setFlags):
            try:
                self._setFlags = self._setFlags()
            except (RuntimeError, OSError) as exc:  # MGBAError is a RuntimeError
                print(f"objectives: could not read the game's flags ({exc}) - "
                      f"a condition on a flag name the state does not carry reads false.")
                self._setFlags = None
        return None if self._setFlags is None else {int(i) for i in self._setFlags}

    def _varValues(self) -> dict | None:
        """The vars by id, read once per context. None when the game can't be read."""
        if callable(self._vars):
            try:
                self._vars = self._vars()
            except (RuntimeError, OSError) as exc:  # MGBAError is a RuntimeError
                print(f"objectives: could not read the game's vars ({exc}) - a var condition reads false.")
                self._vars = None
        return None if self._vars is None else {int(i): int(v) for i, v in self._vars.items()}

    @property
    def dexCaught(self) -> int:
        """The Kanto caught count, read once per context. 0 when the game can't be read."""
        if callable(self._dexCaught):
            try:
                self._dexCaught = self._dexCaught()
            except (RuntimeError, OSError) as exc:  # MGBAError is a RuntimeError
                print(f"objectives: could not read the Pokedex ({exc}) - a dex_caught condition reads false.")
                self._dexCaught = None
        return self._dexCaught if isinstance(self._dexCaught, int) else 0

    @staticmethod
    def _mapIds() -> dict:
        """mapName -> (bank, num), from the ROM's map list, so objectives can name maps."""
        return {name: bankNum for bankNum, name in rommaps.need().names.items()}

    # ---- facts ------------------------------------------------------------

    @property
    def badges(self) -> int:
        return int(self.player.get("badges") or 0)

    @property
    def money(self) -> int:
        return int(self.player.get("money") or 0)

    @property
    def mapId(self) -> tuple:
        return (self.player.get("map_bank"), self.player.get("map_number"))

    def _beenOn(self, bankNum: tuple) -> bool:
        if self.mapId == bankNum:
            return True
        mapIds = self._mapIds() if self.passed else {}
        return any(mapIds.get(name) == bankNum for name in self.passed)

    @property
    def partyLevel(self) -> int:
        return max((int(p.get("level") or 0) for p in self.party), default=0)

    def hasItem(self, name: str) -> bool:
        for items in (self.state.get("bag") or {}).values():
            for item in items or []:
                if _itemsMatch(name, item.get("name", "")):
                    return True
        return False

    def knowsMove(self, name: str) -> bool:
        book = _moveBook()
        if book is not None and book.move(name) is None:
            print(f"objectives: no move called {name!r} in the ROM - that condition can never be true.")
            return False
        return any(_squash(name) == _squash(m.get("name")) for p in self.party for m in p.get("moves") or [])

    def hasSpecies(self, name: str) -> bool:
        return any(_squash(name) in (_squash(p.get("species")),
                                     _squash(p.get("nickname")))
                   for p in self.party)

    def onMap(self, target) -> bool:
        """target: a map name, a [bank, num] pair, or a list of either."""
        if isinstance(target, str):
            mapIds = self._mapIds()
            bankNum = mapIds.get(target)
            if bankNum is None:
                # Unknown name: try a loose match so a slightly-off spelling in
                # objectives.json fails loudly rather than silently never firing.
                close = difflib.get_close_matches(target, list(mapIds),
                                                  n=1, cutoff=0.75)
                if not close:
                    print(f"objectives: no map called {target!r} in the ROM "
                          f"- that condition can never be true.")
                    return False
                bankNum = mapIds[close[0]]
            return self._beenOn(bankNum)
        if (isinstance(target, (list, tuple)) and len(target) == 2
                and all(isinstance(v, int) for v in target)):
            return self._beenOn(tuple(target))
        if isinstance(target, (list, tuple)):
            return any(self.onMap(t) for t in target)
        return False

    def flagSet(self, name: str) -> bool:
        """A story flag by name: a short name (game.NAMED_FLAGS) or a decomp name (flag_ids.json).

        This is the only way to ask about an event that leaves no other trace:
        an optional trainer you have already beaten is not visible in the party,
        the bag or the map, but the game sets a bit for it and never clears it.

        A short name the state carries is the game's own answer. Every other name is
        looked up in flag_ids.json and read against the set flags.

        An unknown name reads false and says so, because the alternative is an
        objective that quietly can never complete.
        """
        if name in self.flags:
            return bool(self.flags[name])
        ids = flagIds(name)
        if ids is None:
            print(f"objectives: no flag called {name!r}: it is no short name in the game state "
                  f"({', '.join(sorted(self.flags)) or 'none'}) and no FLAG_ or TRAINER_ name in "
                  f"{FLAG_IDS_FILE.name} - that condition can never be true.")
            return False
        setIds = self._setIds()
        return setIds is not None and any(i in setIds for i in ids)

    def varsAtLeast(self, wanted) -> bool:
        """wanted: {decomp name: number}. Every var is at least its number. An unknown name reads false and says so."""
        if not isinstance(wanted, dict) or not wanted:
            print(f"objectives: a var condition is {{name: number}}, got {wanted!r} - that condition can never be true.")
            return False
        ids = {name: varId(name) for name in wanted}
        unknown = [name for name, i in ids.items() if i is None]
        if unknown:
            print(f"objectives: no var called {unknown[0]!r} in {FLAG_IDS_FILE.name} - that condition can never be true.")
            return False
        values = self._varValues()
        return values is not None and all(values.get(ids[name], 0) >= int(number) for name, number in wanted.items())

    def readyFor(self, trainerId: str) -> bool:
        if self._trainerReady is None:
            return False
        return bool(self._trainerReady(trainerId))


# --------------------------------------------------------------------------
# Conditions
# --------------------------------------------------------------------------


def mapKey(mapName: str) -> str:
    """"bank-number" of a planner map name (bank-number-Name)."""
    return "-".join(mapName.split("-", 2)[:2])


def _asList(value):
    return value if isinstance(value, list) else [value]


def isSatisfied(condition, ctx: Context) -> bool:
    """Evaluate a condition dict. An empty/absent condition is never satisfied.

    Never-satisfied is the safe default: an objective with no condition is one
    a person forgot to finish writing, and stalling on it is far easier to
    notice than silently skipping it.
    """
    if not condition:
        return False
    if not isinstance(condition, dict):
        print(f"objectives: condition must be an object, got {condition!r}")
        return False

    checks = []
    for key, value in condition.items():
        if key == "all":
            checks.append(all(isSatisfied(c, ctx) for c in _asList(value)))
        elif key == "any":
            checks.append(any(isSatisfied(c, ctx) for c in _asList(value)))
        elif key == "not":
            checks.append(not isSatisfied(value, ctx))
        elif key == "badges":
            checks.append(ctx.badges >= int(value))
        elif key == "party":
            checks.append(len(ctx.party) >= int(value))
        elif key == "level":
            checks.append(ctx.partyLevel >= int(value))
        elif key == "money":
            checks.append(ctx.money >= int(value))
        elif key == "has":
            checks.append(all(ctx.hasItem(v) for v in _asList(value)))
        elif key == "lacks":
            checks.append(not any(ctx.hasItem(v) for v in _asList(value)))
        elif key == "species":
            checks.append(any(ctx.hasSpecies(v) for v in _asList(value)))
        elif key == "knows":
            checks.append(all(ctx.knowsMove(v) for v in _asList(value)))
        elif key == "map":
            checks.append(ctx.onMap(value))
        elif key == "flag":
            checks.append(all(ctx.flagSet(v) for v in _asList(value)))
        elif key == "var":
            checks.append(ctx.varsAtLeast(value))
        elif key == "ready_for":
            checks.append(ctx.readyFor(value))
        elif key == "dex_caught":
            checks.append(ctx.dexCaught >= int(value))
        else:
            print(f"objectives: unknown condition {key!r} - treating as unmet.")
            checks.append(False)
    return all(checks)


def _flagWords(name: str) -> str:
    """got ss ticket for FLAG_GOT_SS_TICKET or got_ss_ticket, beat leader misty for TRAINER_LEADER_MISTY."""
    if name.startswith("TRAINER_"):
        name = "beat_" + name.removeprefix("TRAINER_")
    return name.removeprefix("FLAG_").removeprefix("VAR_").replace("_", " ").lower()


def describeCondition(condition) -> str:
    """Plain English for a condition, for the prompt and the console."""
    if not condition or not isinstance(condition, dict):
        return "(no completion condition set)"

    parts = []
    for key, value in condition.items():
        if key == "all":
            parts.append(" and ".join(describeCondition(c) for c in _asList(value)))
        elif key == "any":
            parts.append(" or ".join(describeCondition(c) for c in _asList(value)))
        elif key == "not":
            parts.append(f"not ({describeCondition(value)})")
        elif key == "badges":
            parts.append(f"you have {value}+ gym badge(s)")
        elif key == "party":
            parts.append(f"you have {value}+ Pokemon")
        elif key == "level":
            parts.append(f"your strongest Pokemon is Lv{value}+")
        elif key == "money":
            parts.append(f"you have ${value}+")
        elif key == "has":
            parts.append("you are carrying " + " and ".join(_asList(value)))
        elif key == "lacks":
            parts.append("you are no longer carrying " + " or ".join(_asList(value)))
        elif key == "species":
            parts.append("your party includes " + " or ".join(_asList(value)))
        elif key == "knows":
            parts.append("a Pokemon in your party knows " + " and ".join(_asList(value)))
        elif key == "map":
            names = [v if isinstance(v, str) else str(v) for v in _asList(value)]
            parts.append("you are on " + " or ".join(names))
        elif key == "flag":
            parts.append("the game has recorded " + " and ".join(_flagWords(str(v)) for v in _asList(value)))
        elif key == "var" and isinstance(value, dict):
            parts.append(" and ".join(f"the game's {_flagWords(name)} is {number}+" for name, number in value.items()))
        elif key == "ready_for":
            parts.append(f"the damage calculator says you can beat {value}")
        elif key == "dex_caught":
            parts.append(f"your Pokedex counts {value}+ kinds caught")
        else:
            parts.append(f"{key}={value}")
    return "; ".join(parts)


# --------------------------------------------------------------------------
# Objectives
# --------------------------------------------------------------------------


@dataclass
class Objective:
    id: str
    title: str
    detail: str | list = ""
    hint: str = ""
    trainer: str = ""            # readiness report to show while this is current
    foes: list = dc_field(default_factory=list)   # trainers met on the way: {"trainer": id, "until": condition}
    done: dict = dc_field(default_factory=dict)
    skipIf: dict = dc_field(default_factory=dict)
    completion: str = ""         # human wording; falls back to describeCondition
    places: dict = dc_field(default_factory=dict)   # {"hide": [...], "reason": ""}
    route: list = dc_field(default_factory=list)    # friendly map names, each adjacent to the one before
    reopens: bool = False

    @classmethod
    def fromDict(cls, raw: dict, position: int) -> Objective:
        return cls(
            id=raw.get("id") or f"objective-{position + 1}",
            title=raw.get("title") or raw.get("id") or f"Objective {position + 1}",
            detail=raw.get("detail", ""),
            hint=raw.get("hint", ""),
            trainer=raw.get("trainer", ""),
            foes=raw.get("foes") or [],
            done=raw.get("done") or {},
            skipIf=raw.get("skip_if") or {},
            completion=raw.get("completion", ""),
            places=raw.get("places") or {},
            route=raw.get("route") or [],
            reopens=bool(raw.get("reopens")),
        )

    # ---- destination filtering -------------------------------------------
    #
    # The list of places the player can walk to is the strongest suggestion in
    # the whole prompt - a model picks something that is on the menu long
    # before it follows prose telling it not to. At the start of the game the
    # menu offers "Professor Oak" (an NPC pinned to his lab) while Oak himself
    # is standing on Route 1 waiting for you, and the player walks to the lab
    # forever. Prose cannot beat a menu entry, so the objective takes the entry
    # off the menu instead, and says why when the player asks for it anyway.

    @property
    def hidden(self) -> list:
        return list(self.places.get("hide") or [])

    @property
    def hiddenReason(self) -> str:
        return self.places.get("reason", "")

    def hides(self, name: str, category: str = "") -> bool:
        target, cat = _squash(name), _squash(category)
        for pattern in self.hidden:
            key = _squash(pattern)
            if not key:
                continue
            # Names match loosely ("Oaks Lab" is part of a map's full name);
            # categories must match exactly, so hiding "item" can't also swallow
            # an NPC whose name happens to contain it.
            if key == target or key in target or key == cat:
                return True
        return False

    def detailText(self, ctx: Context | None) -> str:
        """The detail without the steps the save shows done: a small model trusts this text
        over the screen, and searched Vermilion Gym's trash cans for hundreds of turns
        after the door opened. Never synced (no ctx), every part shows."""
        if isinstance(self.detail, str):
            return self.detail
        parts = []
        for part in self.detail:
            if isinstance(part, str):
                parts.append(part)
            elif ctx is None or (
                    (not part.get("after") or isSatisfied(part["after"], ctx))
                    and not isSatisfied(part.get("until"), ctx)):
                parts.append(part.get("text", ""))
        return " ".join(p for p in parts if p)

    def completionText(self) -> str:
        return self.completion or describeCondition(self.done)

    def isDone(self, ctx: Context) -> bool:
        """A `done` that is only a map also ends on skip_if: that place reached before the objective came up would
        send the player back. Any other skip_if may hold with the goal still wanted (beat-misty's S.S. Ticket)."""
        return isSatisfied(self.done, ctx) or (set(self.done) == {"map"} and isSatisfied(self.skipIf, ctx))

    def looksPast(self, ctx: Context) -> bool:
        """Done, or evidently long since done - the test when catching up.

        Plenty of good completion conditions are transient: "you are standing in
        Oak's lab" is exactly right when you're walking there and false again an
        hour later. `skip_if` is the durable proof that the objective is behind
        you (you own a Pokemon, you have the Town Map). During play isDone alone
        decides, and it reads skip_if only for a `done` that is only a map.
        """
        return self.isDone(ctx) or isSatisfied(self.skipIf, ctx)


@dataclass
class ObjectiveBook:
    path: Path = OBJECTIVES_FILE
    objectives: list = dc_field(default_factory=list)
    # The game state the last sync read, so the render drops the same steps.
    ctx: Context | None = None

    @classmethod
    def load(cls, path: Path = OBJECTIVES_FILE) -> ObjectiveBook:
        if not path.exists():
            print(f"objectives: no {path.name} - the player will run without a "
                  f"walkthrough.")
            return cls(path=path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            print(f"objectives: {path.name} is not valid JSON ({exc}).")
            return cls(path=path)
        entries = raw.get("objectives", raw) if isinstance(raw, dict) else raw
        return cls(path=path,
                   objectives=[Objective.fromDict(e, i)
                               for i, e in enumerate(entries)])

    def __len__(self):
        return len(self.objectives)

    def at(self, index: int):
        if 0 <= index < len(self.objectives):
            return self.objectives[index]
        return None

    def indexOf(self, objectiveId: str):
        for i, obj in enumerate(self.objectives):
            if obj.id == objectiveId:
                return i
        return None

    def current(self, memory: Memory):
        return self.at(memory.index)

    def sync(self, state: dict, memory: Memory, turn: int = 0,
             trainerReady=None, announce: bool = True, setFlags=None, passed=(), setVars=None, dexCaught=None) -> list:
        """Advance past every objective whose condition is now met.

        Returns the objectives finished by this call. Only the *current* one is
        ever tested, so a condition that happens to read true early (you walked
        through Oak's lab before you were sent there) can't skip the queue - the
        one exception is a fresh memories.json, which fast-forwards from the
        start so that pointing the harness at a save mid-playthrough lands on
        the right objective instead of the first one.
        passed: maps walked through since the last sync (Context). setFlags, setVars and dexCaught are read lazily there.
        """
        ctx = self.ctx = Context(state, trainerReady=trainerReady, setFlags=setFlags, passed=passed, setVars=setVars,
                                 dexCaught=dexCaught)
        memory.matchPlayer(state, announce=announce)
        memory.learnStarter(state, announce=announce)
        catchingUp = memory.isFresh
        self._reopen(memory, ctx)
        done = {e.get("id") for e in memory.data.get("completed", [])}
        anchor = self._realign(memory, done) if done and not catchingUp else 0

        finished = []
        while True:
            objective = self.current(memory)
            if objective is None:
                break
            if objective.id in done:
                memory.index += 1
                continue
            # Behind the anchor sits only an entry objectives.json gained behind the player: caught up like a load.
            # A `reopens` goal the game itself undid stays behind you once skip_if holds: game clear wipes the League flags.
            reached = (objective.looksPast(ctx) if catchingUp or memory.index < anchor or objective.reopens
                       else objective.isDone(ctx))
            if not reached:
                break
            finished.append(objective)
            memory.complete(objective, turn)
            if announce:
                print(f"OBJECTIVE {'ALREADY DONE' if catchingUp else 'COMPLETE'}"
                      f": {objective.title}")
            memory.index += 1

        nxt = self.current(memory)
        # A finished walkthrough that gets new entries changes the id with nothing finished.
        if finished or memory.data.get("objective_id") != (nxt.id if nxt else None):
            memory.data["objective_started_turn"] = turn
        memory.data["objective_id"] = nxt.id if nxt else None
        memory.data["objective_title"] = nxt.title if nxt else "walkthrough finished"
        return finished

    def _reopen(self, memory: Memory, ctx: Context) -> None:
        """Drop each finished `reopens` objective whose `done` reads false again, so _realign makes it current.

        Not when the flags can't be read: every flag condition reads false then, and that is no undo."""
        finished = {e.get("id") for e in memory.data.get("completed", [])}
        reopening = [o for o in self.objectives if o.reopens and o.id in finished]
        if not reopening or ctx._setIds() is None:
            return
        undone = {o.id for o in reopening if not o.looksPast(ctx)}
        memory.data["completed"] = [e for e in memory.data.get("completed", []) if e.get("id") not in undone]

    def _realign(self, memory: Memory, done: set) -> int:
        """Put the index on the first entry not done, from ids: an edit to objectives.json shifts every index after it.

        Returns the anchor, where play had got to: the remembered objective, else just past the last one completed."""
        anchor = self.indexOf(memory.data.get("objective_id") or "")
        if anchor is None:
            past = [i for i, o in enumerate(self.objectives) if o.id in done]
            anchor = past[-1] + 1 if past else memory.index
        memory.index = next((i for i in range(anchor) if self.objectives[i].id not in done), anchor)
        return anchor


# --------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------


def after(item, savedAt: datetime):
    """(strictly later than savedAt, the parsed entry) for a note or a loss; no parseable time is not later."""
    try:
        entry = json.loads(item) if isinstance(item, str) else item
        return datetime.fromisoformat(entry["time"]) > savedAt, entry
    except (ValueError, TypeError, KeyError):
        return False, None


@dataclass
class Memory:
    """memories.json - the harness's writable half of the pair."""

    path: Path = MEMORIES_FILE
    data: dict = dc_field(default_factory=dict)
    # Where a note written now is written (notes.where), set by PlayerAI.observe each turn.
    place: dict = dc_field(default_factory=dict)

    DEFAULTS: ClassVar[dict] = {
        "trainer_id": None, "player": None, "starter": None,
        "objective_index": 0, "objective_id": None, "objective_title": None,
        "objective_started_turn": 0,
        # pursuit.Pursuit: the walking goal (a hunt, a walk to somewhere) the
        # player is part-way through, so it survives a restart the way the turn
        # counter does. Listed here so switching saves drops it with everything
        # else - somebody else's half-finished Pidgey hunt is worse than none.
        "pursuit": None,
        # heal.PPWatcher: the highest PP ever seen for each move, which is
        # the only maximum the harness gets. Here for the same reason as the
        # pursuit - a restart shouldn't unlearn it - and dropped with everything
        # else on a new save, where another trainer's move list means nothing.
        "pp_seen": {},
        "completed": [], "notes": [], "updated": None,
        "met_wild": {},
        # Bookkeeping other modules used to add on first write. Here so the file's
        # every key has one default, and a load never depends on who wrote first.
        "visited": [], "arrived": {}, "talked": {}, "losses": {},
        "turns_played": 0, "last_action": None, "last_heal": None,
        "fight_start": None, "failed": {},
    }

    # Every key above and what a Load does with it: identity keeps, rebuild is
    # cleared and resynced from the game, keep survives, reset is dropped, cut
    # keeps entries up to the save, set comes from the load path. Runner.loaded.
    SCHEMA: ClassVar[dict[str, str]] = {
        "trainer_id": "identity", "player": "identity",
        "objective_index": "rebuild", "objective_id": "rebuild", "objective_title": "rebuild",
        "objective_started_turn": "rebuild", "completed": "rebuild", "starter": "rebuild",
        "pp_seen": "keep", "visited": "keep", "arrived": "keep", "talked": "keep",
        "updated": "keep", "last_action": "keep",
        "pursuit": "reset", "fight_start": "reset", "last_heal": "reset",
        "met_wild": "reset", "failed": "reset",
        "notes": "cut", "losses": "cut",
        "turns_played": "set",
    }

    @classmethod
    def load(cls, path: Path = MEMORIES_FILE) -> Memory:
        data = copy.deepcopy(cls.DEFAULTS)  # dict() would share the default lists
        if path.exists():
            try:
                data.update(json.loads(path.read_text(encoding="utf-8")))
            except ValueError as exc:
                print(f"objectives: {path.name} is unreadable ({exc}); "
                      f"starting a fresh memory.")
        else:
            data["fresh"] = True
        seen = set()  # a memories.json written before complete() refused a repeat
        data["completed"] = [e for e in data["completed"] if not (e.get("id") in seen or seen.add(e.get("id")))]
        memory = cls(path=path, data=data)
        notes = memory.data.get("notes") or []
        if isinstance(notes, list) and any(isinstance(n, dict) and not n.get("id") for n in notes):
            for n in notes:
                if isinstance(n, dict) and not n.get("id"):
                    n["id"] = notebook.newId()
            if path.exists():  # persist the ids so the next load keeps them
                memory.save()
        return memory

    def resetForLoad(self, savedAt: datetime | None, turn: int) -> list[str]:
        """Apply SCHEMA to a Load: clear what the game puts back, cut entries after the save, set the turn.

        savedAt None (an unreadable state file) skips the cuts. Returns what they dropped, for the load line.
        Rebuild keys stay for Runner.rebuildProgress, which reads the objective's turn before it clears them."""
        done = []
        cutters = {"notes": self.cutNotes, "losses": self.cutLosses}
        for key, lifetime in self.SCHEMA.items():
            if lifetime == "reset":
                self.data.pop(key, None)
            elif lifetime == "cut" and savedAt is not None:
                done.append(cutters[key](savedAt))
            elif lifetime == "set":
                self.data[key] = turn
        return done

    def cutNotes(self, savedAt: datetime) -> str:
        notes = self.data.get("notes") or []
        # A person's notes are kept whatever their time: the model cannot undo them by loading.
        keep = [n for n in notes if n.get("by") == "user" or not after(n, savedAt)[0]]
        dropped = len(notes) - len(keep)
        self.data["notes"] = keep
        return f"{dropped} later notes dropped"

    def cutLosses(self, savedAt: datetime) -> str:
        """Drop the trainers whose last loss was after the save: the loaded game never had it.

        An entry that also counts a loss from before the save goes whole, since its older losses are not kept apart."""
        losses = self.data.get("losses") or {}
        later = [name for name, e in losses.items() if after(e, savedAt)[0]]
        for name in later:
            del losses[name]
        return f"{len(later)} later losses dropped"

    # ---- accessors --------------------------------------------------------

    @property
    def index(self) -> int:
        return int(self.data.get("objective_index") or 0)

    @index.setter
    def index(self, value: int):
        self.data["objective_index"] = int(value)

    @property
    def isFresh(self) -> bool:
        return bool(self.data.get("fresh"))

    @property
    def starter(self) -> str:
        """'bulbasaur' | 'charmander' | 'squirtle', or "" if not seen yet."""
        return str(self.data.get("starter") or "")

    def turnsOnObjective(self, turn: int) -> int:
        return max(0, turn - int(self.data.get("objective_started_turn") or 0))

    def notes(self, limit: int = 8) -> list:
        return list(self.data.get("notes", []))[-limit:]

    # ---- mutation ---------------------------------------------------------

    def matchPlayer(self, state: dict, announce: bool = True):
        """Start over if this is a different save than the one we remember.

        Trainer ID is the only durable identity a Pokemon save has, and carrying
        one playthrough's progress into another is worse than having none.
        """
        player = state.get("player", {}) or {}
        trainerId = player.get("trainer_id")
        if trainerId is None:
            return
        known = self.data.get("trainer_id")
        if known is not None and known != trainerId:
            if announce:
                print(f"objectives: this is a different save (trainer id "
                      f"{trainerId}, remembered {known}) - resetting progress.")
            self.data = copy.deepcopy(self.DEFAULTS)
            self.data["fresh"] = True
        self.data["trainer_id"] = trainerId
        self.data["player"] = player.get("name")

    def learnStarter(self, state: dict, announce: bool = True):
        """Cache which starter this save took, the first turn it is visible.

        A cache, not a record: it is re-derived whenever it is missing, so a
        deleted memories.json heals itself on the next turn instead of leaving
        the rival's team unresolvable for the rest of the run. Caching it at
        all is what covers the far end of the game, where the starter can be
        boxed, traded or released and the party stops being evidence.
        """
        if self.starter:
            return
        starter = starterOf(state.get("party") or [])
        if not starter:
            return
        self.data["starter"] = starter
        if announce:
            print(f"objectives: this save started with {starter.upper()}.")

    def complete(self, objective: Objective, turn: int):
        # The stored index is a list position: an entry inserted earlier in objectives.json brings a finished one back.
        done = self.data.setdefault("completed", [])
        if any(e.get("id") == objective.id for e in done):
            return
        done.append({
            "id": objective.id, "title": objective.title, "turn": turn,
            "time": datetime.now().isoformat(timespec="seconds"),
        })

    def note(self, text: str, turn: int = 0, by: str = "") -> str:
        """`by` marks a note written for the person; the report never shows it."""
        text = " ".join(str(text).split())
        if not text:
            return ""
        notes = self.data.setdefault("notes", [])
        # Writing the same thing twice is the memory equivalent of a loop.
        for existing in notes:
            if _squash(existing.get("text", "")) == _squash(text):
                existing["turn"] = turn
                existing.setdefault("id", notebook.newId())
                if by:
                    existing["by"] = by
                break
        else:
            entry = {"id": notebook.newId(), "turn": turn, "text": text,
                     "time": datetime.now().isoformat(timespec="seconds")}
            if by:
                entry["by"] = by
            notes.append(entry)
            del notes[:-MAX_NOTES]
        if self.place:
            notebook.stamp(notes, text, self.place)
        self.save()
        return text

    def edit(self, noteId: str, text: str) -> str:
        """Rewrite one note in place, so its time, turn and place stay what they were."""
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("a note needs text")
        notes = self.data.setdefault("notes", [])
        target = next((n for n in notes if n.get("id") == noteId), None)
        if target is None:
            raise ValueError(f'no note with id "{noteId}"')
        if any(n is not target and _squash(n.get("text", "")) == _squash(text) for n in notes):
            raise ValueError(f'another note already says "{text}"')
        target["text"] = text
        del notes[:-MAX_NOTES]
        self.save()
        return text

    def dropId(self, noteId: str) -> bool:
        """Drop one note by id: unlike unnote, it can never catch a neighbour."""
        notes = self.data.get("notes") or []
        keep = [n for n in notes if n.get("id") != noteId]
        if len(keep) == len(notes):
            return False
        self.data["notes"] = keep
        self.save()
        return True

    def forget(self, needle: str) -> int:
        """Drop notes matching `needle` ('all' clears them). Returns how many."""
        notes = self.data.get("notes", [])
        if _squash(needle) in ("all", "everything"):
            count = len(notes)
            self.data["notes"] = []
        else:
            keep = [n for n in notes if _squash(needle) not in _squash(n.get("text", ""))]
            count = len(notes) - len(keep)
            self.data["notes"] = keep
        self.save()
        return count

    def visit(self, mapNames) -> None:
        """Record the maps stood on, by planner name (bank-number-Name), as "bank-number". Kept like "talked" across
        a restart and a Load, dropped with a new save."""
        seen = self.data.setdefault("visited", [])
        new = [k for k in dict.fromkeys(mapKey(n) for n in mapNames) if k not in seen]
        if new:
            seen.extend(new)
            self.save()

    def visited(self) -> set:
        return set(self.data.get("visited", []))

    def arrive(self, arrivals, turn: int = 0) -> None:
        """Count each (planner map name, tile) the player walked onto, for the current objective only: a new
        objective starts at zero. Kept like "visited", across a restart and a Load, dropped with a new save.
        The turn a map was first walked onto on this objective is kept for reviewDue."""
        record = self._arrived()
        for name, tile in arrivals:
            if mapKey(name) not in record["at"]:
                record["new_turn"] = turn
            at = record["at"].setdefault(mapKey(name), {})
            key = f"{tile[0]},{tile[1]}"
            at[key] = at.get(key, 0) + 1
        if arrivals:
            self.save()

    def reviewDue(self, turn: int, every: int) -> int:
        """Turns on this objective since a map was first walked onto, or since the last review, or since the
        objective began, once that reaches `every` (0: never due), and the review is marked taken. Else 0."""
        if every <= 0:
            return 0
        record = self._arrived()
        since = turn - max(int(self.data.get("objective_started_turn") or 0), record.get("new_turn", 0),
                           record.get("review_turn", 0))
        if since < every:
            return 0
        record["review_turn"] = turn
        self.save()
        return since

    def arrivals(self, key: str) -> dict:
        """{(col, row): times} the current objective arrived on the map "bank-number" (mapKey)."""
        record = self.data.get("arrived") or {}
        if record.get("objective") != self.data.get("objective_id"):
            return {}
        return {tuple(map(int, k.split(","))): n for k, n in record["at"].get(key, {}).items()}

    def _arrived(self) -> dict:
        record = self.data.get("arrived")
        if not record or record.get("objective") != self.data.get("objective_id"):
            record = self.data["arrived"] = {"objective": self.data.get("objective_id"), "at": {}}
        return record

    def failedMove(self, where: str, command: str, turn: int) -> dict | None:
        """The failure record of `command` started on map `where` ("bank-number"), unless FAIL_TURNS old:
        a person moves, a boulder is pushed, so an old failure may not hold."""
        entry = self.data.get("failed", {}).get(where, {}).get(command)
        return entry if entry and turn - entry["turn"] < FAIL_TURNS else None

    def recordFail(self, where: str, command: str, turn: int, why: str) -> dict:
        """Count one more failure. Kept across a restart. Runner.loaded drops the lot, as a Load puts the world back."""
        moves = self.data.setdefault("failed", {}).setdefault(where, {})
        old = self.failedMove(where, command, turn)
        moves[command] = entry = {"n": (old["n"] if old else 0) + 1, "turn": turn, "why": why[:FAIL_WHY]}
        for stale in sorted(moves, key=lambda c: moves[c]["turn"])[:-FAIL_CAP]:
            del moves[stale]
        self.save()
        return entry

    def clearFail(self, where: str, command: str) -> None:
        if self.data.get("failed", {}).get(where, {}).pop(command, None) is not None:
            self.save()

    def save(self):
        self.data["updated"] = datetime.now().isoformat(timespec="seconds")
        self.data.pop("fresh", None)
        # Write-then-rename: a Ctrl-C during the write shouldn't leave the only
        # record of an hour of play as half a JSON file.
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.path)


# --------------------------------------------------------------------------
# Rendering for the prompt
# --------------------------------------------------------------------------


def renderObjective(book: ObjectiveBook, memory: Memory, turn: int,
                    readiness: str = "", noteLimit: int = 6) -> str:
    """The objective block the model sees every turn."""
    objective = book.current(memory)
    lines = []
    if objective is None:
        lines.append("OBJECTIVE: the walkthrough is finished - keep playing and "
                     "explore.")
    else:
        position = f"{memory.index + 1} of {len(book)}"
        lines.append(f"YOUR OBJECTIVE ({position}): {objective.title}")
        detail = objective.detailText(book.ctx)
        if detail:
            lines.append(f"  {detail}")
        if objective.hint:
            lines.append(f"  Hint: {objective.hint}")
        lines.append(f"  This is done when: {objective.completionText()}")
        nxt = book.at(memory.index + 1)
        if nxt:
            lines.append(f"  After this: {nxt.title}")

    if readiness:
        lines.append(f"  {readiness}")

    done = memory.data.get("completed", [])
    if done:
        recent = ", ".join(e["title"] for e in done[-3:])
        lines.append(f"  Already finished: {recent}")

    notes = notebook.block(memory, turn, noteLimit)
    if notes:
        lines.append(notes)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _liveState(host="127.0.0.1", port=54321):
    """The game state, with every set flag id under "set_flags" and the saved vars under "vars", for names the state does not carry."""
    maps = rommaps.load()
    sys.path.insert(0, str(HERE / "mGBA"))
    from mgba_client import MGBAClient
    with MGBAClient(host=host, port=port) as client:
        return {**game.state(client, rom=maps.rom if maps is not None else b""),
                "set_flags": sorted(readSetFlags(client)), "vars": readVars(client)}


def _trainerReadyFn():
    """Wire up the damage calculator so `ready_for` conditions can be tested."""
    sys.path.insert(0, str(HERE / "battle"))
    try:
        from damage_calc import GameData
        from matchup import Roster, assess
    except ImportError as exc:
        print(f"objectives: battle tools unavailable ({exc}); "
              f"`ready_for` will read false.")
        return None

    data, roster = GameData.load(), Roster.load()

    def ready(state, trainerId):
        # The variant is derived here rather than read off Memory because this
        # closure is built before the memory is loaded, and the party it needs
        # is already in hand either way.
        party = state.get("party") or []
        starter = starterOf(party)
        team = roster.team(trainerId, variant=starter)
        if not team:
            hint = f" --starter {starter}" if starter and roster.varies(trainerId) else ""
            print(f"objectives: no team recorded for {trainerId!r} - record it "
                  f"with `python battle/matchup.py capture {trainerId}{hint}`.")
            return False
        return assess(data, party, team, alone=roster.alone(trainerId))["verdict"] == "ready"

    return ready


def main():
    argv = sys.argv[1:]
    command = argv[0] if argv else "status"

    book = ObjectiveBook.load()
    memory = Memory.load()
    state = _liveState()
    readyFn = _trainerReadyFn()
    trainerReady = (lambda tid: readyFn(state, tid)) if readyFn else None
    ctx = Context(state, trainerReady=trainerReady)

    if command == "list":
        print(f"{len(book)} objective(s) in {book.path.name}:")
        for i, obj in enumerate(book.objectives):
            mark = "x" if obj.isDone(ctx) else " "
            here = " <- current" if i == memory.index else ""
            print(f"  [{mark}] {i + 1:>2}. {obj.title}{here}")
            print(f"          done when: {obj.completionText()}")
        return 0

    if command == "check" and len(argv) > 1:
        index = book.indexOf(argv[1])
        objective = book.at(index) if index is not None else None
        if objective is None:
            print(f"No objective with id {argv[1]!r}.")
            return 1
        print(f"{objective.title}\n  done when: {objective.completionText()}\n"
              f"  right now: {'MET' if objective.isDone(ctx) else 'not met'}")
        return 0

    finished = book.sync(state, memory, trainerReady=trainerReady)
    memory.save()
    if finished:
        print(f"Advanced past {len(finished)} completed objective(s).")
    print()
    print(renderObjective(book, memory, turn=0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
