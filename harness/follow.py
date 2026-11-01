"""The talk command, and goto to someone on screen: walk up to a person where they stand now and press A.
The examine command: the same for a thing (an item ball, a fossil, a boulder) or a sign.

The planner's index holds where people spawn; people walk off it, and the A went to an empty tile. This follows
the person by their object slot on every step of navigator._run and checks a box opened before calling it talked.
A thing is an object too, followed the same way. A sign is a map event, not an object: in LeafGreen every sign
is one, and some are read only facing one way.
"""

from dataclasses import dataclass

import npcs
import rommaps
import tiles

TRIES = 3  # walks after a person who stepped away before the A
SIDES = ((0, -1, "Down"), (0, 1, "Up"), (-1, 0, "Right"), (1, 0, "Left"))  # where to stand, which way to face
COUNTER = rommaps.COUNTER


def onScreen(nav, labels):
    """(person, label, distance) for each person on screen, nearest first; things (item balls, signs) left out."""
    ram = nav._ramPos()
    if ram is None:
        return ram, []
    people = [p for p in npcs.read(nav.client, ram) if not npcs.isThing(p)]
    if not people:
        return ram, []
    names = labels(people, ram)
    near = [(p, names[p.localId], abs(p.tile[0] - ram[2]) + abs(p.tile[1] - ram[3])) for p in people]
    return ram, sorted(near, key=lambda n: n[2])


def _counters(ram) -> set:
    maps = rommaps.load()
    if maps is None or ram is None:
        return set()
    return {t for t, (_, behaviour) in tiles._layout(maps.rom, ram[0], ram[1]).items() if behaviour == COUNTER}


def _liveTile(nav, ram, localId: int):
    who = next((p for p in npcs.read(nav.client, ram) if p.localId == localId), None)
    return who and who.tile


def planTo(nav, localId: int, gone="they are no longer on screen", them="them"):
    """A planFn for navigator._run: the shortest walk to a free tile beside the object (or across a counter from
    it), read from its live tile each pass, ending with a turn toward it and A."""
    return planBeside(nav, lambda ram: _liveTile(nav, ram, localId), None, gone, them)


def planBeside(nav, where, faces=None, gone="it is no longer on screen", them="it"):
    """planTo for the RAM tile where(ram) gives each pass, None once it is gone; faces: the turns that read it,
    None for any. A tile means nothing off the map it was seen on, so the walk never leaves that map."""
    home = None

    def plan(curMap, curTile, caps):
        nonlocal home
        home = home or curMap
        ram = nav._ramPos()
        tile = where(ram) if ram and curMap == home else None
        if tile is None:
            return nav.pf._failPlan(curMap, None, gone)
        shift = (curTile[0] - ram[2], curTile[1] - ram[3])
        target = (tile[0] + shift[0], tile[1] + shift[1])
        taken = set(nav.pf.avoid.get(curMap, ()))
        counters = {(x + shift[0], y + shift[1]) for x, y in _counters(ram)}
        grid, best = nav.pf.tileData.get(curMap, {}).get("tiles") or [], None
        for dc, dr, face in SIDES:
            if faces is not None and face not in faces:
                continue
            side = (target[0] + dc, target[1] + dr)
            if side in counters:
                side = (side[0] + dc, side[1] + dr)  # the game reaches across a counter
            open_ = 0 <= side[1] < len(grid) and 0 <= side[0] < len(grid[0]) and nav.pf._isWalkable(
                grid[side[1]][side[0]], caps)
            if side in taken or not open_:  # planToTile would plan onto a solid goal (a sign) and bump it
                continue
            found = nav.pf.planToTile(curMap, curTile, curMap, side, capabilities=caps, warpStack=nav.warpStack)
            stays = found["found"] and all(step[0] == curMap for step in found["path"])
            if stays and (best is None or len(found["directions"]) < len(best["directions"])):
                best = {**found, "interact": {"face": face, "press": "A"},
                        "target": {"map": curMap, "tile": list(target)}}
        return best or nav.pf._failPlan(curMap, target, f"no free tile next to {them} can be reached")
    return plan


def talkTo(actions, person, label: str) -> str:
    """Walk to person and press A, again while they keep stepping away; the box's words like press gives them."""
    nav, steps = actions.nav, 0
    for _ in range(TRIES):
        result = nav._run(planTo(nav, person.localId), f"talk to {label}", actions.cfg.moveBudget)
        steps += result["steps"]
        if result["status"] != "arrived":
            return actions._describeRun(result)
        if nav._boxUp():
            actions.lastStatus = "arrived"
            return f"walked {steps} step(s) to {label} and pressed A{actions._boxEffect()}"
    ram, near = onScreen(nav, lambda people, ram: {p.localId: "" for p in people})
    now = next((n for n in near if n[0].localId == person.localId), None)
    actions.lastStatus = "stuck"
    if now is None or ram is None:
        return f"{label} walked off the screen while you followed them ({steps} step(s))"
    dc, dr = now[0].tile[0] - ram[2], now[0].tile[1] - ram[3]
    return (f"{label} kept moving and no box opened after {TRIES} tries ({steps} step(s)); "
            f"they are now {npcs._offset(dc, dr) or 'where you stand'}")


@dataclass(frozen=True)
class Thing:
    label: str
    tile: tuple[int, int]    # RAM tile
    offset: tuple[int, int]  # from the player, as THINGS NEAR YOU words it
    distance: int
    localId: int | None      # an object's slot id; None for a sign
    faces: tuple | None      # the turns that read it, None for any


def _blocks(doors: set) -> dict:
    """tile -> every tile of the door it belongs to, touching tiles being one door."""
    out = {}
    for tile in sorted(doors):
        if tile in out:
            continue
        block, stack = set(), [tile]
        while stack:
            x, y = stack.pop()
            block.add((x, y))
            stack += [t for t in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if t in doors and t not in block]
        out |= dict.fromkeys(block, tuple(sorted(block)))
    return out


def signs(ram) -> list[tuple[str, tuple[int, int], tuple | None, tuple, bool]]:
    """(label, RAM tile, faces, tiles, lasting) for each thing on screen A reads with no object there: the map's sign
    events (signs, bookshelves, a PC), named by tiles.signWords, hidden items left out, and tiles.checkTiles. A door,
    or metatiles of one word, drawn over several tiles is one thing a player sees, at its nearest tile. Not signs:
    Vermilion Gym's cans are each their own (2026-10-26, user). lasting: a read stands (rommaps.lastingSigns)."""
    maps = rommaps.load()
    if maps is None or ram is None:
        return []
    words, lasting = tiles.signWords(maps.rom, ram[0], ram[1]), rommaps.lastingSigns(maps.rom, ram[0], ram[1])
    found = {sign["tile"]: (words[sign["tile"]], (sign["facing"],) if sign["facing"] else None, sign["tile"] in lasting)
             for sign in tiles.mapEvents(maps.rom, ram[0], ram[1])["signs"]}
    checks = tiles.checkTiles(maps.rom, ram[0], ram[1])
    blocks = _blocks({tile for tile, (word, *_) in found.items() if word == "door"})
    for kind in {word for word, *_ in checks.values()}:
        blocks |= _blocks({tile for tile, (word, *_) in checks.items() if word == kind})
    seen = lambda t: abs(t[0] - ram[2]) <= npcs.SEEN_X and -npcs.SEEN_UP <= t[1] - ram[3] <= npcs.SEEN_DOWN
    away = lambda t: (abs(t[0] - ram[2]) + abs(t[1] - ram[3]), t)
    out = []
    for tile, (word, faces, lasts) in (found | checks).items():
        block = blocks.get(tile, (tile,))
        if seen(tile) and tile == min(filter(seen, block), key=away):
            out.append((_withArticle(word), tile, faces, block, lasts))
    return out


def _withArticle(word: str) -> str:
    if word == "something to check" or word.endswith(("binoculars", "papers", "lights", "tools")):
        return word
    return f"{'an' if word[0] in 'aeiou' else 'a'} {word}"


def stranded(nav, ram, fix, caps) -> set:
    """Looked's keys of the things and people on screen with no free side a walk from the player reaches: Silph Co's
    blinking lights sit behind a wall, and `examine` answered no_route to them, turn after turn, while THINGS listed
    them (2026-11-01, user). A person shut in a room answers `talk` the same way. The same plan the command runs,
    so the list and the command agree."""
    if fix is None:
        return set()
    here, tile = fix["mapName"], tuple(fix["tile"])
    out = set()
    for p in npcs.read(nav.client, ram):
        if not planBeside(nav, lambda _r, p=p: p.tile)(here, tile, caps)["found"]:
            out.add(("object", p.localId))
    for _, at, faces, block, _ in signs(ram):
        if not planBeside(nav, lambda _r, at=at: at, faces)(here, tile, caps)["found"]:
            out.add(("sign", at))
    return out


def strandedNow(nav, ram) -> set:
    return stranded(nav, ram, nav.locate(), nav.inferCapabilities(nav._gameState()))


def things(nav, looked, hidden=None) -> list[Thing]:
    """Things (objects with a THINGS sprite) and signs on screen, nearest first, less any sign whose read stands and
    any thing in hidden (stranded; computed here when not given)."""
    ram = nav._ramPos()
    if ram is None:
        return []
    read = looked.ids(ram)
    hidden = strandedNow(nav, ram) if hidden is None else hidden
    found = [(npcs.THINGS[p.gfx], p.tile, p.localId, None) for p in npcs.read(nav.client, ram)
             if npcs.isThing(p) and ("object", p.localId) not in hidden]
    found += [(label, tile, None, faces) for label, tile, faces, _, lasting in signs(ram)
              if ("sign", tile) not in hidden and (not lasting or ("sign", tile) not in read)]
    out = [Thing(label, tile, (tile[0] - ram[2], tile[1] - ram[3]), abs(tile[0] - ram[2]) + abs(tile[1] - ram[3]),
                 localId, faces) for label, tile, localId, faces in found]
    return sorted(out, key=lambda t: t.distance)


def examine(actions, thing: Thing, label: str | None = None) -> str:
    """Walk beside thing, face it and press A; the box's words like press gives them. label: what the result
    calls it, thing.label by default."""
    nav, label = actions.nav, label or thing.label
    if thing.localId is None:
        plan = planBeside(nav, lambda _ram: thing.tile, thing.faces, them=label)
    else:
        plan = planTo(nav, thing.localId, gone=f"{label} is no longer on screen", them=label)
    result = nav._run(plan, f"examine {label}", actions.cfg.moveBudget)
    if result["status"] != "arrived":
        return actions._describeRun(result)
    actions.lastStatus = "arrived"
    if nav._boxUp():
        return f"walked {result['steps']} step(s) to {label} and pressed A{actions._boxEffect()}"
    return f"walked {result['steps']} step(s) to {label}, faced it and pressed A: no text box opened"
