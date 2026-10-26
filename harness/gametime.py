"""Waits counted in game time, 60 emulated frames a second.

An emulator behind real time (a loaded box) stretches a fade past a wall-clock sleep, and the taps
after it are dropped. The count is mGBA's own (client.frame()), not the game's gMain.vblankCounter2,
which skips frames during some fades.
"""

from __future__ import annotations

import time

FPS = 60
GAME_WAIT_CAP = 4  # a wait gives up after this many times its length in wall time: a frozen emulator


def frame(client) -> int | None:
    """mGBA's frame count, or None: no client, or no answer from it."""
    try:
        return client.frame()
    except (RuntimeError, OSError, ValueError, AttributeError):
        return None


def deadline(client, seconds: float, start: int | None = None):
    """A check that turns true once the game has run `seconds` from frame `start` (default: now).

    Without a frame count it counts wall seconds: giving up at once would turn every poll into one look.
    """
    begun = time.monotonic()
    start = frame(client) if start is None else start
    cap = begun + GAME_WAIT_CAP * seconds + 1
    def expired() -> bool:
        wall = time.monotonic()
        if wall >= cap:
            return True
        now = frame(client) if start is not None else None
        if now is None:
            return wall - begun >= seconds
        return now - start >= seconds * FPS
    return expired


def sleep(client, seconds: float):
    """Sleep until the game has run `seconds`; at full speed, or with no frame count, the plain sleep is all."""
    start = frame(client)
    time.sleep(seconds)
    if start is None:
        return
    expired = deadline(client, seconds, start)
    while not expired():
        time.sleep(1 / FPS)
