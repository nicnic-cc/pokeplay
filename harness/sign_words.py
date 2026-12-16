"""Builds sign_words.json: a word for each sign event, {map name: {"x,y": word}}, map names as in mapnames.json.

The ROM holds only each sign's script pointer, so the word comes from pokefirered's script labels (its maps'
bg_events), grouped by what the label calls the thing. The word says what the thing looks like, never what it
does or holds, since a player sees only its look. A label this table has no word for stops the build.
Run from the repo root, with pokefirered cloned in .research/repos: python3 harness/sign_words.py
"""

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAPS = REPO / ".research/repos/pokefirered/data/maps"
OUT = Path(__file__).with_name("sign_words.json")

# The label's tail after EventScript_, its trailing number dropped. Labels ending in Sign or Notice are signs.
WORDS = {
    "AerodactylFossil": "fossil display", "KabutopsFossil": "fossil display", "MoonStone": "display",
    "DisplaySign": "display", "DisplayCase": "display case", "SpaceShuttle": "space shuttle model",
    "AmberPipe": "pipe", "Box": "box", "Bicycle": "bicycle", "Cage": "cage", "Door": "door", "GymDoor": "door",
    "WarehouseDoor": "door", "DottedHoleDoor": "door", "WallHole": "hole in the wall",
    "Blackboard": "blackboard", "Notebook": "notebook", "Book": "book", "Bookshelf": "bookshelf",
    "DiaryFeb6th": "book", "DiaryJuly10th": "book", "DiaryJuly5th": "book", "DiarySep1st": "book",
    "PokemonJournal": "magazine", "PokemonJournalBrock": "magazine", "PokemonFanMagazine": "magazine",
    "TMsPamphlet": "pamphlet", "Letter": "letter", "PokemonReport": "papers", "Poster": "poster",
    "BlaineFujiPhoto": "photo", "DrFujiPhoto": "photo", "Picture": "painting",
    "LeftScroll": "scroll", "RightScroll": "scroll", "Memorial": "memorial stone",
    "Statue": "statue", "GymStatue": "statue",
    "Computer": "computer", "PC": "PC", "TV": "TV", "NES": "game console", "SuperNES": "game console",
    "Game": "game console", "NetworkMachine": "machine", "PhotoPrinter": "machine", "FloorSelect": "panel",
    "SlotMachine": "slot machine", "UnusableSlotMachine": "slot machine", "VendingMachine": "vending machine",
    "LeftBinoculars": "binoculars", "RightBinoculars": "binoculars", "TrashCan": "trash can",
    "BerryCrushRankings": "board", "ShowRecords": "board", "ShowPokemonJumpRecords": "board",
    "ShowDodrioBerryPickingRecords": "board", "SizeRecord": "chart",
    "TrainerTips": "sign", "Sign": "sign", "LeftSign": "sign", "RightSign": "sign",
    **{f"Quiz{n}{side}": "machine" for n in range(1, 7) for side in ("Left", "Right")},
    **{f"Braille{w}": "inscription" for w in ("ABC", "DEF", "GHI", "JKL", "MNO", "PQRS", "TUV", "WXYZ", "Comma",
                                              "Period", "Message", "Up", "Down", "Left", "Right")},
}


def word(label: str) -> str:
    stem = re.sub(r"\d+$", "", label.rsplit("EventScript_", 1)[-1])
    if stem in WORDS:
        return WORDS[stem]
    if stem.endswith(("Sign", "Notice")):
        return "sign"
    raise SystemExit(f"no word for sign script {label}: add its stem {stem!r} to WORDS")


def build() -> dict:
    out = {}
    for path in sorted(MAPS.glob("*/map.json")):
        events = json.loads(path.read_text()).get("bg_events") or []
        signs = {f"{e['x']},{e['y']}": word(e["script"]) for e in events if e["type"] != "hidden_item"}
        if signs:
            out[path.parent.name] = signs
    return out


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT}")
