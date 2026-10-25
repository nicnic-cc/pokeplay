"""Our changes to player_ai, patched in at startup so vendor/ stays close to upstream.

install(player_ai) checks that every method it touches is still as expected, then patches all of
them; SEAMS stops the runner when upstream drops a seam call. Only harness/run.py and the tests
install it.
"""

import functools
import inspect

import follow
import notes
import npcs

# Every class.method the patches below read, wrap or replace.
USED = {
    "Navigator": ("_boxUp", "_ramPos", "_run", "beatenTrainers"),
    "Actions": ("_worldMark", "_awaitBox", "_menuTap", "_readChoice", "goto", "_requireNoDialog"),
    "Observation": ("_liveRequestBlock",),
    "PlayerAI": ("observe", "step", "_perform", "_record", "_objectiveBlock"),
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


UNNOTE = ("unnote", "unnote <words from a note>",
          ("Drop a note you wrote that is no longer true, named by words from it, e.g. `unnote the gym door`. "
           "Every note containing those words goes."))


TALK = ("talk", "talk [person]",
        ("Walk up to someone on screen and talk to them, even while they move: `talk` picks the nearest, "
         "`talk <name>` the one named in PEOPLE NEAR YOU, e.g. `talk scientist`."),
        ("speak",), "overworld")


def _onScreenNames(actions):
    """follow.onScreen with this turn's names for each person."""
    obs = actions.observation
    fix = obs.fix if obs is not None else None
    return follow.onScreen(actions.nav, lambda people, ram: npcs.names(actions.nav, people, ram, fix))


def _makeTalk(player_ai):
    """The talk command: walk to the nearest person on screen, or the one named, and press A (harness/follow.py)."""
    def talk(self, args: list) -> str:
        self._requireNoDialog()
        _, near = _onScreenNames(self)
        if not near:
            raise player_ai.ActionError("nobody is on screen to talk to")
        words = " ".join(args)
        if not words:
            person, label, _ = near[0]
        else:
            hit = player_ai._bestMatch(words, [(label, (p, label)) for p, label, _ in near])
            if hit is None:
                raise player_ai.ActionError(f"nobody on screen is called {words!r}; on screen: "
                                            + ", ".join(dict.fromkeys(label for _, label, _ in near)))
            person, label = hit[1]
        self.lastTarget = label
        return follow.talkTo(self, person, label)

    return talk


def _makeGoto(player_ai):
    """goto to someone on screen follows them where they stand now; anywhere else is upstream's goto."""
    goto = player_ai.Actions.goto

    @functools.wraps(goto)
    def _goto(self, args: list) -> str:
        words = " ".join(args)
        if words:
            self._requireNoDialog()
            _, near = _onScreenNames(self)
            # near-exact only: a place's name must never walk to a person
            hit = player_ai._bestMatch(words, [(label, (p, label)) for p, label, _ in near], cutoff=0.9)
            if hit is not None:
                self.lastTarget = hit[1][1]
                return follow.talkTo(self, *hit[1])
        return goto(self, args)

    return _goto


def _makeUnnote(player_ai):
    """The unnote command: drop the model's notes that contain its words (harness/notes.py)."""
    def unnote(self, args: list) -> str:
        if self.memory is None:
            raise player_ai.ActionError("memory is disabled for this run")
        try:
            return notes.drop(self.memory, " ".join(args))
        except ValueError as exc:
            raise player_ai.ActionError(str(exc)) from exc

    return unnote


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
    for name in ("COMMANDS", "VERB_LOOKUP", "FUZZY_POOL", "friendlyMapName",
                 "WALK_VERBS", "_bestMatch"):
        if not hasattr(player_ai, name):
            raise changed(name)
    for verb, *_ in (UNNOTE, TALK):
        if hasattr(player_ai.Actions, verb) or verb in player_ai.VERB_LOOKUP:
            raise changed(f"Actions.{verb}")
    if any(alias in player_ai.VERB_LOOKUP for alias in TALK[3]):
        raise changed("VERB_LOOKUP")
    for name in ("note", "forget", "notes"):  # player_ai's Memory and renderObjective come from objectives.py
        if not hasattr(player_ai.Memory, name):
            raise changed(f"Memory.{name}")
    if f"{notes.HEADER}\")" not in inspect.getsource(player_ai.renderObjective).replace("'", '"'):
        raise RuntimeError("upstream changed the notes header in objectives.renderObjective: update harness/notes.py")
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

    Memory = player_ai.Memory
    Memory.place = {}  # set each turn by observe below: where a note written now was written
    note = Memory.note

    @functools.wraps(note)
    def _note(self, text, turn=0):
        written = note(self, text, turn)
        if written and self.place:
            notes.stamp(self.data.get("notes", []), written, self.place)
            self.save()
        return written

    Memory.note = _note
    commands = list(player_ai.COMMANDS)  # read at call time; the parser's tables were built at import
    commands.insert(next(i for i, c in enumerate(commands) if c.name == "note") + 1, player_ai.Command(*UNNOTE))
    commands.insert(next(i for i, c in enumerate(commands) if c.name == "goto") + 1, player_ai.Command(*TALK))
    player_ai.COMMANDS = tuple(commands)
    for word, verb in ({"unnote": "unnote", "talk": "talk"} | dict.fromkeys(TALK[3], "talk")).items():
        player_ai.VERB_LOOKUP[word] = verb
        player_ai.FUZZY_POOL.append(word)
    player_ai.WALK_VERBS.add("talk")  # a talk that went nowhere counts toward the stuck check, as goto does

    Actions, PlayerAI = player_ai.Actions, player_ai.PlayerAI
    Actions.unnote = _makeUnnote(player_ai)
    Actions.talk = _makeTalk(player_ai)  # execute runs getattr(actions, verb): no other attribute may take a verb's name
    Actions.goto = _makeGoto(player_ai)

    objectiveBlock = PlayerAI._objectiveBlock

    @functools.wraps(objectiveBlock)
    def _objectiveBlock(self, state):
        text = objectiveBlock(self, state)
        return notes.withNotes(text, notes.block(self.memory, self.turn, self.cfg.noteLimit)) if text else text

    PlayerAI._objectiveBlock = _objectiveBlock

    Brain = player_ai.Brain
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

    observe = PlayerAI.observe

    @functools.wraps(observe)
    def _observe(self):
        obs = observe(self)
        if self.memory is not None:  # after observe: its objective block has advanced the walkthrough
            mapName = player_ai.friendlyMapName(obs.fix["mapName"]) if obs.fix else ""
            self.memory.place = notes.where(mapName, self.book.current(self.memory))
        return obs

    PlayerAI.observe = _observe
    player_ai._hooksInstalled = True
