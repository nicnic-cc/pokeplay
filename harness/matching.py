"""Name matching: a model's words against the names on offer (places, menu lines, people and things on screen).

The tokenizer, the fuzzy pick, `pick`'s offset form and the map names the report prints. Nothing here
reads the game.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection

import npcs
import tiles


def _norm(text: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace, for matching."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text).lower()).split())


def _menuWords(text: str) -> str:
    """A menu line or a `pick` argument for matching: POKéMON is pokemon."""
    return _norm(str(text).replace("é", "e").replace("É", "E"))


def _tokens(text: str) -> tuple:
    """The words of `text`, with letter runs and digit runs split apart.

    'Route22' and 'Route 22' both come out as ('route', '22'), which matters in
    both directions. The map files write one and a model writes the other, so
    splitting the boundary is what lets them meet; and once they are separate
    tokens, 'Route 2' and 'Route 22' are compared as '2' against '22' instead
    of as one string sitting inside the other.

    That second half is not hypothetical. `goto Rival - Route 22` used to walk
    to Route 2 - forty-three steps the wrong way, every time - because the
    characters "route 2" really are inside "rival route 22", and a substring
    test cannot see that it has stopped in the middle of a number.

    A dot after a lone letter goes, so a model's 'S.S. Anne' meets the map's 'SS Anne'.
    """
    text = re.sub(r"\b([a-z])\.", r"\1", str(text).lower())
    return tuple(re.findall(r"[a-z]+|[0-9]+", text))


def _spans(haystack: tuple, needle: tuple) -> bool:
    """Does `needle` appear in `haystack` as a run of whole tokens?"""
    if not needle or len(needle) > len(haystack):
        return False
    return any(haystack[i:i + len(needle)] == needle
               for i in range(len(haystack) - len(needle) + 1))


def _numbersClash(want: tuple, key: tuple) -> bool:
    """True if both names carry numbers and the numbers disagree.

    Kanto is full of names that differ only by a digit - Route 2 and Route 22,
    Route 1 and Route 11 - and they are nowhere near each other. Everything
    else in here is tuned to forgive a typo because guessing wrong costs a
    turn, but guessing wrong between two of these costs a long walk to the
    wrong end of the map and no clue that anything went astray. So a number
    has to be right: it is the part of a name a model gets right or not at all.
    """
    a = [t for t in want if t.isdigit()]
    b = [t for t in key if t.isdigit()]
    return bool(a) and bool(b) and a != b


LOOSE_MATCH = 0.55  # difflib cutoff for a name that is no exact place


def _bestMatch(needle: str, candidates: list, cutoff: float = LOOSE_MATCH):
    """Fuzzy-pick one of `candidates` (list of (label, payload)).

    Tried in order of how much we trust it: exact, whole-word containment, then
    difflib. The model rarely reproduces a name exactly ("pokemon center" for
    "Pokemon Center 1F", "ember!" for "Ember"), and refusing those would waste a
    whole turn on a typo. All three work on tokens rather than characters - see
    _tokens for what that is worth.
    """
    want = _tokens(needle)
    if not want or not candidates:
        return None
    table = [(_tokens(label), label, payload) for label, payload in candidates]

    for key, label, payload in table:
        if key == want:
            return label, payload

    # Either direction: the model naming part of a place ("pokemon center" for
    # "Pokemon Center 1F"), or naming more than the place ("super potion" when
    # all you have is a POTION).
    hits = [(key, label, payload) for key, label, payload in table
            if not _numbersClash(want, key)
            and (_spans(key, want) or _spans(want, key))]
    if hits:
        hits.sort(key=lambda h: abs(len(h[0]) - len(want)))
        return hits[0][1], hits[0][2]

    pool = [(" ".join(k), label, payload) for k, label, payload in table
            if not _numbersClash(want, k)]
    close = difflib.get_close_matches(" ".join(want), [k for k, _l, _p in pool],
                                      n=1, cutoff=cutoff)
    if close:
        for key, label, payload in pool:
            if key == close[0]:
                return label, payload
    return None


def splitAim(args: list) -> tuple[list, list]:
    """`use <move> on <target>` into the move's words and the target's: no move name has the word ON."""
    lowered = [a.lower() for a in args]
    if "on" not in lowered:
        return list(args), []
    at = len(lowered) - 1 - lowered[::-1].index("on")
    return list(args[:at]), list(args[at + 1:])


def _sharingAWord(asked: str, candidates: list) -> list:
    """The (label, payload) candidates whose name shares a whole word with `asked`, for goto. Off this, difflib
    walked "trash can" to a RARE CANDY and "gym entrance" to GENTLEMAN TUCKER: a typo keeps a word, a guess does not.
    An exact or whole-word match always shares one, so only the loose stage loses names."""
    want = set(_tokens(asked))
    return [(label, payload) for label, payload in candidates if want & set(_tokens(label))]


def _bySteps(asked: str, entries: list, cutoff: float = LOOSE_MATCH):
    """The listed entry a model named with its step count: "southeast 11" for "11 steps  open ground southeast".
    The number counts only as that entry's own count, so "Route 22" stays a name. Tried after a plain match fails."""
    want = list(_tokens(asked))
    for count in dict.fromkeys(t for t in want if t.isdigit()):
        rest = " ".join(want[:want.index(count)] + want[want.index(count) + 1:])
        pool = [(e["name"], e) for e in entries if e.get("steps") == int(count)]
        if rest and (hit := _bestMatch(rest, _sharingAWord(rest, pool), cutoff)):
            return hit
    return None


_OFFSET = re.compile(r"(\d+)\s+(up|down|left|right)\b", re.IGNORECASE)


def _fromPlayer(tile: tuple, ram: tuple) -> tuple:
    return tile[0] - ram[2], tile[1] - ram[3]


def _pickNear(words: str, near: list, cutoff: float = LOOSE_MATCH, needName: bool = False):
    """One of `near` ((label, (dc, dr) from the player, payload), nearest first) as (label, payload), by name and
    by the offset its report line prints ('1 down, 2 right'). Things and people on screen share names: by name
    alone, Vermilion Gym's 15 trash cans all meant the nearest. A shared name's label carries its offset, so the
    result shows which one was picked. None when the name matches nothing, or with needName when there is none."""
    want = [(int(n), tiles.STEP[way.capitalize()]) for n, way in _OFFSET.findall(words)]
    dc, dr = sum(n * sx for n, (sx, _) in want), sum(n * sy for n, (_, sy) in want)
    name = _OFFSET.sub(" ", words).replace(",", " ").strip()
    pool = near
    if name:
        hit = _bestMatch(name, [(label, label) for label, _, _ in near], cutoff)
        if hit is None:
            return None
        pool = [n for n in near if n[0] == hit[0]]
    elif needName or not near:
        return None
    label, (x, y), payload = min(pool, key=lambda n: abs(n[1][0] - dc) + abs(n[1][1] - dr)) if want else pool[0]
    shared = sum(n[0] == label for n in near) > 1
    return (f"{label} ({npcs._offset(x, y)})" if shared else label), payload


def friendlyMapName(mapName: str) -> str:
    """'3-19-Route1' -> 'Route 1'. Map ids are for the tools, not the player."""
    name = re.sub(r"^\d+-\d+-", "", str(mapName))
    name = name.replace("_", " ")
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)      # PalletTown -> Pallet Town
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)  # SSAnne -> SS Anne
    name = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", name)      # Route1 -> Route 1
    return " ".join(name.split())


MAP_ID = re.compile(r"\b\d+-\d+-[A-Za-z][A-Za-z0-9_]*")


def friendlyIds(text: str) -> str:
    """Every map id in `text` as its friendly name. Read as "3-30-Route12", Route 12 looked like somewhere else
    to the model, and it kept asking to `goto Route 12` while standing on it."""
    return MAP_ID.sub(lambda m: friendlyMapName(m.group()), text)


def _parts(pf, mapName: str, landings: list, caps) -> list:
    """`landings` on mapName in groups, two in one group when each can walk to the other."""
    parts = []
    for tile in landings:
        reach = pf._reachableFrom(mapName, tile, caps)
        for part in parts:
            other = pf._reachableFrom(mapName, part[0], caps)
            if reach is None or other is None or (part[0] in reach and tile in other):
                part.append(tile)
                break
        else:
            parts.append([tile])
    return parts


def _cutOff(pf, mapName: str, tile: tuple, caps) -> list:
    """The landings on mapName that reach ground no walk from `tile` does. A landing's own reach decides: every walk
    sees a pad as a wall, and the corridor past a one-way pad is walked only from the pad."""
    mine = pf._reachableFrom(mapName, tile, caps)
    if mine is None:
        return []
    landings = {tuple(c["toTile"]) for conns in pf.connections.values() for c in conns
                if c.get("toMap") == mapName and c.get("toTile")}
    return sorted(t for t in landings if (pf._reachableFrom(mapName, t, caps) or mine) - mine - {t})


def _openGround(pf, mapName: str, tile: tuple, caps, walked: set,
                avoid: Collection[str] = (), onScreen: bool = True) -> tuple | None:
    """The far end of the largest fresh patch a walk reaches, skipping patches that head into a loop.

    A far patch comes from the player's own explored tiles. It names no route and no objective place."""
    reachable = set(pf._reachableFrom(mapName, tile, caps) or ())
    near = ({t for t in reachable
             if abs(t[0] - tile[0]) <= tiles.SEEN_X and -tiles.SEEN_UP <= t[1] - tile[1] <= tiles.SEEN_DOWN}
            if onScreen else reachable)

    def end(patch: set) -> tuple:
        return max(sorted(patch), key=lambda t: abs(t[0] - tile[0]) + abs(t[1] - tile[1]))

    patches = []
    fresh = near - walked - {tile}
    while fresh:
        patch, stack = set(), [fresh.pop()]
        while stack:
            x, y = stack.pop()
            patch.add((x, y))
            joined = fresh & {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}
            fresh -= joined
            stack += joined
        patches.append(patch)
    usable = [p for p in patches if len(p) >= MIN_GROUND and _heading(tile, end(p)) not in avoid]
    return end(max(usable, key=len)) if usable else None


def _heading(tile: tuple, to: tuple) -> str:
    """Which way `to` lies from `tile`, as one word: 'east', 'southwest'."""
    dx, dy = to[0] - tile[0], to[1] - tile[1]
    ns = "north" if dy < -(abs(dx) // 2) else "south" if dy > abs(dx) // 2 else ""
    ew = "west" if dx < -(abs(dy) // 2) else "east" if dx > abs(dy) // 2 else ""
    return ns + ew


def _compass(width: int, height: int, tile: tuple) -> str:
    """The ninth of a map `tile` is in, as one word: 'north', 'southeast', 'middle'."""
    col, row = tile
    ns = ("north", "", "south")[min(3 * row // max(height, 1), 2)]
    ew = ("west", "", "east")[min(3 * col // max(width, 1), 2)]
    return ns + ew or "middle"


def _nameParts(pf, entries: list) -> None:
    """Name exits to one map that land in different parts of it apart: 'Route 10, south part'. Words, not
    tiles: a tile's digits clash with the route's in _bestMatch. Parts in the same ninth add a word each."""
    grid = pf._mapGrid(entries[0]["map"])
    width, height = (grid[1], grid[2]) if grid else (1, 1)
    words = [_compass(width, height, e["tile"]) for e in entries]
    for e, word in zip(entries, words):
        same = [x for x, w in zip(entries, words) if w == word]
        if len(same) > 1:
            rank = sorted(same, key=lambda x: (x["tile"][1], x["tile"][0])).index(e)
            word = f"{ORDINALS[rank]} {word}"
        e["name"], e["part"] = f"{e['name']}, {word} part", True


MIN_GROUND = 3  # tiles: a smaller patch is only the edge of a path already walked (a guess)
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")
