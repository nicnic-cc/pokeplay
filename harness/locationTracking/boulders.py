"""Strength puzzles: which boulders to push, and from where, so the player can reach a tile on the map.

The rules follow pokefirered's TryPushBoulder: the player walks into a boulder with Strength on, stays put, and
the boulder moves one tile if the tile beyond is open floor with no step the game refuses. A boulder pushed onto a
floor switch runs the switch's script, which opens tiles for good; one pushed into a hole falls to the floor below.
A Puzzle comes from rommaps.RomMaps.puzzle, in RAM tiles.
"""

import functools
import heapq
from collections import deque
from dataclasses import dataclass
from itertools import combinations, count

from pathfinder import DIRECTIONS, LEDGE_HOP_DIRECTION, TALL_GRASS, WALKABLE, WALKABLE_TYPES

BOULDER_FLOOR = {WALKABLE, TALL_GRASS}
MAPS_SEARCHED = 200  # (map, entry, world) nodes route() looks at, so maps with no way through end the search
MOVED = 2  # boulders one visit to a map pushes: Victory Road 3F needs two, one onto its switch, one into the hole
BUDGET = 5000  # push states per map: Victory Road 3F's last way off turned up by 2000 (2026-10-26), 0.6 s


@dataclass(frozen=True)
class Puzzle:
    grid: tuple  # rows of planner tile types, every switch's tiles as they are once it is pressed
    refused: frozenset  # (x, y, direction) steps the game refuses, with every switch pressed
    shut: tuple  # (switch tile, the tiles still shut until a boulder lands on it)
    holes: frozenset  # a boulder pushed into one falls to the floor below


def shutTiles(puzzle: Puzzle, stones) -> set:
    """The tiles still shut now. A boulder on its switch has run the script, but the planner's grid still lists
    that switch's tiles as shut, so they are not counted."""
    return {t for switch, shut in puzzle.shut if switch not in stones for t in shut}


def _steps(puzzle: Puzzle) -> dict:
    """tile -> {direction: the tile the player may walk onto from it that way}, boulders and switches aside."""
    grid, out = puzzle.grid, {}
    for y, row in enumerate(grid):
        for x, leaving in enumerate(row):
            ways = {}
            for direction, (dx, dy) in DIRECTIONS.items():
                tx, ty = x + dx, y + dy
                if not (0 <= ty < len(grid) and 0 <= tx < len(row)) or (x, y, direction) in puzzle.refused:
                    continue
                if LEDGE_HOP_DIRECTION.get(leaving, direction) != direction:
                    continue  # a ledge is left only the way it hops
                kind = grid[ty][tx]
                if LEDGE_HOP_DIRECTION.get(kind, direction) == direction and (kind in WALKABLE_TYPES
                                                                             or kind in LEDGE_HOP_DIRECTION):
                    ways[direction] = (tx, ty)
            out[x, y] = ways
    return out


@functools.cache
def _floor(puzzle: Puzzle) -> "_Floor":
    return _Floor(puzzle)


class _Floor:
    """The map as bit masks, bit y * width + x, so a flood fill is a few big-integer operations per step."""

    def __init__(self, puzzle: Puzzle):
        self.steps, self.width = _steps(puzzle), len(puzzle.grid[0])
        self.leave = dict.fromkeys(DIRECTIONS, 0)  # tiles a step that way leaves from and lands on open floor
        for (x, y), ways in self.steps.items():
            for direction in ways:
                self.leave[direction] |= self.bit((x, y))
        self.shift = {"Up": -self.width, "Down": self.width, "Left": -1, "Right": 1}

    def bit(self, tile) -> int:
        return 1 << (tile[1] * self.width + tile[0])

    def tile(self, bits: int) -> tuple:
        index = (bits & -bits).bit_length() - 1
        return index % self.width, index // self.width

    def region(self, start, walls: int) -> int:
        seen = frontier = self.bit(start)
        while frontier:
            grown = 0
            for direction, by in self.shift.items():
                moving = frontier & self.leave[direction]
                grown |= moving << by if by > 0 else moving >> -by
            frontier = grown & ~walls & ~seen
            seen |= frontier
        return seen


def explore(puzzle: Puzzle, start, stones: tuple, pressed=frozenset(), exits=frozenset(), budget=BUDGET,
            movable=None) -> dict:
    """Every way off the map from start: (exit tile, switches pressed, boulders fallen, boulders left on a switch)
    -> the fewest pushes that get there, as (tile to stand on, direction, boulder index). stones holds each
    boulder's tile by index, None for one not there; a boulder that presses a switch stays on it for good. Only
    the boulders indexed in movable (all when None) are pushed."""
    floor, grid = _floor(puzzle), puzzle.grid
    exitBits = {exit_: floor.bit(exit_) for exit_ in exits}
    shutBits = {switch: sum(floor.bit(t) for t in tiles) for switch, tiles in puzzle.shut}
    first = (tuple(stones), frozenset(pressed), frozenset(), tuple(start))
    came: dict = {}
    todo, seen, out = deque([first]), set(), {}
    while todo and len(seen) < budget:
        state = todo.popleft()
        stones_, down, kept, at = state
        walls = sum(floor.bit(t) for t in stones_ if t) | sum(b for s, b in shutBits.items() if s not in down)
        region = floor.region(at, walls)
        key = (stones_, down, kept, region & -region)
        if key in seen:
            continue
        seen.add(key)
        fallen = frozenset(i for i, t in enumerate(stones_) if t is None and stones[i] is not None)
        for exit_, bit in exitBits.items():
            if region & bit and (exit_, down, fallen, kept) not in out:
                pushes, back = [], state
                while back != first:
                    back, push = came[back]
                    pushes.append(push)
                out[exit_, down, fallen, kept] = pushes[::-1]
        for i, stone in enumerate(stones_):
            if stone is None or movable is not None and i not in movable:
                continue
            for direction, (dx, dy) in DIRECTIONS.items():
                stand, to = (stone[0] - dx, stone[1] - dy), (stone[0] + dx, stone[1] + dy)
                if stand not in floor.steps or not region & floor.bit(stand) or floor.steps[stand].get(direction) != stone:
                    continue
                if to in puzzle.holes:
                    moved = None
                elif (0 <= to[1] < len(grid) and 0 <= to[0] < len(grid[0]) and grid[to[1]][to[0]] in BOULDER_FLOOR
                      and not walls & floor.bit(to) and (*stone, direction) not in puzzle.refused):
                    moved = to
                else:
                    continue
                presses = to in shutBits and to not in down
                after = (stones_[:i] + (moved,) + stones_[i + 1:], down | {to} if presses else down,
                         kept | {(i, to)} if presses else kept, stand)
                if after not in came and after != first:
                    came[after] = state, (stand, direction, i)
                    todo.append(after)
    return out


@functools.lru_cache(maxsize=512)
def ways(puzzle: Puzzle, start, stones: tuple, pressed, exits) -> dict:
    """explore() with at most MOVED boulders pushed, each set of them on its own, the fewest pushes kept: pushing
    every boulder at once multiplies the states, and on Victory Road 2F the way out took 100,000 of them."""
    out: dict = {}
    for movable in [()] + [c for n in range(1, MOVED + 1) for c in combinations(
            [i for i, t in enumerate(stones) if t], n)]:
        for key, pushes in explore(puzzle, start, stones, pressed, exits, movable=set(movable)).items():
            if key not in out or len(pushes) < len(out[key]):
                out[key] = pushes
    return out


@dataclass(frozen=True)
class World:
    """What pushes have changed for good: switches pressed and the boulders left on them, boulders fallen through a
    hole and the flags their fall cleared. Everything else goes back to its ROM tile when the player leaves a map."""
    pressed: frozenset = frozenset()  # (map, switch tile)
    fallen: frozenset = frozenset()  # (map, boulder index)
    kept: frozenset = frozenset()  # ((map, boulder index), switch tile)
    revealed: frozenset = frozenset()  # hide flags cleared


def stonesOn(maps, name, world: World, hidden) -> tuple:
    """Each boulder's tile by index as the player finds the map on entering it, None for one not there."""
    kept = dict(world.kept)
    return tuple(None if (name, i) in world.fallen else kept.get((name, i)) or (
        None if flag and flag in hidden and flag not in world.revealed else tile)
        for i, (_, tile, flag, _, _) in enumerate(maps.boulders[name]))


def route(maps, planner, here, stones, target, hidden, capabilities) -> list | None:
    """The fewest pushes, then map changes, from here (map, tile) to target (map, tile), as legs (map, pushes,
    tile to walk to, (next map, its tile) or None at the target). stones: the boulders on here's map now, by index.
    Leaving a map and coming back puts its boulders back, so a puzzle pushed into a dead end is undone that way.
    Maps without boulders are crossed by planner.findPath, optimistic about Strength; None when nothing gets there."""
    puzzles: dict = {}
    tie, done = count(), set()
    todo: list[tuple] = [(0.0, 0, here[0], here[1], World(), True, ())]
    while todo and len(done) < MAPS_SEARCHED:
        cost, _, name, tile, world, live, legs = heapq.heappop(todo)
        if name is None:
            return list(legs)
        if (name, tile, world, live) in done:
            continue
        done.add((name, tile, world, live))
        if name not in puzzles:
            puzzles[name] = maps.puzzle(planner, name)
        puzzle = puzzles[name]
        exits: dict = {}
        for c in planner.connections.get(name, []):
            if c["toMap"] != name:
                exits.setdefault(tuple(c["fromTile"]), []).append(c)
        goal = target[1] if target[0] == name else None
        down = frozenset(s for m, s in world.pressed if m == name) | (maps.switches[name].keys() - dict(puzzle.shut).keys())
        found = ways(puzzle, tile, tuple(stones) if live else stonesOn(maps, name, world, hidden), down,
                     frozenset(exits.keys() | ({goal} if goal else set())))
        for (exit_, pressed, fallen, kept), pushes in found.items():
            after = World(world.pressed | {(name, s) for s in pressed},
                          world.fallen | {(name, i) for i in fallen},
                          world.kept | {((name, i), t) for i, t in kept},
                          world.revealed | {maps.boulders[name][i][4] for i in fallen} - {0})
            spent = cost + len(pushes) + 1
            if exit_ == goal:
                heapq.heappush(todo, (spent, next(tie), None, None, after, False, legs + ((name, pushes, exit_, None),)))
                continue
            for c in exits.get(exit_, []):
                landing, leg = tuple(c["toTile"]), legs + ((name, pushes, exit_, (c["toMap"], tuple(c["toTile"]))),)
                if c["toMap"] in maps.boulders:
                    heapq.heappush(todo, (spent, next(tie), c["toMap"], landing, after, False, leg))
                    continue
                path = planner.findPath(c["toMap"], landing, target[0], target[1], capabilities=capabilities)
                if path is None:
                    continue
                entry = next((i for i, (m, *_) in enumerate(path) if m in maps.boulders), None)
                if entry is None:
                    heapq.heappush(todo, (spent + len(path) / 100, next(tie), None, None, after, False, leg))
                else:
                    m, x, y = path[entry]
                    heapq.heappush(todo, (spent + entry / 100, next(tie), m, (x, y), after, False, leg))
    return None
