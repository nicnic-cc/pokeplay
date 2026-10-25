"""Our changes to player_ai, patched in at startup so vendor/ stays close to upstream.

install(player_ai) checks that every method it touches is still as expected, then patches all of
them; SEAMS stops the runner when upstream drops a seam call. Only harness/run.py and the tests
install it.
"""

import functools
import inspect

# Every class.method the patches below read, wrap or replace.
USED = {
    "Navigator": ("_boxUp", "_ramPos", "_run", "beatenTrainers"),
    "Actions": ("_worldMark", "_awaitBox", "_menuTap", "_readChoice"),
    "Observation": ("_liveRequestBlock",),
    "PlayerAI": ("step", "_perform", "_record"),
    "Brain": ("__init__", "decide", "_chat"),
}
# Seams the patches rely on: class.method -> what it must still call or read.
SEAMS = {"PlayerAI._log": "self._record("}


class _Spy:
    """Stands in for Brain.client: remembers what Ollama said about the last chat, passes the rest through."""

    def __init__(self, client):
        self._client, self.last = client, {}

    def chat(self, *args, **kwargs):
        reply = self._client.chat(*args, **kwargs)
        self.last = {key: reply.get(key) for key in ("done_reason", "prompt_eval_count", "eval_count")}
        return reply

    def __getattr__(self, name):
        return getattr(self._client, name)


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
    if not hasattr(player_ai, "friendlyMapName"):
        raise changed("friendlyMapName")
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

    PlayerAI, Brain = player_ai.PlayerAI, player_ai.Brain
    brainInit, decide, chat, record = Brain.__init__, Brain.decide, Brain._chat, PlayerAI._record

    @functools.wraps(brainInit)
    def _brainInit(self, *args, **kwargs):
        brainInit(self, *args, **kwargs)
        self.client = _Spy(self.client)
        self.asks = []  # what Ollama said about each ask of this turn's decide

    @functools.wraps(decide)
    def _decide(self, *args, **kwargs):
        self.asks = []
        return decide(self, *args, **kwargs)

    @functools.wraps(chat)
    def _chat(self, messages):
        reply = chat(self, messages)  # a think-fallback calls client.chat twice: one ask, the last answer
        self.asks.append(self.client.last)
        return reply

    @functools.wraps(record)
    def _record(self, obs, report, reply, entry):
        asks = [] if entry["action"].startswith("(harness)") else list(self.brain.asks)  # the safety net asks nothing
        return {**record(self, obs, report, reply, entry), "asks": asks, "reasks": max(len(asks) - 1, 0)}

    Brain.__init__, Brain.decide, Brain._chat, PlayerAI._record = _brainInit, _decide, _chat, _record

    player_ai._hooksInstalled = True
