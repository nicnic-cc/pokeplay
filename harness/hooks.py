"""Our changes to player_ai, patched in at startup so vendor/ stays close to upstream.

install(player_ai) checks that every method it touches is still as expected, then patches all of
them; a method copied from upstream is hashed, so an upstream merge that edits it stops the runner
instead of being shadowed by a stale copy. Only harness/run.py and the tests install it.
"""

import dataclasses
import functools
import hashlib
import inspect
import re

import dialog
import npcs
import offmap
import tiles

# sha256 of inspect.getsource() of each upstream method copied below. When one fires, re-copy
# the method from upstream, redo our changes in it, and update the hash.
UPSTREAM = {
    "Actions.move": "4eca908764564520509eac9e9260bae869a933577b03301ff92591df55b666db",
    "Actions.press": "1e790fd006d26fa2581d27594a27b6d067b26b862a17657302c1830200ebf0f3",
    "Actions._pressEffect": "51f8f67a806c11e403e51458f0126cda88fa3ae35f1ed1fa386eef9ed2bdc75e",
    "Actions.name": "e2f1c7f97e5d645aef1b2a9c910250bf509e876c3c66e814decff1bf1ab5aa97",
}
# Every class.method the patches below read, wrap or replace.
USED = {
    "Navigator": ("_boxUp", "_ramPos", "locate", "_expectedTile", "_occupiedAhead"),
    "Actions": ("__init__", "move", "_whereNow", "_requireNoDialog", "press", "_pressEffect", "_worldMark",
                "_menuTap", "name", "_describeRun"),
    "Observation": ("_party", "_screenCovered", "_namingBlock", "_liveRequestBlock", "_situation",
                    "_dialogBlock"),
    "PlayerAI": ("observe", "_stuckOnDialog", "step", "_perform"),
}


def _occupied(nav, ram):
    """RAM tiles of the people on screen, where they stand and where they came from."""
    return {t for p in npcs.read(nav.client, ram) for t in (p.tile, p.prev)}


def _blockedBy(nav, direction: str) -> str:
    """What a refused step ran into: an open text box, a person, or what the ROM says the tile is."""
    if nav._boxUp():
        return "stopped: " + npcs.BOX_STOP
    ram = nav._ramPos()
    fix = nav.locate()
    if ram and fix and nav._occupiedAhead(ram, direction):
        return "stopped: " + npcs.standing(nav._expectedTile(tuple(fix["tile"]), direction))
    return (ram and tiles.blockedBy(ram, direction)) or "hit something solid"


def _namedStuck(result: str, ram) -> str:
    """A navigator run stuck 'blocked Nx heading <Dir>' gains what the tile ahead is, unless it's a plain wall."""
    heading = re.search(r"blocked \d+x heading (\w+)", result)
    said = heading and ram and tiles.blockedBy(ram, heading.group(1))
    return f"{result} - it {said}" if said and said != "hit something solid" else result


def _makeMove(player_ai):
    """Upstream's Actions.move, except that a refused step says what was in the way."""
    DIR_ALIASES, ActionError = player_ai.DIR_ALIASES, player_ai.ActionError

    def move(self, args: list) -> str:
        self._requireNoDialog()
        if not args:
            raise ActionError("move needs a direction, e.g. `move up 3`")
        direction = DIR_ALIASES.get(args[0].lower())
        if direction is None:
            raise ActionError(f"{args[0]!r} is not a direction (up/down/left/right)")
        steps = 1
        if len(args) > 1:
            match = re.search(r"\d+", args[1])
            if match:
                steps = max(1, min(20, int(match.group())))

        walked, outcome = 0, "moved"
        for _ in range(steps):
            outcome = self.nav._step(direction)
            if outcome == "blocked":
                break
            walked += 1

        where = self._whereNow()
        if outcome == "blocked":
            return (f"walked {walked} of {steps} tile(s) {direction}, then "
                    f"{_blockedBy(self.nav, direction)}. {where}")
        return f"walked {walked} tile(s) {direction}. {where}"

    return move


def _makePress(player_ai):
    """Upstream's Actions.press, except that a box is read page by page (harness/dialog.py)."""
    DIR_ALIASES, BUTTONS, MAX_PRESSES, DIRECTIONS, ActionError = (
        player_ai.DIR_ALIASES, player_ai.BUTTONS, player_ai.MAX_PRESSES, player_ai.DIRECTIONS,
        player_ai.ActionError)

    def press(self, args: list) -> str:
        if not args:
            raise ActionError("press needs a button, e.g. `press a`")
        button = DIR_ALIASES.get(args[0].lower(), args[0]).upper()
        if button not in BUTTONS:
            raise ActionError(f"{args[0]!r} is not a button; use one of "
                              f"{', '.join(b.lower() for b in BUTTONS)}")
        times = 1
        if len(args) > 1:
            match = re.search(r"\d+", args[1])
            if match:
                times = max(1, min(MAX_PRESSES, int(match.group())))

        before = self._worldMark()
        if (boxed := self.talk.press(self, button, times, before)) is not None:
            self.nav.facing = None
            return boxed
        self._menuTap(button, times)

        # A raw tap ends facing that way; an A/B press may have been a cutscene, so drop the cache.
        title = button.title()
        self.nav.facing = title if title in DIRECTIONS else None
        label = f"pressed {button}" + (f" x{times}" if times > 1 else "")
        return label + self._pressEffect(before)

    return press


def _makePressEffect():
    """Upstream's Actions._pressEffect, except for the off-map and the box's-words answers."""
    def _pressEffect(self, before: dict | None) -> str:
        after = self._worldMark()
        if before is None or after is None:
            return ""
        if intro := offmap.pressEffect(before["ram"], after["ram"]):
            return intro
        if after["battle"] and not before["battle"]:
            return " - a battle started"
        if after["battle"] and before["battle"]:
            if after["text"] and after["text"] != before["text"]:
                return f' - the battle moved on: "{after["text"]}"'
            return " - the battle is saying the same thing it was"
        if after["dialog"]:
            if said := self.talk.heard(self.client):
                return said
            return " - there is a text box on screen now; keep pressing A"
        if before["dialog"]:
            return " - the text box is gone; you can walk again"
        if after["ram"] != before["ram"]:
            return " - you moved"
        return (" - nothing responded. There is no text box on screen and "
                "nothing in front of you to talk to. Pressing A again will do "
                "the same nothing; walk somewhere else instead")

    return _pressEffect


def _frozenWay(entry: dict, aliases: dict) -> str:
    """The direction a walk that went nowhere tried: move's own, a goto's "heading X", else its verb."""
    action = str(entry.get("action", "")).split()
    if len(action) > 1 and action[0].lower() == "move" and action[1].lower() in aliases:
        return aliases[action[1].lower()]
    heading = re.search(r"heading (\w+)", str(entry.get("result", "")))
    return heading.group(1) if heading else (action[0].lower() if action else "")


def _makeStuck(player_ai):
    """Upstream's _stuckOnDialog, except one wall bumped again is not a hidden box, and an A that found
    nothing or a command that walked steps (train ending where it began) clears it."""
    stuck, aliases = player_ai.PlayerAI._stuckOnDialog, player_ai.DIR_ALIASES

    def _stuckOnDialog(self, state: dict) -> bool:
        last = self.history[-1] if self.history else {}
        result = str(last.get("result", ""))
        if "nothing responded" in result or re.search(r"after [1-9]\d* step|walked [1-9]", result):
            self._immobileStreak = 0
        before = self._immobileStreak
        fired = stuck(self, state)
        tried = self.__dict__.setdefault("_frozenTried", set())
        if self._immobileStreak == 0:
            tried.clear()
        elif self._immobileStreak > before:  # only a walk that went nowhere names a way tried
            tried.add(_frozenWay(last, aliases))
        return fired and len(tried) > 1

    return _stuckOnDialog


def _makeName(player_ai):
    """Upstream's Actions.name, except that the rival gets its own name (harness/offmap.py)."""
    ActionError, Keyboard, NamingError = player_ai.ActionError, player_ai.Keyboard, player_ai.NamingError

    def name(self, args: list) -> str:
        obs = self.observation
        if obs is None or not obs.namingOpen:
            raise ActionError("nothing is asking for a name right now")
        wanted = " ".join(args).strip()
        if not wanted:
            raise ActionError("name needs the name to type, e.g. `name sprout`")
        if clash := self.introNames.clash(obs.state, wanted):
            raise ActionError(clash)
        try:
            result = Keyboard(self.client).enter(wanted)
        except NamingError as exc:
            raise ActionError(str(exc))
        note = f" ({result['note']})" if result["note"] else ""
        if not result["confirmed"]:
            return (f"typed {result['name']!r}{note}, but the keyboard is still "
                    f"open - check the screen and press A to accept it")
        self.introNames.add(obs.state, result["name"])
        return f"named it {result['name']!r}{note} and confirmed"

    return name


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
    Observation = player_ai.Observation
    for field in ("people", "screenMap", "toldBlock"):
        if field in {f.name for f in dataclasses.fields(Observation)} or hasattr(Observation, field):
            raise changed(f"Observation.{field}")
    for name in ("DIALOG_TEXT_CAP", "SYSTEM_PROMPT"):
        if not hasattr(player_ai, name):
            raise changed(name)
    for key, digest in UPSTREAM.items():
        cls, name = key.split(".")
        source = inspect.getsource(getattr(getattr(player_ai, cls), name))
        if hashlib.sha256(source.encode()).hexdigest() != digest:
            raise changed(key)


def install(player_ai):
    """Patch player_ai once per module; patches nothing if upstream no longer matches."""
    if getattr(player_ai, "_hooksInstalled", False):
        return
    _check(player_ai)

    # Read at call time, so assigning here is enough; the example assert runs once, before any other patch.
    player_ai.SYSTEM_PROMPT = dialog.withBoxExample(player_ai.SYSTEM_PROMPT)
    player_ai.DIALOG_TEXT_CAP = dialog.BOX_CAP

    player_ai.Navigator.occupied = _occupied
    Actions, Observation, PlayerAI = player_ai.Actions, player_ai.Observation, player_ai.PlayerAI
    Actions.move = _makeMove(player_ai)
    Actions.press = _makePress(player_ai)
    Actions._pressEffect = _makePressEffect()
    Actions.name = _makeName(player_ai)

    describe = Actions._describeRun  # goto, heal, train and catch all answer through it

    @functools.wraps(describe)
    def _describeRun(self, result):
        return _namedStuck(describe(self, result), self.nav._ramPos())

    Actions._describeRun = _describeRun

    init = Actions.__init__

    @functools.wraps(init)
    def _init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.talk = dialog.Conversation()         # what boxes said
        self.introNames = offmap.IntroNames()     # the rival gets its own name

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
        return text if self.dialogDoubted else text + "\n" + dialog.READ_IT  # the doubted block returns early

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

    observe = PlayerAI.observe

    @functools.wraps(observe)
    def _observe(self):
        obs = observe(self)
        offmap.markOffMap(obs, obs.state)  # title and intro are not the map
        self.actions.talk.update(obs)
        if not obs.inBattle:
            ram = self.nav._ramPos(obs.state)
            people = npcs.read(self.nav.client, ram)
            obs.people = npcs.report(people, ram) if ram else ""
            obs.screenMap = tiles.screenMap(ram, {p.tile for p in people}) if ram else ""
        return obs

    PlayerAI.observe = _observe
    player_ai._hooksInstalled = True
