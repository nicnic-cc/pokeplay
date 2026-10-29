"""Any open menu, from RAM: its lines and the line the cursor is on (LeafGreen U v1.1).

Every list menu the game draws with Menu_InitCursor (PC, START, shops, YES/NO, script multichoices) keeps its
cursor in pokefirered's sMenu. The lines' words are not in RAM as text: the game draws them into the menu's
window from ROM tables. So the words are read back from the window's pixels, matched against the font's own
glyphs from the ROM. The game copies a glyph into the window unchanged, so the match is exact, and one rule
reads every menu (decided 2026-10-25, user: no per-menu table).

sMenu is not cleared when a menu closes. The menu counts as up only while its window is still allocated and
the cursor's arrow ▶ is drawn on the cursor's line and on no other.
"""

import functools
import struct
import sys
from pathlib import Path

import numpy as np
import tiles

sys.path.insert(0, str(Path(__file__).resolve().parent / "mGBA"))
from mgba_client import GEN3_DECODE  # the codec sits in mGBA/, as for naming_screen

MENU = 0x0203ADE4     # sMenu (pokefirered src/menu.c, struct Menu): left, top, cursorPos, min, max, windowId, fontId, ...
WINDOWS = 0x020204B4  # gWindows[32] (src/window.c): bg, left, top, width, height, palette, baseBlock u16, tileData
WINDOW_SIZE, WINDOW_COUNT = 12, 32
BG_CONFIGS = 0x030008E8  # sGpuBgConfigs2[4] (src/bg.c): u32 baseTile:10.., tilemap buffer pointer, x, y
ROM_BASE = 0x08000000
ARROW = 0xEF          # ▶, gText_SelectorArrow2: Menu_RedrawCursor draws it at (left, top + cursor * optionHeight)
SPACE_GAP = 4         # blank columns between two glyphs' ink that mean a space; letters leave 1 to 3
GLYPHS = 512
BOX_FONT, BOX_LINES = 2, (1, 16)  # the message box's font and the top row of each line: y 1, then 1 + 14 + 1

# fontId: (glyph table, width table, tiles across, tiles down, rows drawn), from pokefirered src/text.c.
# The tables sit in the ROM in source order; each widths table follows its glyphs.
FONTS = {
    0: (0x081E6F4C, 0x081EEF4C, 1, 2, 13),  # FONT_SMALL
    1: (0x081F314C, 0x081FB14C, 2, 2, 14),  # FONT_NORMAL_COPY_1
    2: (0x081FF34C, 0x0820734C, 2, 2, 14),  # FONT_NORMAL
    3: (0x081FF34C, 0x0820734C, 2, 2, 14),  # FONT_NORMAL_COPY_2 draws with FONT_NORMAL's Latin glyphs
    4: (0x0820F664, 0x08217664, 2, 2, 14),  # FONT_MALE
    5: (0x0821F97C, 0x0822797C, 2, 2, 14),  # FONT_FEMALE
}


def _pixels(raw: bytes, tilesAcross: int, tilesDown: int) -> np.ndarray:
    """4bpp tiles, row-major, low nibble the left pixel, as a (rows, columns) array of colour indices."""
    nib = np.frombuffer(raw, np.uint8)
    nib = np.stack([nib & 0xF, nib >> 4], axis=-1).reshape(tilesDown, tilesAcross, 8, 8)
    return nib.transpose(0, 2, 1, 3).reshape(tilesDown * 8, tilesAcross * 8)


def _glyphTile(rom: bytes, at: int) -> np.ndarray:
    """One 8x8 font tile, 2 bits a pixel: each u16 is a row, its high byte the left half, the top bit pair the
    left pixel of each half (measured on the ROM's letters). Values 1 and 2 are ink (fg, shadow), 0 and 3 not."""
    out = np.zeros((8, 8), bool)
    for r in range(8):
        (row,) = struct.unpack_from("<H", rom, at + 2 * r)
        for half, byte in enumerate((row >> 8, row & 0xFF)):
            for p in range(4):
                out[r, 4 * half + p] = ((byte >> (6 - 2 * p)) & 3) in (1, 2)
    return out


@functools.cache
def _font(fontId: int, romKey: int) -> list:
    """(code, ink, first ink column, last ink column) for each glyph with ink, widest first.
    romKey only keys the cache (tiles._rom is one ROM per process)."""
    rom = tiles._rom()
    glyphsAt, widthsAt, across, down, rows = FONTS[fontId]
    per = 16 * across * down
    out, seen = [], set()
    for code in range(1, GLYPHS):  # 0 is a space: readLine reads it from the gap
        width = rom[widthsAt - ROM_BASE + code]
        base = glyphsAt - ROM_BASE + per * code
        cell = np.block([[_glyphTile(rom, base + 16 * (ty * across + tx)) for tx in range(across)]
                         for ty in range(down)])[:rows, :width]
        cols = np.flatnonzero(cell.any(axis=0))
        if not len(cols):
            continue
        key = (cell.shape, cell.tobytes())
        if key in seen and code not in GEN3_DECODE:
            continue  # the same picture as a code already kept: keep the one we can name
        seen.add(key)
        out.append((code, cell, int(cols[0]), int(cols[-1])))
    named = sorted(out, key=lambda g: (g[0] not in GEN3_DECODE and g[0] != ARROW, -(g[3] - g[2])))
    return named


def readLine(band: np.ndarray, glyphs: list) -> list:
    """The glyph codes drawn in one line's band of ink, left to right; 0 for a space, None for ink no glyph matches."""
    rows, cols = band.shape
    out, x, gap = [], 0, 0
    while x < cols:
        if not band[:, x].any():
            x, gap = x + 1, gap + 1
            continue
        if out and gap >= SPACE_GAP:
            out.append(0)
        best = None
        for code, cell, first, last in glyphs:
            left = x - first
            h, w = cell.shape
            if left < 0 or left + w > cols or h > rows:
                continue
            if (np.array_equal(band[:h, left:left + w], cell) and not band[h:, left + first:left + last + 1].any()
                    and (best is None or last - first > best[2] - best[1])):
                best = (code, first, last)
        if best is None:
            out.append(None)
            while x < cols and band[:, x].any():
                x += 1
        else:
            out.append(best[0])
            x += best[2] - best[1] + 1
        gap = 0
    return out


def text(codes: list) -> str:
    return "".join("?" if c is None else GEN3_DECODE.get(c, "?") for c in codes).strip()


def _window(client, windowId: int) -> np.ndarray | None:
    """The window's pixels as colour indices, or None while it is not allocated."""
    bg, _, _, across, down, _, _, data = struct.unpack(
        "<6BHI", client.peek(WINDOWS + WINDOW_SIZE * windowId, WINDOW_SIZE))
    if bg == 0xFF or not data or not across or not down:
        return None
    return _pixels(client.read_range(data, 32 * across * down), across, down)


def placed(client, windowId: int) -> bool:
    """The window is on screen: PutWindowTilemap writes baseTile + baseBlock at its top left in its background's
    buffer, ClearWindowTilemap a clear tile. Its pixels outlive a close, so they cannot say. BGs are 32 tiles wide."""
    bg, left, top, _, _, _, block, _ = struct.unpack("<6BHI", client.peek(WINDOWS + WINDOW_SIZE * windowId, WINDOW_SIZE))
    if bg >= 4:
        return False
    base, tilemap = struct.unpack("<II", client.peek(BG_CONFIGS + 16 * bg, 8))
    if not tilemap:
        return False
    (entry,) = struct.unpack("<H", client.peek(tilemap + 2 * (32 * top + left), 2))
    return entry & 0x3FF == ((base & 0x3FF) + block) & 0x3FF


def _ink(band: np.ndarray) -> np.ndarray:
    return band != np.bincount(band.ravel()).argmax()


def boxText(client, windowId: int = 0) -> str:
    """The words drawn in the message box now, "" when it is not up or a line does not read in full (mid-scroll).

    Some text goes into the box straight from the ROM, never through gStringVar4: a menu's help for its cursor's
    line (the PC's), "party full". The box is window 0, two lines of FONT_NORMAL (pokefirered
    AddTextPrinterParameterized2), the first at BOX_LINES[0], each next one a letter's height plus one below.
    The party screen prints into its own box the same way, window 6 (PartyMenuPrintText).
    """
    pixels = _window(client, windowId)
    if pixels is None:
        return ""
    glyphs = _font(BOX_FONT, len(tiles._rom()))
    lines = []
    for y in BOX_LINES:
        codes = readLine(_ink(pixels[y:y + BOX_LINES[1] - BOX_LINES[0]]), glyphs)
        if codes and codes[-1] is None:
            codes = codes[:-1]  # the ▼ a page that waits for A draws after its last letter
        if None in codes:
            return ""
        lines.append(text(codes))
    return " ".join(line for line in lines if line)


def read(client) -> dict | None:
    """{"lines": [...], "cursor": k} for the menu on screen, or None with no menu up.
    A line the font cannot read in full is "" (the report then says only which line the cursor is on)."""
    left, top, cursor, low, high, windowId, fontId, _, optionHeight = struct.unpack(
        "<BBbbbBBBB", client.peek(MENU, 9))
    if fontId not in FONTS or not 0 <= windowId < WINDOW_COUNT or not low <= cursor <= high or optionHeight == 0:
        return None
    pixels = _window(client, windowId)
    if pixels is None:
        return None  # the window is gone: the menu closed
    glyphs = _font(fontId, len(tiles._rom()))
    lines, arrows = [], []
    for i in range(high + 1):
        y = top + optionHeight * i
        if y >= pixels.shape[0]:
            return None  # sMenu does not fit this window: it is an old menu's, and the window another's
        band = pixels[y:y + optionHeight, left:]
        codes = readLine(_ink(band), glyphs)
        arrows.append(bool(codes) and codes[0] == ARROW)
        if arrows[-1]:
            codes = codes[1:]
        lines.append("" if None in codes else text(codes))
    if arrows != [i == cursor for i in range(high + 1)]:
        return None  # no ▶ where sMenu says: the window now belongs to something else
    return {"lines": lines, "cursor": cursor}


def describe(menu: dict) -> str:
    """The menu as one line: its lines, the cursor's marked."""
    n = len(menu["lines"])
    k = menu["cursor"]
    if all(menu["lines"]):
        return " / ".join(f"[{t}]" if i == k else t for i, t in enumerate(menu["lines"])) + \
            f" (the cursor is on line {k + 1} of {n}, {menu['lines'][k]})"
    return f"the cursor is on line {k + 1} of {n}" + (f", {menu['lines'][k]}" if menu["lines"][k] else "")
