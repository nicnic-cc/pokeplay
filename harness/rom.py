"""The ROM's bytes for the whole process: one cached object per path, and its GBA header."""

from __future__ import annotations

import builtins
import functools
import os

HEADER_SIZE = 0xC0


@functools.cache
def load(path: str) -> builtins.bytes:
    """The ROM at `path`, read once: every caller gets the same bytes object."""
    with open(path, "rb") as f:
        return f.read()


@functools.cache
def bytes() -> builtins.bytes:
    """$ROM's bytes, read once; b"" when $ROM is unset."""
    path = os.environ.get("ROM")
    return load(path) if path else b""


def header(path: str | None = None) -> tuple[builtins.bytes, builtins.bytes]:
    """(game code, version byte) from the file's 0xC0 header, $ROM by default; empty without one."""
    path = path or os.environ.get("ROM")
    if not path:
        return b"", b""
    with open(path, "rb") as f:
        data = f.read(HEADER_SIZE)
    return data[0xAC:0xB0], data[0xBC:0xBD]
