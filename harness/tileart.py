"""The atlas's map art: each map's own metatiles and tilesets, read from the ROM and drawn to a PNG.

Why the ROM's art: the schematic squares showed buildings and paths as flat colours.
"""

import threading

import cv2
import numpy as np
import tiles

TILE_PX = 8
METATILE_PX = 16
PRIMARY_TILES = 640  # NUM_TILES_IN_PRIMARY: secondary tile entries hold the VRAM index
PRIMARY_PALS = 7  # NUM_PALS_IN_PRIMARY, pokefirered's fieldmap.h
TOTAL_PALS = 13  # NUM_PALS_TOTAL
CHANNELS = 3


def lz77(data: bytes) -> bytes:
    """The GBA BIOS LZ77 stream at data, decompressed. Header: 0x10, then the size in 24-bit little endian;
    each flag byte covers 8 items, a clear bit a literal and a set bit a length and displacement back-reference."""
    if data[:1] != b"\x10":
        raise ValueError(f"not an LZ77 stream: first byte {data[:1]!r}")
    size = data[1] | data[2] << 8 | data[3] << 16
    out = bytearray()
    at = 4
    while len(out) < size:
        flags = data[at]
        at += 1
        for bit in 7, 6, 5, 4, 3, 2, 1, 0:
            if len(out) >= size:
                break
            if not flags >> bit & 1:
                out.append(data[at])
                at += 1
                continue
            length = (data[at] >> 4) + 3
            back = ((data[at] & 0xF) << 8 | data[at + 1]) + 1
            at += 2
            for _ in range(length):
                out.append(out[-back])
    return bytes(out[:size])


def palettes(rom: bytes, bank: int, number: int) -> np.ndarray:
    """The map's 13 palettes as (13, 16, 3) RGB: 0-6 from the primary tileset, 7-12 from the secondary's
    palettes[7..12]; palette 0's colour 0 is black, as the game's LoadTilesetPalette draws it."""
    primary, secondary = tiles._tilesets(rom, bank, number)
    raw = np.zeros((TOTAL_PALS, 16), dtype="<u2")
    for pal in range(PRIMARY_PALS):
        raw[pal] = np.frombuffer(rom, "<u2", 16, tiles._u32(rom, primary + 8) - tiles.ROM_BASE + 32 * pal)
    for pal in range(PRIMARY_PALS, TOTAL_PALS):
        raw[pal] = np.frombuffer(rom, "<u2", 16, tiles._u32(rom, secondary + 8) - tiles.ROM_BASE + 32 * pal)
    raw[0, 0] = 0
    # a palette entry is 15-bit colour: red bits 0-4, green 5-9, blue 10-14, scaled 0-31 to 0-255
    return (np.stack([(raw >> shift) & 0x1F for shift in (0, 5, 10)], axis=-1) * 255 // 31).astype(np.uint8)


def _tileset(rom: bytes, ptr: int) -> tuple[bool, int, int]:
    """(isCompressed, tiles, metatiles) of a pokefirered Tileset: +0x00, +0x04, +0x0C."""
    return bool(rom[ptr - tiles.ROM_BASE]), tiles._u32(rom, ptr + 4), tiles._u32(rom, ptr + 12)


def _gfx(rom: bytes, compressed: bool, at: int) -> np.ndarray:
    """Each tile's 8x8 palette indices: 32 bytes at 4bpp, the low nibble the left pixel."""
    data = rom[at - tiles.ROM_BASE:]
    data = lz77(data) if compressed else data
    pairs = np.frombuffer(data[:len(data) // 32 * 32], np.uint8).reshape(-1, 32)
    return np.stack((pairs & 0xF, pairs >> 4), axis=-1).reshape(-1, TILE_PX, TILE_PX)


def _entries(rom: bytes, at: int, count: int) -> np.ndarray:
    """Each metatile's 8 entries: the bottom layer's 4 tiles then the top layer's, each a 2x2 block."""
    return np.frombuffer(rom, "<u2", 8 * count, at - tiles.ROM_BASE).reshape(-1, 8)


def _tileArt(entries: np.ndarray, gfx: list[np.ndarray],
             palette: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Palette indices and RGB of each metatile's 8 tiles, as (h, w, 8, 8, 8) and (h, w, 8, 8, 8, 3).
    Each entry holds tile index bits 0-9, hflip bit 10, vflip bit 11, palette bits 12-15. The tile index is
    into the shared VRAM sheet: PRIMARY_TILES and up are the secondary tileset's tiles."""
    index = (entries & 0x3FF).astype(np.intp)
    secondary = index >= PRIMARY_TILES
    index = np.where(secondary, index - PRIMARY_TILES, index)
    pix = np.where(secondary[..., None, None], gfx[1][np.clip(index, 0, len(gfx[1]) - 1)],
                   gfx[0][np.clip(index, 0, len(gfx[0]) - 1)])
    pix = np.where((entries >> 10 & 1)[..., None, None].astype(bool), pix[..., ::-1], pix)
    pix = np.where((entries >> 11 & 1)[..., None, None].astype(bool), pix[..., ::-1, :], pix)
    slot = (entries >> 12 & 0xF)[..., None, None]
    return pix, palette[slot, pix]


def _ids(rom: bytes, bank: int, number: int) -> np.ndarray:
    """The map's metatile ids as a (height, width) array."""
    meta = {(x, y): block & 0x3FF for x, y, block, _ in tiles._romBlocks(rom, bank, number)}
    width = max(x for x, _ in meta) + 1
    height = max(y for _, y in meta) + 1
    return np.array([[meta[x, y] for x in range(width)] for y in range(height)])


def _art(rom: bytes, bank: int, number: int, ids: np.ndarray) -> np.ndarray:
    """The metatile ids as an RGB image: each block's metatile at 16x16, the top layer's colour 0 letting
    the bottom show through."""
    height, width = ids.shape
    gfx, entries = [], []
    for i, ptr in enumerate(tiles._tilesets(rom, bank, number)):
        compressed, tiles_at, metatiles = _tileset(rom, ptr)
        gfx.append(_gfx(rom, compressed, tiles_at))
        count = tiles.PRIMARY_METATILES if i == 0 else 1024 - tiles.PRIMARY_METATILES
        entries.append(_entries(rom, metatiles, count))
    primary = ids < tiles.PRIMARY_METATILES
    chosen = np.where(primary[..., None], entries[0][np.minimum(ids, tiles.PRIMARY_METATILES - 1)],
                      entries[1][np.clip(ids.astype(np.intp) - tiles.PRIMARY_METATILES, 0, len(entries[1]) - 1)])
    pix, rgb = _tileArt(chosen, gfx, palettes(rom, bank, number))
    bottom, top = rgb[..., :4, :, :, :], rgb[..., 4:, :, :, :]
    # colour 0 is transparent on both field layers, so the palette 0 backdrop (black) shows through
    under = np.where((pix[..., :4, :, :] == 0)[..., None], np.zeros_like(bottom), bottom)
    img = np.where((pix[..., 4:, :, :] == 0)[..., None], under, top)
    pixels = img.reshape(height, width, 2, 2, TILE_PX, TILE_PX, CHANNELS)  # (y, x, qy, qx, py, px, colour)
    return pixels.transpose(0, 2, 4, 1, 3, 5, 6).reshape(height * METATILE_PX, width * METATILE_PX, CHANNELS)


def render(rom: bytes, bank: int, number: int) -> np.ndarray:
    """The map's art as an RGB image, width*16 by height*16 pixels."""
    return _art(rom, bank, number, _ids(rom, bank, number))


_cache: dict[tuple[int, int], bytes] = {}
_lock = threading.Lock()  # one render of a map at a time: two page requests share the bytes


def webp(bank: int, number: int) -> bytes:
    """The map's art as lossless WebP bytes from $ROM, rendered once and kept: the atlas asks for each map on open."""
    with _lock:
        if (bank, number) not in _cache:
            image = cv2.cvtColor(render(tiles._rom(), bank, number), cv2.COLOR_RGB2BGR)
            # Quality 101 is OpenCV's lossless WebP: the same pixels, about a twentieth of the PNG bytes.
            ok, buf = cv2.imencode(".webp", image, [cv2.IMWRITE_WEBP_QUALITY, 101])
            if not ok:
                raise ValueError(f"cv2 could not encode map {bank}-{number} as WebP")
            _cache[bank, number] = buf.tobytes()
        return _cache[bank, number]


_border_cache: dict[tuple[int, int], bytes] = {}


def border(bank: int, number: int) -> bytes:
    """The map's 2x2 border metatiles as a 32x32 PNG: the game tiles them outside the map, so the page can
    extend the map's own terrain past its edge at the map's own pixel size."""
    with _lock:
        if (bank, number) not in _border_cache:
            rom = tiles._rom()
            layout = tiles._u32(rom, tiles._header(rom, bank, number))
            ids = np.frombuffer(rom, "<u2", 4, tiles._u32(rom, layout + 8) - tiles.ROM_BASE)
            image = cv2.cvtColor(_art(rom, bank, number, (ids & 0x3FF).reshape(2, 2)), cv2.COLOR_RGB2BGR)
            ok, buf = cv2.imencode(".png", image)
            if not ok:
                raise ValueError(f"cv2 could not encode the border of map {bank}-{number} as a PNG")
            _border_cache[bank, number] = buf.tobytes()
        return _border_cache[bank, number]
