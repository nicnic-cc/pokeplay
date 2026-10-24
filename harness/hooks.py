"""Our changes to player_ai, patched in at startup so vendor/ stays close to upstream.

install(player_ai) checks that every method it touches is still as expected, then patches all of
them; SEAMS stops the runner when upstream drops a seam call. Only harness/run.py and the tests
install it.
"""

import dataclasses
import functools
import inspect
import itertools
import re
import sys
import time

import dialog
import follow
import notes
import npcs
import offmap
import rommaps
import tiles

# Every class.method the patches below read, wrap or replace.
USED = {
    "Navigator": ("__init__", "_boxUp", "_ramPos", "_run", "locate", "_expectedTile", "_occupiedAhead", "_calibrateOffset",
                  "_checkStandingOnWall", "nearby", "_enterWarp", "_settleAfterWarp", "beatenTrainers"),
    "Actions": ("__init__", "_pressEffect", "_worldMark", "_awaitBox", "_menuTap", "name", "_describeRun", "_readChoice", "goto",
                "_requireNoDialog", "_boxEffect"),
    "Observation": ("_party", "_screenCovered", "_namingBlock", "_liveRequestBlock", "_situation",
                    "_dialogBlock"),
    "PlayerAI": ("observe", "_stuckOnDialog", "step", "_perform", "_record", "_objectiveBlock", "_exits"),
    "Brain": ("__init__", "decide", "_chat"),
}
# Seams in the fork: class.method -> the seam it must still call or read.
SEAMS = {"Actions.move": "_blockedText", "Actions.press": "_pressFirst", "Actions._pressEffect": "_boxEffect",
         "Actions.name": "_onNamed", "Observation._line": "_lineCap", "Observation._dialogBlock": "DIALOG_TEXT_CAP",
         "PlayerAI._log": "self._record(", "Navigator._walk": "self.occupied("}  # not "occupied": _walk also calls _occupiedAhead


def _occupied(nav, ram):
    """RAM tiles of the people on screen, where they stand and where they came from."""
    return {t for p in npcs.read(nav.client, ram) for t in (p.tile, p.prev)}


def _names(nav, people, ram, fix) -> dict:
    """What to call each person on screen (npcs.labels), from the planner's object index on this map."""
    shift = (fix["tile"][0] - ram[2], fix["tile"][1] - ram[3]) if fix and ram else None
    pf = nav.pf
    return npcs.labels(people, fix and fix.get("mapName"), shift, pf.objectIndex, pf.objectTrainers,
                       nav.beatenTrainers)


def _blockedBy(nav, direction: str) -> str:
    """What a refused step ran into: an open text box, a person, or what the ROM says the tile is."""
    from navigator import (  # the walk's own words; player_ai put navigator on the path
        BOX_STOP,
        STANDING,
    )
    if nav._boxUp():
        return "stopped: " + BOX_STOP
    ram = nav._ramPos()
    fix = nav.locate()
    if ram and fix and nav._occupiedAhead(ram, direction):
        said = STANDING.format(tile=nav._expectedTile(tuple(fix["tile"]), direction))
        people = npcs.read(nav.client, ram)
        if who := npcs.ahead(people, ram, direction):
            name = _names(nav, people, ram, fix)[who.localId]
            said = (f"{name} is in the way at {who.tile}: check it with A or go around" if npcs.isThing(who)
                    else said.replace("someone", name, 1))
        return "stopped: " + said
    return (ram and tiles.blockedBy(ram, direction)) or "hit something solid"


def _blockedText(self, direction: str) -> str:
    """The seam move calls for the words after a refused step."""
    return _blockedBy(self.nav, direction)


def _namedStuck(result: str, ram) -> str:
    """A navigator run stuck 'blocked Nx heading <Dir>' gains what the tile ahead is, unless it's a plain wall."""
    heading = re.search(r"blocked \d+x heading (\w+)", result)
    said = heading and ram and tiles.blockedBy(ram, heading.group(1))
    return f"{result} - it {said}" if said and said != "hit something solid" else result


OWN_EXITS = 4  # a map with more exits (a town's doors) keeps only its edges on the list


def _ownExits(connections: dict, mapName: str, returnTarget: str) -> set:
    """The maps this map's own exits lead to: all of them, or only its edges when there are more than OWN_EXITS."""
    conns = [c for c in connections.get(mapName, [])
             if c.get("toTile") and c.get("toMap") not in (None, mapName, returnTarget)]
    if len({c["toMap"] for c in conns}) > OWN_EXITS:
        conns = [c for c in conns if c.get("type") == "edge"]
    return {c["toMap"] for c in conns}


def _keepExits(found: list, own: set, category: str, limit: int) -> list:
    """Reorder so the exits to `own` sit in the first `limit` reachable places: nearer people and shops cut
    Route 4 off Route 3's list, and the model never saw the way on. Nothing is dropped."""
    reach = [e for e in found if e["found"]]
    keep = [e for e in reach if e["category"] == category and e["map"] in own]
    rest = [e for e in reach if not any(e is k for k in keep)]
    room = max(limit - len(keep), 0)
    head = sorted(keep + rest[:room], key=lambda e: (e["steps"], e["name"].lower()))
    return head + rest[room:] + [e for e in found if not e["found"]]


def _pressFirst(self, button: str, times: int, before: dict | None) -> str | None:
    """The seam press calls first: the black screen after a blackout (offmap.throughScurry), then a text box
    read page by page (harness/dialog.py)."""
    if (mark := offmap.throughScurry(self, button)) is not None:
        return f"pressed {button}" + self._pressEffect(mark)
    return self.boxes.press(self, button, times, before)


def _frozenWay(entry: dict, aliases: dict) -> str:
    """The direction a walk that went nowhere tried: move's own, a goto's "heading X", else its verb."""
    action = str(entry.get("action", "")).split()
    if len(action) > 1 and action[0].lower() == "move" and action[1].lower() in aliases:
        return aliases[action[1].lower()]
    heading = re.search(r"heading (\w+)", str(entry.get("result", "")))
    return heading.group(1) if heading else (action[0].lower() if action else "")


def _makeStuck(player_ai):
    """Upstream's _stuckOnDialog, except one wall bumped again is not a hidden box, and an A that found
    nothing, a battle or a run that walked steps (train ending where it began) clears it; a stuck run counts
    its bumps as steps, so it does not."""
    stuck, aliases = player_ai.PlayerAI._stuckOnDialog, player_ai.DIR_ALIASES

    def _stuckOnDialog(self, state: dict) -> bool:
        last = self.history[-1] if self.history else {}
        result = str(last.get("result", ""))
        moved = re.search(r"after [1-9]\d* step|walked [1-9]", result) and not re.search(r": stuck after", result)
        if "nothing responded" in result or moved or state.get("in_battle"):
            self._immobileStreak = 0  # a battle is the game answering, not a box the picture missed
        before = self._immobileStreak
        fired = stuck(self, state)
        tried = self.__dict__.setdefault("_frozenTried", set())
        if self._immobileStreak == 0:
            tried.clear()
        elif self._immobileStreak > before:  # only a walk that went nowhere names a way tried
            tried.add(_frozenWay(last, aliases))
        return fired and len(tried) > 1

    return _stuckOnDialog


class _Spy:
    """Stands in for Brain.client: remembers what Ollama said about the last chat, passes the rest through."""

    def __init__(self, client):
        self._client, self.last = client, {}

    def chat(self, *args, **kwargs):
        reply = self._client.chat(*args, **kwargs)
        self.last = {key: reply.get(key) for key in ("done_reason", "prompt_eval_count", "eval_count")}
        return reply

    def __getattr__(self, name):
        return getattr(self._client, name)


def _onNamed(self, state: dict, result: dict) -> None:
    """The seam name calls after the keyboard accepted a name: no later name may repeat it."""
    self.names.add(result["name"])


UNNOTE = ("unnote", "unnote <words from a note>",
          ("Drop a note you wrote that is no longer true, named by words from it, e.g. `unnote the gym door`. "
           "Every note containing those words goes."))


TALK = ("talk", "talk [person]",
        ("Walk up to someone on screen and talk to them, even while they move: `talk` picks the nearest, "
         "`talk <name>` the one named in PEOPLE NEAR YOU, e.g. `talk scientist`."),
        ("speak",), "overworld")


def _onScreenNames(actions):
    """follow.onScreen with this turn's names for each person."""
    obs = actions.observation
    fix = obs.fix if obs is not None else None
    return follow.onScreen(actions.nav, lambda people, ram: _names(actions.nav, people, ram, fix))


def _makeTalk(player_ai):
    """The talk command: walk to the nearest person on screen, or the one named, and press A (harness/follow.py)."""
    def talk(self, args: list) -> str:
        self._requireNoDialog()
        _, near = _onScreenNames(self)
        if not near:
            raise player_ai.ActionError("nobody is on screen to talk to")
        words = " ".join(args)
        if not words:
            person, label, _ = near[0]
        else:
            hit = player_ai._bestMatch(words, [(label, (p, label)) for p, label, _ in near])
            if hit is None:
                raise player_ai.ActionError(f"nobody on screen is called {words!r}; on screen: "
                                            + ", ".join(dict.fromkeys(label for _, label, _ in near)))
            person, label = hit[1]
        self.lastTarget = label
        return follow.talkTo(self, person, label)

    return talk


def _makeGoto(player_ai):
    """goto to someone on screen follows them where they stand now; anywhere else is upstream's goto."""
    goto = player_ai.Actions.goto

    @functools.wraps(goto)
    def _goto(self, args: list) -> str:
        words = " ".join(args)
        if words:
            self._requireNoDialog()
            _, near = _onScreenNames(self)
            # near-exact only: a place's name must never walk to a person
            hit = player_ai._bestMatch(words, [(label, (p, label)) for p, label, _ in near], cutoff=0.9)
            if hit is not None:
                self.lastTarget = hit[1][1]
                return follow.talkTo(self, *hit[1])
        return goto(self, args)

    return _goto


def _makeUnnote(player_ai):
    """The unnote command: drop the model's notes that contain its words (harness/notes.py)."""
    def unnote(self, args: list) -> str:
        if self.memory is None:
            raise player_ai.ActionError("memory is disabled for this run")
        try:
            return notes.drop(self.memory, " ".join(args))
        except ValueError as exc:
            raise player_ai.ActionError(str(exc)) from exc

    return unnote


def _planOnRom(player_ai, maps):
    """Plan, track and cross warps on the ROM's map data (harness/rommaps.py): every map, in RAM tiles,
    so no offset is ever measured. Hand-made maps were a row off at Pewter's seam to Route 3."""
    navigator = sys.modules[player_ai.Navigator.__module__]
    Pathfinder, LocationTracker, Navigator = navigator.Pathfinder, navigator.LocationTracker, player_ai.Navigator

    def _loadTileData(self, tileDataDir):
        self.tileData = maps.tileData

    def _loadConnections(self, connectionDataDir):
        self.connections, self.landmarks, self.instances = maps.connections, {}, {}

    Pathfinder._loadTileData, Pathfinder._loadConnections = _loadTileData, _loadConnections
    LocationTracker._loadMapOffsets = lambda self, connectionDataDir: None  # upstream's file is for its map images
    trackerInit, mapFromState = LocationTracker.__init__, LocationTracker._mapFromState

    @functools.wraps(trackerInit)
    def _trackerInit(self, *args, **kwargs):
        trackerInit(self, *args, **kwargs)
        self._mapNameByBankNum = dict(maps.names)
        self.mapOffsets = dict.fromkeys(maps.tileData, (0, 0))

    @functools.wraps(mapFromState)
    def _mapFromState(self, gameState):
        # upstream also wants a map image, which only the painted maps have
        return mapFromState(self, gameState) or self._mapNameByBankNum.get(self._bankNumFromState(gameState))

    LocationTracker.__init__, LocationTracker._mapFromState = _trackerInit, _mapFromState
    Navigator._calibrateOffset = lambda self, mapName, state: False  # RAM tiles are the planner's tiles
    standingOnWall = Navigator._checkStandingOnWall
    warps = {(name, w["tile"]) for (bank, number), name in maps.names.items()
             for w in tiles.mapEvents(maps.rom, bank, number)["warps"]}

    @functools.wraps(standingOnWall)
    def _checkStandingOnWall(self, mapName, tile):
        if (mapName, tuple(tile)) not in warps:  # coming out, the game stands you on the door a moment
            standingOnWall(self, mapName, tile)

    Navigator._checkStandingOnWall = _checkStandingOnWall
    navInit = Navigator.__init__

    @functools.wraps(navInit)
    def _navInit(self, *args, **kwargs):
        navInit(self, *args, **kwargs)
        self._warpEntry.update({(name, tuple(c["fromTile"])): c["press"]  # else _enterWarp guesses it
                                for name, conns in self.pf.connections.items() for c in conns if "press" in c})

    Navigator.__init__ = _navInit
    observe, lastFlag = player_ai.PlayerAI.observe, max(flag for flag, *_ in maps.flagged)

    @functools.wraps(observe)
    def _observe(self):
        # once a turn, before places: hide flags change by script (a pickup, an event), not mid-walk
        try:
            maps.show(self.nav.pf, {int(f, 16) for f in self.nav.client.flags(0, lastFlag).get("set", [])})
        except (navigator.MGBAError, ConnectionError, ValueError):
            pass  # unread flags: keep the last view, as the planner did before
        return observe(self)

    player_ai.PlayerAI.observe = _observe


def _countCrossings(player_ai):
    """Places count each step onto another map: _pathToDirections leaves it out (the walk crosses on its own), so
    an exit one step away read '0 steps', as if already there. Only the survey's plans change, never a walk's."""
    navigator = sys.modules[player_ai.Navigator.__module__]
    Pathfinder, Navigator, PlayerAI = navigator.Pathfinder, player_ai.Navigator, player_ai.PlayerAI
    Pathfinder.surveying = False
    planToTile = Pathfinder.planToTile

    @functools.wraps(planToTile)
    def _planToTile(self, *args, **kwargs):
        plan = planToTile(self, *args, **kwargs)
        if not (self.surveying and plan["found"]):
            return plan
        path = plan["path"]
        crossings = sum(a[0] != b[0] for a, b in itertools.pairwise(path))
        return {**plan, "directions": plan["directions"] + ["cross"] * crossings}

    def surveyed(method, pf):
        @functools.wraps(method)
        def wrapped(self, *args, **kwargs):
            pf(self).surveying = True
            try:
                return method(self, *args, **kwargs)
            finally:
                pf(self).surveying = False
        return wrapped

    Pathfinder.planToTile = _planToTile
    Navigator.nearby = surveyed(Navigator.nearby, lambda nav: nav.pf)
    PlayerAI._exits = surveyed(PlayerAI._exits, lambda ai: ai.nav.pf)


DOOR_POLLS = 40  # ~2 s at SETTLE_DELAY; Pallet's house door changed the map 1.05 s after the step onto it


def _waitOutDoors(player_ai):
    """A door takes the step onto its tile, then changes the map ~1 s later; _enterWarp stops at the step and calls
    the door stuck. When it gave up with the player moved but still on this map, wait for the map to change."""
    navigator = sys.modules[player_ai.Navigator.__module__]
    Navigator = player_ai.Navigator
    enterWarp = Navigator._enterWarp

    @functools.wraps(enterWarp)
    def _enterWarp(self, mapName, tile, targetMap):
        before = self._ramPos()
        if enterWarp(self, mapName, tile, targetMap):
            return True
        if before is None:
            return False
        for _ in range(DOOR_POLLS):
            now = self._ramPos()  # None mid-fade: keep waiting
            if now == before:
                return False  # it never moved: a real miss
            if now is not None and now[:2] != before[:2]:
                self._settleAfterWarp()
                self.facing = None  # the game picks our facing on arrival, as in _enterWarp
                return True
            time.sleep(navigator.SETTLE_DELAY)
        return False

    Navigator._enterWarp = _enterWarp

# How upstream's observe starts the sentences it writes into dialogText when the game shows none of its own,
# and what NOTE says instead (None: upstream's). Its "nothing else can happen" alone had the model `wait` a dozen turns.
HARNESS_BOX = {"Your Pokemon have all fainted.": "Your Pokemon have all fainted. Press A to move the game's messages on "
                                                  "until you are back at a Pokemon Center: waiting does not move them.",
               "Several turns of trying to walk": None}


def _boxToNote(obs):
    """Upstream's own sentence goes to NOTE, so the box block's "It says:" quotes only the game."""
    start = next((s for s in HARNESS_BOX if obs.dialogText.startswith(s)), None)
    if start is not None:
        obs.note = " ".join(n for n in (HARNESS_BOX[start] or obs.dialogText, obs.note) if n)
        obs.dialogText, obs.dialogTextLive = "", False


def _check(player_ai):
    """Raise RuntimeError naming the first upstream piece that is not as these hooks expect."""
    def changed(where):
        return RuntimeError(f"upstream changed player_ai.{where}: update harness/hooks.py")

    for cls, names in USED.items():
        owner = getattr(player_ai, cls, None)
        if owner is None:
            raise changed(cls)
        for name in names:
            if not callable(getattr(owner, name, None)):
                raise changed(f"{cls}.{name}")
    navigator = sys.modules[player_ai.Navigator.__module__]
    for cls, name in (("Pathfinder", "_loadTileData"), ("Pathfinder", "_loadConnections"), ("Pathfinder", "planToTile"),
                      ("LocationTracker", "__init__"), ("LocationTracker", "_mapFromState"),
                      ("LocationTracker", "_bankNumFromState"), ("LocationTracker", "_loadMapOffsets")):
        if not callable(getattr(getattr(navigator, cls, None), name, None)):
            raise changed(f"Navigator's {cls}.{name}")
    Observation = player_ai.Observation
    for field in ("people", "screenMap", "toldBlock"):
        if field in {f.name for f in dataclasses.fields(Observation)} or hasattr(Observation, field):
            raise changed(f"Observation.{field}")
    for name in ("DIALOG_TEXT_CAP", "SYSTEM_PROMPT", "COMMANDS", "VERB_LOOKUP", "FUZZY_POOL", "friendlyMapName",
                 "RETURN_TARGET", "EXIT_CATEGORY", "WALK_VERBS", "_bestMatch"):
        if not hasattr(player_ai, name):
            raise changed(name)
    if not navigator.STANDING.startswith("someone"):  # _blockedBy puts the person's name in its place
        raise changed("navigator.STANDING")
    for verb, *_ in (UNNOTE, TALK):
        if hasattr(player_ai.Actions, verb) or verb in player_ai.VERB_LOOKUP:
            raise changed(f"Actions.{verb}")
    if any(alias in player_ai.VERB_LOOKUP for alias in TALK[3]):
        raise changed("VERB_LOOKUP")
    for name in ("note", "forget", "notes"):  # player_ai's Memory and renderObjective come from objectives.py
        if not hasattr(player_ai.Memory, name):
            raise changed(f"Memory.{name}")
    if f"{notes.HEADER}\")" not in inspect.getsource(player_ai.renderObjective).replace("'", '"'):
        raise RuntimeError("upstream changed the notes header in objectives.renderObjective: update harness/notes.py")
    for key, seam in SEAMS.items():
        cls, name = key.split(".")
        method = getattr(getattr(player_ai, cls, None), name, None)
        if method is None or seam not in inspect.getsource(method):
            raise RuntimeError(f"upstream dropped the call to {seam} in player_ai.{key}: put it back in "
                               f"vendor/aiPlaysPokemon")
    for start in HARNESS_BOX:
        if start not in inspect.getsource(player_ai.PlayerAI.observe):
            raise RuntimeError(f"upstream reworded {start!r} in player_ai.PlayerAI.observe: update HARNESS_BOX "
                               f"in harness/hooks.py")
    # a substring check can't tell: upstream's _pressEffect already has a local named after
    if "after" not in inspect.signature(player_ai.Actions._pressEffect).parameters:
        raise RuntimeError("upstream dropped the after parameter of player_ai.Actions._pressEffect: put it "
                           "back in vendor/aiPlaysPokemon")


def install(player_ai):
    """Patch player_ai once per module; patches nothing if upstream no longer matches."""
    if getattr(player_ai, "_hooksInstalled", False):
        return
    _check(player_ai)

    # Read at call time, so assigning here is enough; the example assert runs once, before any other patch.
    player_ai.SYSTEM_PROMPT = dialog.withBoxExample(player_ai.SYSTEM_PROMPT)
    player_ai.DIALOG_TEXT_CAP = dialog.BOX_CAP

    Memory = player_ai.Memory
    Memory.place = {}  # set each turn by observe below: where a note written now was written
    note = Memory.note

    @functools.wraps(note)
    def _note(self, text, turn=0):
        written = note(self, text, turn)
        if written and self.place:
            notes.stamp(self.data.get("notes", []), written, self.place)
            self.save()
        return written

    Memory.note = _note
    commands = list(player_ai.COMMANDS)  # read at call time; the parser's tables were built at import
    commands.insert(next(i for i, c in enumerate(commands) if c.name == "note") + 1, player_ai.Command(*UNNOTE))
    commands.insert(next(i for i, c in enumerate(commands) if c.name == "goto") + 1, player_ai.Command(*TALK))
    player_ai.COMMANDS = tuple(commands)
    for word, verb in ({"unnote": "unnote", "talk": "talk"} | dict.fromkeys(TALK[3], "talk")).items():
        player_ai.VERB_LOOKUP[word] = verb
        player_ai.FUZZY_POOL.append(word)
    player_ai.WALK_VERBS.add("talk")  # a talk that went nowhere counts toward the stuck check, as goto does

    player_ai.Navigator.occupied = _occupied
    maps = rommaps.load()
    if maps is None:
        print("rommaps: no ROM in $ROM, so the planner keeps upstream's painted maps")
    else:
        _planOnRom(player_ai, maps)
    _countCrossings(player_ai)
    _waitOutDoors(player_ai)
    Actions, Observation, PlayerAI = player_ai.Actions, player_ai.Observation, player_ai.PlayerAI
    Actions._blockedText = _blockedText
    Actions._pressFirst = _pressFirst
    Actions.unnote = _makeUnnote(player_ai)
    Actions.talk = _makeTalk(player_ai)  # execute runs getattr(actions, verb): no other attribute may take a verb's name
    Actions.goto = _makeGoto(player_ai)

    boxEffect = Actions._boxEffect

    @functools.wraps(boxEffect)
    def _boxEffect(self):
        ram = self.nav._ramPos()
        self.met.check(self.client, self.memory, npcs.read(self.client, ram), ram, True)  # who opened it
        said = self.boxes.heard(self.client)  # the box's words, else upstream's line
        if menu := dialog.menuLine(self):  # a question waits: its page did not move on
            return (said if dialog.SAYS in said else "") + menu
        return said or boxEffect(self)

    Actions._boxEffect = _boxEffect

    pressEffect = Actions._pressEffect

    @functools.wraps(pressEffect)
    def _pressEffect(self, before, after=None):
        """Read the world once; an off-map press gets its own answer, else upstream's gets the same after."""
        after = self._worldMark() if after is None else after
        if before is None or after is None:
            return ""
        return offmap.pressEffect(before["ram"], after["ram"]) or pressEffect(self, before, after)

    Actions._pressEffect = _pressEffect
    Actions._onNamed = _onNamed

    name = Actions.name

    @functools.wraps(name)
    def _name(self, args: list) -> str:
        """A name already in use is refused before the keyboard types it."""
        obs = self.observation
        wanted = " ".join(args).strip()
        if obs is not None and obs.namingOpen and wanted and (clash := self.names.clash(
                obs.state, wanted, offmap.heldNames(self.client, offmap.ramOf(obs.state) == offmap.INTRO_RAM))):
            raise player_ai.ActionError(clash)
        return name(self, args)

    Actions.name = _name

    describe = Actions._describeRun  # goto, heal, train and catch all answer through it

    @functools.wraps(describe)
    def _describeRun(self, result):
        said = describe(self, result)  # always: it sets lastStatus
        if result.get("status") == "arrived" and result.get("steps") == 0 and result.get("reason") == "reached target":
            return (f"{result['goal']}: you were already there, so nothing happened. Running it again does the same "
                    f"nothing: pick another place")
        return _namedStuck(said, self.nav._ramPos())

    Actions._describeRun = _describeRun

    init = Actions.__init__

    @functools.wraps(init)
    def _init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.boxes = dialog.Conversation()        # what boxes said
        self.names = offmap.GivenNames()          # no name given twice
        self.met = npcs.Met()                     # who the model has talked to

    Actions.__init__ = _init

    naming = Observation._namingBlock

    @functools.wraps(naming)
    def _namingBlock(self):
        return offmap.namingBlock(self.state, self.namingSoFar) or naming(self)

    Observation._namingBlock = _namingBlock
    Observation.people = ""   # a class default: the dataclass has no slots, instances read it
    Observation.screenMap = ""
    Observation.toldBlock = ""  # set by dialog.Conversation.update

    Observation._lineCap = staticmethod(dialog.lineCap)  # a box's words need more room than 180

    dialogBlock = Observation._dialogBlock

    @functools.wraps(dialogBlock)
    def _dialogBlock(self):
        text = dialogBlock(self)
        if self.dialogDoubted or not self.dialogText:  # the doubted block returns early; nothing quoted, nothing to read
            return text
        return text + "\n" + dialog.READ_IT

    Observation._dialogBlock = _dialogBlock

    situation = Observation._situation

    @functools.wraps(situation)
    def _situation(self):
        text = situation(self)  # render puts it right after the box block: what the closed box said goes in front
        return f"{self.toldBlock}\n\n{text}" if self.toldBlock else text

    Observation._situation = _situation

    party = Observation._party

    @functools.wraps(party)
    def _party(self):
        text = party(self)
        if self.inBattle or self._screenCovered():
            return text
        return "\n\n".join(block for block in (self.screenMap, self.people, text) if block)

    Observation._party = _party

    PlayerAI._stuckOnDialog = _makeStuck(player_ai)

    objectiveBlock = PlayerAI._objectiveBlock

    @functools.wraps(objectiveBlock)
    def _objectiveBlock(self, state):
        text = objectiveBlock(self, state)
        return notes.withNotes(text, notes.block(self.memory, self.turn, self.cfg.noteLimit)) if text else text

    PlayerAI._objectiveBlock = _objectiveBlock

    Brain = player_ai.Brain
    brainInit, decide, chat, record = Brain.__init__, Brain.decide, Brain._chat, PlayerAI._record

    @functools.wraps(brainInit)
    def _brainInit(self, *args, **kwargs):
        brainInit(self, *args, **kwargs)
        self.client = _Spy(self.client)
        self.asks = []  # what Ollama said about each ask of this turn's decide

    @functools.wraps(decide)
    def _decide(self, *args, **kwargs):
        self.asks = []
        return decide(self, *args, **kwargs)

    @functools.wraps(chat)
    def _chat(self, messages):
        reply = chat(self, messages)  # a think-fallback calls client.chat twice: one ask, the last answer
        self.asks.append(self.client.last)
        return reply

    @functools.wraps(record)
    def _record(self, *args, **kwargs):
        asks = list(self.brain.asks)
        return {**record(self, *args, **kwargs), "asks": asks, "reasks": max(len(asks) - 1, 0)}

    Brain.__init__, Brain.decide, Brain._chat, PlayerAI._record = _brainInit, _decide, _chat, _record

    observe = PlayerAI.observe

    @functools.wraps(observe)
    def _observe(self):
        obs = observe(self)
        _boxToNote(obs)
        offmap.markOffMap(obs, obs.state)  # title and intro are not the map
        self.actions.boxes.update(obs)
        if self.memory is not None:  # after observe: its objective block has advanced the walkthrough
            mapName = player_ai.friendlyMapName(obs.fix["mapName"]) if obs.fix else ""
            self.memory.place = notes.where(mapName, self.book.current(self.memory))
        if obs.fix and obs.destinations:
            own = _ownExits(self.nav.pf.connections, obs.fix["mapName"], player_ai.RETURN_TARGET)
            obs.destinations = _keepExits(obs.destinations, own, player_ai.EXIT_CATEGORY, self.cfg.destinationLimit)
        if not obs.inBattle:
            ram = self.nav._ramPos(obs.state)
            people = npcs.read(self.nav.client, ram)
            met = self.actions.met
            met.check(self.nav.client, self.memory, people, ram, obs.dialogOpen)
            obs.people = (npcs.report(people, ram, _names(self.nav, people, ram, obs.fix), met.ids(self.memory, ram))
                          if ram else "")
            obs.screenMap = tiles.screenMap(ram, {p.tile for p in people}) if ram else ""
        return obs

    PlayerAI.observe = _observe
    player_ai._hooksInstalled = True
