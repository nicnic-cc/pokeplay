"""web/live.py gridSvg: a SCREEN AS TEXT row that starts with blank (off-map) tiles keeps every tile and its place.

No file or socket: lastTurns is patched.
"""

import re
import sys

import pytest

sys.path.insert(0, "/repo/web")
import live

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
