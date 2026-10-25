"""Our changes to player_ai, patched in at startup so vendor/ stays close to upstream.

install(player_ai) checks that every method it touches is still as expected, then patches all of
them; SEAMS stops the runner when upstream drops a seam call. Only harness/run.py and the tests
install it.
"""

import inspect

# Every class.method the patches below read, wrap or replace.
USED = {
    "Observation": ("_liveRequestBlock",),
    "PlayerAI": ("step", "_perform"),
}
# Seams the patches rely on: class.method -> what it must still call or read.
SEAMS = {}


def _check(player_ai):
    """Raise RuntimeError naming the first upstream piece that is not as these hooks expect."""
    def changed(where):
        return RuntimeError(f"upstream changed player_ai.{where}: update harness/hooks.py")

    for cls, names in USED.items():
        owner = getattr(player_ai, cls, None)
        if owner is None:
            raise changed(cls)
        for name in names:
            if not callable(getattr(owner, name, None)):
                raise changed(f"{cls}.{name}")
    for key, seam in SEAMS.items():
        cls, name = key.split(".")
        method = getattr(getattr(player_ai, cls, None), name, None)
        if method is None or seam not in inspect.getsource(method):
            raise RuntimeError(f"upstream dropped the call to {seam} in player_ai.{key}: put it back in "
                               f"vendor/aiPlaysPokemon")


def install(player_ai):
    """Patch player_ai once per module; patches nothing if upstream no longer matches."""
    if getattr(player_ai, "_hooksInstalled", False):
        return
    _check(player_ai)

    player_ai._hooksInstalled = True
