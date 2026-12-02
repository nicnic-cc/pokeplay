"""The dashboard's atlas: where each edge-connected outdoor map sits in the world.

Built once from the ROM by rommaps, so the page only draws.
"""

import functools
import sys
from collections import Counter, defaultdict, deque
from pathlib import Path

if str(Path(__file__).resolve().parent / "locationTracking") not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent / "locationTracking"))

import pathfinder as pf
import rommaps
import tileart
from matching import friendlyMapName

# One character per planner tile type. web/dashboard/app.js names them in the legend.
CHARS = {
    pf.UNKNOWN: "?", pf.WALKABLE: ".", pf.BLOCKED: "#", pf.TALL_GRASS: ",",
    pf.WATER: "~", pf.CUTTABLE: "C", pf.LEDGE_DOWN: "L", pf.LEDGE_LEFT: "L", pf.LEDGE_RIGHT: "L",
    pf.DOOR: "D", pf.WARP: "W", pf.STRENGTH_BOULDER: "B", pf.SMASHABLE_ROCK: "R",
    pf.ITEM: "I", pf.PERSISTENT_OBJECT: "P", pf.WATERFALL: "F",
}
# The destination map lies one tile past the shared seam, so its origin moves that way too.
STEP = {"south": (0, 1), "north": (0, -1), "east": (1, 0), "west": (-1, 0)}
GAP = 32   # tiles between groups, room for each group's label
EXTEND = 6  # tiles of border extension around each map: half the old band, which looked chunky
# One horizontal band: Indigo Plateau is north-west of Kanto, and the islands are visited in this order.
BAND = ["Indigo Plateau", "Kanto", "One Island", "Two Island", "Three Island", "Five Island",
        "Six Island", "Seven Island"]


def _components(maps: rommaps.RomMaps) -> list[dict[str, tuple[int, int]]]:
    """Each edge-connected group, with every map at its tile origin within the group."""
    edges: dict[str, list[dict]] = defaultdict(list)
    for name, conns in maps.connections.items():
        for conn in conns:
            if conn["type"] == "edge":
                edges[name].append(conn)
    seen: set[str] = set()
    groups = []
    for start in sorted(edges):
        if start in seen:
            continue
        placed = {start: (0, 0)}
        seen.add(start)
        todo = deque([start])
        while todo:
            name = todo.popleft()
            x, y = placed[name]
            for conn in edges[name]:
                to = conn["toMap"]
                if to in placed:
                    continue  # a second seam to the same map: the first placement wins
                step = STEP[conn["direction"]]
                from_x, from_y = conn["fromTile"]
                to_x, to_y = conn["toTile"]
                placed[to] = (x + from_x - to_x + step[0], y + from_y - to_y + step[1])
                seen.add(to)
                todo.append(to)
        groups.append(placed)
    groups.sort(key=lambda g: (-len(g), min(g)))
    return groups


def _label(names: list[str]) -> str:
    """The group's name: Kanto for the mainland, otherwise its island or plateau."""
    tails = [name.split("-", 2)[2] for name in names]
    if "PalletTown" in tails:
        return "Kanto"
    heads = [tail.split("_")[0] for tail in tails]
    land = [head for head in heads if head.endswith(("Island", "Plateau"))]
    return friendlyMapName(Counter(land or heads).most_common(1)[0][0])


def _dots(data: dict) -> list[dict]:
    """Trainers and item balls, in the map's own tiles. Other people and counters stay off the atlas."""
    out = []
    for key, label in data["objects"].items():
        if data["objectCategories"].get(key) != "trainer":
            continue
        y, x = map(int, key.split(","))
        out.append({"x": x, "y": y, "kind": "trainer", "label": label})
    for key, label in data["items"].items():
        y, x = map(int, key.split(","))
        out.append({"x": x, "y": y, "kind": "item", "label": label})
    return out


def _shelve(groups: list[dict[str, tuple[int, int]]], maps: rommaps.RomMaps):
    """Group bounding boxes in one horizontal band, in BAND order, each group vertically centered."""
    boxes = []
    for placed in groups:
        left = min(px for px, _ in placed.values())
        top = min(py for _, py in placed.values())
        width = max(px + maps.tileData[name]["widthTiles"] for name, (px, _) in placed.items()) - left
        height = max(py + maps.tileData[name]["heightTiles"] for name, (_, py) in placed.items()) - top
        boxes.append((placed, left, top, width, height, _label(sorted(placed))))
    boxes.sort(key=lambda b: BAND.index(b[5]) if b[5] in BAND else len(BAND))
    row = max(b[4] for b in boxes)
    out, x = [], 0
    for placed, left, top, width, height, _ in boxes:
        y = (row - height) // 2
        out.append(({name: (px - left + x, py - top + y) for name, (px, py) in placed.items()},
                    (x, y), width, height))
        x += width + GAP
    return out


@functools.cache
def build() -> dict:
    """The atlas the page draws: groups, maps, one character per tile, and dots."""
    maps = rommaps.need()
    out_maps, out_groups = [], []
    width = height = 0
    for placed, (group_x, group_y), group_w, group_h in _shelve(_components(maps), maps):
        names = sorted(placed)
        out_groups.append({"label": _label(names), "x": group_x, "y": group_y, "w": group_w, "h": group_h})
        width = max(width, group_x + group_w)
        height = max(height, group_y + group_h)
        for name in names:
            data = maps.tileData[name]
            bank, number = maps.maps[name]
            px, py = placed[name]
            out_maps.append({"name": friendlyMapName(name), "bank": bank, "number": number, "x": px, "y": py,
                             "w": data["widthTiles"], "h": data["heightTiles"],
                             "img": f"/atlas/map/{bank}/{number}.webp",
                             "border": f"/atlas/border/{bank}/{number}.png",
                             "tiles": "".join(CHARS.get(tile, "?") for row in data["tiles"] for tile in row),
                             "dots": _dots(data)})
    return {"width": width, "height": height, "groups": out_groups, "maps": out_maps, "ext": EXTEND}


def border(bank: int, number: int) -> bytes | None:
    """The map's 2x2 border blocks as a PNG, or None when that map is not in the atlas."""
    if (bank, number) not in {(m["bank"], m["number"]) for m in build()["maps"]}:
        return None
    return tileart.border(bank, number)


def image(bank: int, number: int) -> bytes | None:
    """The map's ROM art as a PNG, or None when that map is not in the atlas."""
    if (bank, number) not in {(m["bank"], m["number"]) for m in build()["maps"]}:
        return None
    return tileart.webp(bank, number)
