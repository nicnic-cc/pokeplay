"""One lock around the one emulator: a test run's game and the page's save, load and press never overlap.

The page and the tests both take it, so it lives with the app, not in the test bootstrap. wait=False raises
BlockingIOError while a run holds it; wait=True waits for that run to put the live game back.
"""

import contextlib
import fcntl

LOCK = "/tmp/pp-emulator.lock"  # not a wrapper's flock file: this process would block on its own parent's lock


@contextlib.contextmanager
def emulatorLock(wait: bool = True):
    """Hold the one emulator from the pause until the live game is back; a second run waits here.

    The page's save, load and presses take it too, with wait=False: BlockingIOError while a test run has it."""
    with open(LOCK, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not wait:
                raise
            print("waiting for another test run to put the live game back", flush=True)
            fcntl.flock(f, fcntl.LOCK_EX)
        yield f
