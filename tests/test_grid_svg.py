"""web/live.py gridSvg and player_ai.postTurnGrid: the after-action screen map and its older report fallback.

No file or socket: lastTurns and the RAM reads are patched.
"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

sys.path.insert(0, "/repo/web")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))
import live
import offmap
import player_ai

pytestmark = pytest.mark.noemu

LEGEND = "# wall  . floor  @ you"


def report(rows):
    """The block as tiles.screenMap writes it: tiles joined by a space, the row's end stripped."""
    body = "\n".join(" ".join(r).rstrip() for r in rows)
    return "THE SCREEN AS TEXT  (one mark per tile, you are @, up is north)\n" + body + "\n" + LEGEND


def cells(svg):
    """(y, count) of the 31px tile rects per row."""
    found = {}
    for y in re.findall(r'<rect x="\d+" y="(\d+)" width="31" height="31"', svg):
        found[int(y)] = found.get(int(y), 0) + 1
    return found


def draw(monkeypatch, rows):
    monkeypatch.setattr(live, "lastTurns", lambda: [{"turn": 7, "map": "Route 1", "report": report(rows)}])
    return live.gridSvg().decode()


def test_rows_with_blank_tiles_draw_every_tile_and_keep_the_row_count(monkeypatch):
    """Rows starting with blank tiles draw 15 cells each, an all-blank row keeps its place, and the grid is not cut."""
    full = list("#.#.#.#.#.#.#.@")
    rows = [[" "] * 15, [" "] * 4 + list("#.#.#.#.#.@"), full, [" "] * 2 + list("#.#.#.#.#.#.@")]
    svg = draw(monkeypatch, rows)
    assert cells(svg) == {32: 15, 64: 15, 96: 15}
    assert 'height="156"' in svg


def test_control_a_report_with_no_blank_tiles_draws_every_row(monkeypatch):
    rows = [list("#.#.#.#.#.#.#.@")] * 4
    assert cells(draw(monkeypatch, rows)) == {0: 15, 32: 15, 64: 15, 96: 15}


def test_the_after_action_grid_wins_over_the_report_block(monkeypatch):
    monkeypatch.setattr(live, "lastTurns", lambda: [
        {"turn": 8, "map": "Route 2", "grid": {"text": report([list("..@")]), "map": "Route 3"},
         "report": report([list("##@")])}])
    svg = live.gridSvg().decode()
    assert cells(svg) == {0: 3}
    assert "turn 8 · Route 3" in svg


def test_the_snapshot_is_taken_after_the_command(monkeypatch):
    seen, shown = {}, []

    def clientPeek(addr, length):
        return (0x02000000).to_bytes(4, "little") if addr == offmap.SAVE_BLOCK1_PTR else b"\0\0"

    client = SimpleNamespace(game_state=lambda: {"in_battle": False, "player": {}}, peek=clientPeek)
    liveMap = ((0, 1), {(4, 4): 0})
    monkeypatch.setattr(player_ai.tiles, "readLive", lambda client_, saveBlock, rom: liveMap)
    monkeypatch.setattr(player_ai.tiles, "screenMap",
                        lambda ram, people, **kw: seen.update(ram=ram, people=people, things=kw["things"]) or report([list("#@")]))
    monkeypatch.setattr(player_ai.npcs, "read", lambda client_, ram: [SimpleNamespace(tile=(4, 4))])
    monkeypatch.setattr(player_ai.npcs, "isThing", lambda person: False)
    ai = cast(Any, object.__new__(player_ai.PlayerAI))
    ai.nav = SimpleNamespace(client=client, pf=object(), _ramPos=lambda state: (0, 1, 3, 4))
    ai.maps = SimpleNamespace(rom=b"rom", names={(0, 1): "Route 2"}, show=lambda *args: shown.append(args))
    ai._save = (set(), {})

    assert ai.postTurnGrid() == {"text": report([list("#@")]), "map": "Route 2"}
    assert seen == {"ram": (0, 1, 3, 4), "people": {(4, 4)}, "things": set()}
    assert shown[0][3] == liveMap
