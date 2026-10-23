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

import npcs

# sha256 of inspect.getsource() of each upstream method copied below. When one fires, re-copy
# the method from upstream, redo our changes in it, and update the hash.
UPSTREAM = {
    "Actions.move": "4eca908764564520509eac9e9260bae869a933577b03301ff92591df55b666db",
}
# Every class.method the patches below read, wrap or replace.
USED = {
    "Navigator": ("_boxUp", "_ramPos", "locate", "_expectedTile", "_occupiedAhead"),
    "Actions": ("move", "_whereNow", "_requireNoDialog"),
    "Observation": ("_party", "_screenCovered"),
    "PlayerAI": ("observe",),
}


def _occupied(nav, ram):
    """RAM tiles of the people on screen, where they stand and where they came from."""
    return {t for p in npcs.read(nav.client, ram) for t in (p.tile, p.prev)}


def _blockedBy(nav, direction: str) -> str:
    """What a refused step ran into: an open text box, a person, or else a wall."""
    if nav._boxUp():
        return "stopped: " + npcs.BOX_STOP
    ram = nav._ramPos()
    fix = nav.locate()
    if ram and fix and nav._occupiedAhead(ram, direction):
        return "stopped: " + npcs.standing(nav._expectedTile(tuple(fix["tile"]), direction))
    return "hit something solid"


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
    if "people" in {f.name for f in dataclasses.fields(Observation)} or hasattr(Observation, "people"):
        raise changed("Observation.people")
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

    player_ai.Navigator.occupied = _occupied
    player_ai.Actions.move = _makeMove(player_ai)
    Observation, PlayerAI = player_ai.Observation, player_ai.PlayerAI
    Observation.people = ""   # a class default: the dataclass has no slots, instances read it

    party = Observation._party

    @functools.wraps(party)
    def _party(self):
        text = party(self)
        if self.inBattle or not self.people or self._screenCovered():
            return text
        return self.people + "\n\n" + text if text else self.people

    Observation._party = _party

    observe = PlayerAI.observe

    @functools.wraps(observe)
    def _observe(self):
        obs = observe(self)
        if not obs.inBattle:
            ram = self.nav._ramPos(obs.state)
            obs.people = npcs.report(npcs.read(self.nav.client, ram), ram) if ram else ""
        return obs

    PlayerAI.observe = _observe
    player_ai._hooksInstalled = True
