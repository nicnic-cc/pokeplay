"""
player_ai.py - the harness that lets a local LLM actually play Pokemon Leaf Green.

This is the top of the stack. Everything below it already works and is left
alone; this file's whole job is to turn the three tool modules into something a
small local model can drive:

    mGBA/mgba_client.py        buttons, screenshots, GAME_STATE
    locationTracking/          where am I, and how do I walk to X
    battle/                    what will each of my moves actually do
    objectives.py              what am I supposed to be doing, and how far in

One turn of the loop is:

    screenshot -> game state -> location fix -> (battle: damage table)
        -> advance the walkthrough if the game says an objective is done
        -> render it all as a compact report -> ask the model
        -> parse one command out of the reply -> execute it -> remember it

Three design notes worth reading before changing anything:

* No JSON tool calling. Gemma's chat template has no tool-call slot, and the
  combination "images + tools" is the least reliable corner of every local
  runtime. So the tool surface is a one-line text grammar (`goto viridian city`,
  `use ember`, `press a 2`) and the parser is deliberately forgiving - it
  fuzzy-matches the verb, fuzzy-matches the argument against the names actually
  on offer this turn, and retries with a correction before it gives up. A 12B
  model gets a grammar right far more often than it gets a JSON schema right.

* The command list in the prompt is generated from the same table that
  dispatches it, and is filtered to what is legal right now (battle commands
  only appear in battle). Documentation that can't drift, and a smaller menu to
  choose from, which is most of the battle with a small model.

* A goal set on the map survives the battle that interrupts it. The report is
  written from the present tense of the screen, and a battle replaces the whole
  screen - so the walk that led into it is remembered separately (Pursuit) and
  shown again in the battle, loudest when the Pokemon on screen is the one the
  player went out to catch. Without that, "catch a pidgey" reliably dies at the
  first wild encounter, which is the one it asked for.

* Progress is measured, never asserted. objectives.json says what "done" means
  for the current objective as a condition over the game state, and the harness
  advances the moment RAM agrees - the model is never asked whether it has
  finished, because a model asked that says yes. What the model does own is
  memories.json, which it writes with `note`, and which is what stops it
  rediscovering the same locked door every twenty turns.

Usage:
    python player_ai.py                 # play: loop until Ctrl-C
    python player_ai.py once            # a single turn, then stop
    python player_ai.py manual          # drive the tool layer by hand, no LLM
    python player_ai.py dry-run         # ask the model, print, execute nothing
    python player_ai.py gui             # play, with a pause/request console
                                         # (operator_gui.py) alongside the terminal
    python player_ai.py --goal "get to Pewter City and beat Brock"
    python player_ai.py --no-objectives # play with no walkthrough at all
"""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import re
import struct
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

HERE = Path(__file__).resolve().parent
for _p in (HERE / "mGBA", HERE / "battle", HERE / "locationTracking"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import dialog
import follow
import game
import httpx
import notes
import npcs
import offmap
import ollama
import rommaps
import teach as teaching
import tiles
from actions import (
    AUTO_A_PRESSES,  # noqa: F401
    BACK_OUT_PRESSES,  # noqa: F401
    BAG_FADE,
    BAG_MENU_DELAY,  # noqa: F401
    BATTLE_FADE,  # noqa: F401
    BATTLE_RESHOW,  # noqa: F401
    BATTLE_WATCH,  # noqa: F401
    BOX_WAIT,  # noqa: F401
    EDGE_WORDS,  # noqa: F401
    INPUT_QUIET,  # noqa: F401
    MAX_PRESSES,  # noqa: F401
    MENU_CLOSE,  # noqa: F401
    MENU_ESCAPE_PRESSES,  # noqa: F401
    MENU_TAP_DELAY,  # noqa: F401
    MENU_TAP_FRAMES,  # noqa: F401
    MOVE_MENU_QUIET,  # noqa: F401
    NO_WILD,
    PAGE_TURN_WAIT,  # noqa: F401
    PALETTE_FADE,  # noqa: F401
    STRUGGLE_TEXT,  # noqa: F401
    SWITCH_WAIT,  # noqa: F401
    TURNED,  # noqa: F401
    YES_NO_LINES,  # noqa: F401
    Actions,
    blockedWords,
)
from battle_ram import (
    ACTION_BAG,  # noqa: F401
    ACTION_FIGHT,  # noqa: F401
    ACTION_NAMES,  # noqa: F401
    ACTION_POKEMON,  # noqa: F401
    ACTION_RUN,  # noqa: F401
    BAG_POCKETS,  # noqa: F401
    BATTLE_CURSORS,  # noqa: F401
    BATTLE_MAIN,  # noqa: F401
    BATTLE_MENUS,  # noqa: F401
    BATTLE_MOVED,  # noqa: F401
    BATTLE_PARTY_ORDER,  # noqa: F401
    BATTLE_SAID,  # noqa: F401
    BATTLE_SCRIPT_AT,  # noqa: F401
    BATTLE_TYPE_FLAGS,  # noqa: F401
    BATTLE_TYPE_SAFARI,  # noqa: F401
    BATTLE_YES_NO,  # noqa: F401
    BATTLER_PARTY_INDEX,  # noqa: F401
    BATTLER_STATUS2,  # noqa: F401
    CHANGE_QUESTION,  # noqa: F401
    EFFECT_CONFUSION,  # noqa: F401
    EFFECT_CURES,  # noqa: F401
    EFFECT_DATA_START,  # noqa: F401
    EFFECT_FRIENDSHIP,  # noqa: F401
    EFFECT_HEAL_HP,  # noqa: F401
    EFFECT_LOVE,  # noqa: F401
    EFFECT_REVIVE,  # noqa: F401
    EFFECT_STATUS,  # noqa: F401
    FIELD_SCREENS,
    INTRO_SPEECH,  # noqa: F401
    ITEM_EFFECT_COUNT,  # noqa: F401
    ITEM_EFFECT_SEARCH,  # noqa: F401
    ITEM_POTION,  # noqa: F401
    NOTHING_USED,  # noqa: F401
    OPEN_PARTY_SCREEN,  # noqa: F401
    PARTY_ACTION_SEND_OUT,  # noqa: F401
    PARTY_MENU_ACTION,  # noqa: F401
    PARTY_SCREEN,  # noqa: F401
    PARTY_SCREEN_OPTIONAL,  # noqa: F401
    PAUSE_UNTIL_PRESS,  # noqa: F401
    POTION_EFFECT,  # noqa: F401
    SAFARI_ACTIONS,  # noqa: F401
    SAFARI_COUNTS,  # noqa: F401
    SAFARI_VERBS,  # noqa: F401
    SEND_OUT_HINT,  # noqa: F401
    STATUS2_CONFUSION,  # noqa: F401
    STATUS2_INFATUATION,  # noqa: F401
    YESNOBOX,  # noqa: F401
    battleChoice,  # noqa: F401
    battleMenu,
    battleOrder,  # noqa: F401
    beyondSafariSteps,
    changeOffer,
    fieldOrderParty,
    fieldSlots,
    foeConfused,
    foeSeeded,
    hasPokedex,
    itemUseLine,
    kantoCount,
    medicineNeed,  # noqa: F401
    medicineTargets,  # noqa: F401
    nextFoe,
    ownedSpecies,
    partyMenuLine,  # noqa: F401
    partySubmenu,
    ramBox,
    readItemEffects,
    safariBattle,
    safariCounts,
    seenSpecies,
    sendOutMenu,
    slotOut,  # noqa: F401 - tests import it from player_ai
)
from brain import (
    MODEL_TIMEOUT,
    SYSTEM_PROMPT,  # noqa: F401
    Brain,
)
from commands import (
    ACTION_RE,  # noqa: F401
    CLEAN_RE,  # noqa: F401
    COMMANDS,  # noqa: F401
    CONTEXT_REFUSALS,  # noqa: F401
    DIRECTIONS,  # noqa: F401
    FUZZY_POOL,  # noqa: F401
    NO_FUZZY,  # noqa: F401
    VERB_LOOKUP,  # noqa: F401
    ActionError,
    Command,  # noqa: F401
    _isPlaceholder,  # noqa: F401
    _parseLine,  # noqa: F401
    parseCommand,
)
from damage_calc import GameData, Pokemon
from doubles import battlers, bestTargets, picks, printDouble
from heal import (
    HEAL_HP_FRACTION,  # noqa: F401
    HEAL_PP_FRACTION,
    PPWatcher,
    healReasons,
    hpHurt,
    shopFixes,
)
from live_calc import (
    Session,
    Snapshot,
    build_rows,
    ko_text,
    move_names,
    print_matchup,
)
from matching import (
    _OFFSET,  # noqa: F401
    LOOSE_MATCH,  # noqa: F401
    ORDINALS,  # noqa: F401
    _bestMatch,
    _compass,  # noqa: F401
    _cutOff,
    _fromPlayer,  # noqa: F401
    _heading,
    _menuWords,  # noqa: F401
    _nameParts,
    _norm,
    _numbersClash,  # noqa: F401
    _openGround,
    _parts,
    _pickNear,  # noqa: F401
    _sharingAWord,  # noqa: F401
    _spans,  # noqa: F401
    _tokens,  # noqa: F401
    friendlyMapName,
    splitAim,
)
from matchup import (
    ELITE_CHAIN,
    MAX_LEVEL_SEARCH,
    VERDICT_LABEL,
    Combatant,
    Roster,
    assess,
    assessChain,
    bagCures,
    bagHeals,
    chainLevelsNeeded,
    levelsWay,
    openerNow,
    trainerHeals,
    waysToReady,
    wayText,
)
from matchup import (
    summarize as summarizeReadiness,
)
from mgba_client import MGBAClient, MGBAError
from move_learn import (
    EFFECT_CONFUSE,
    EFFECT_LEECH_SEED,
    MAJOR_STATUS_EFFECTS,
    STATUS_IMMUNE_TYPES,
    STATUS_WORDS,
    LearnError,
    MoveBook,
    battlePages,
    battleText,  # noqa: F401
    pendingLearn,
)
from move_learn import (
    rank as rankLearn,
)
from move_learn import (
    report as learnReport,
)
from naming_screen import currentName
from naming_screen import isOpen as namingScreenOpen
from navigator import DYNAMIC_WARP, Navigator
from objectives import (
    Memory,
    ObjectiveBook,
    isSatisfied,
    mapKey,
    readSetFlags,
    readVars,
    renderObjective,
)
from observation import (
    DIALOG_TEXT_CAP,  # noqa: F401
    EXIT_CATEGORY,
    EXIT_HOPS,
    FIELD_MENUS,
    MENU_ESCAPE_TURNS,
    NOT_BEEN,  # noqa: F401
    Observation,
    worthABall,
)
from offmap import INTRO_RAM, ramOf
from pathfinder import BLOCKED, RETURN_TARGET
from pursuit import (
    DONE_STATUSES,
    FAILED_STATUSES,
    INTENT_VERBS,
    PACING_VERBS,
    Pursuit,
    _moveKey,
)

if TYPE_CHECKING:
    from operator_inbox import OperatorInbox

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


@dataclass
class Config:
    """Everything tunable in one place (the old TODO's yaml file, in Python)."""

    model: str = "gemma4:12b"
    ollamaHost: str | None = None       # None = ollama's own default
    modelTimeout: float = MODEL_TIMEOUT   # seconds before an unanswered call ends the run
    mgbaHost: str = "127.0.0.1"
    mgbaPort: int = 54321

    screenshotPath: Path = HERE / "screenshot.png"
    sendImage: bool = True

    temperature: float = 0.6
    numPredict: int = 200
    keepAlive: str = "30m"              # keep the model resident between turns
    # Gemma 4 is a thinking model, and left to itself it spends the whole token
    # budget reasoning and returns an empty message - the answer never arrives.
    # Thinking off is both the reliable setting and the honest one for a local
    # model on a laptop: a turn should cost seconds, not a minute of monologue.
    think: bool | str = False           # a model that takes levels: "low", "medium", "high"

    historyLength: int = 6              # recent action/result pairs in the prompt
    # A battle and the walk that led into it are two different stories, and the
    # history is split between them (see Observation._history). This is how much
    # of the *other* one is still shown: enough to remember why you are here,
    # not enough to drown the six lines that are about right now.
    recallLength: int = 3
    destinationLimit: int = 10          # walkable places listed per turn
    showDestinations: bool = True
    noteLimit: int = 6                  # remembered notes shown per turn
    reviewEvery: int = 40               # turns on an objective with no new map entered before one asks for a note; 0: never
    bagLimit: int = 8                   # items listed per pocket, in battle

    # A walking goal outlives the turn that set it (see Pursuit). This is how
    # long before one is assumed abandoned rather than forgotten - long enough
    # to survive a gym, short enough that a hunt given up on twenty minutes ago
    # is not still being nagged about.
    pursuitTimeout: int = 60

    objectivesPath: Path = HERE / "objectives.json"
    memoriesPath: Path = HERE / "memories.json"
    useObjectives: bool = True
    # Doing the same thing this many times with the same result is the loop the
    # objectives are meant to break; say so in the prompt when it happens.
    repeatAlert: int = 3
    # The same game words (sameAnswer) or the same refused step (sameRefusal)
    # this many times in this many turns, whatever the commands.
    answerRepeats: int = 4
    answerWindow: int = 20

    # Text-box handling, from RAM (ramBox).
    detectDialog: bool = True
    moveBudget: int = 300               # navigator step budget per goal
    parseRetries: int = 2               # re-asks before falling back
    turnDelay: float = 0.4              # pause between turns, seconds

    goal: str = ""
    logPath: Path | None = None
    # legacy: Lua decodes. shadow: Lua drives and Python decodes beside it, parity.jsonl logging where they differ.
    # new: Python drives once observe reads the snapshot; it needs every game.SECTIONS in MIGRATED.
    gameBackend: str = "legacy"


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


class _CachedState:
    """Hands live_calc's Snapshot the GAME_STATE we already fetched this turn.

    Snapshot.capture() wants a client so it can call game_state(); giving it one
    that just replays a dict keeps the battle report free of a second round trip
    without forking any of live_calc's reshaping logic.
    """

    def __init__(self, raw: dict):
        self._raw = raw

    def game_state(self) -> dict:
        return self._raw


def _captureText(fn, *args, **kwargs) -> str:
    """Run a print-based renderer and return what it printed.

    live_calc's print_matchup() is the exact battle table a human reads at the
    REPL, tuned over a lot of real fights. Reimplementing it to return a string
    would mean maintaining two copies that slowly disagree.
    """
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        fn(*args, **kwargs)
    return sink.getvalue().rstrip()


# Commands that walk the player.
WALK_VERBS = {"move", "goto", "talk", "examine", "heal", "train", "catch", "collect"}


def repoCommit() -> str | None:
    """The repo's short HEAD for the run log, "-dirty" after it when tracked or new files differ; None if git can't say.

    Read once at start: the code a turn ran is what was loaded then. Without it the trace ties a fix to a turn only by clock time."""
    try:
        git = ["git", "-C", str(HERE.parent)]
        head = subprocess.run([*git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10, check=True)
        status = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return head.stdout.strip() + ("-dirty" if status.stdout.strip() else "")


def _ramTuple(state: dict) -> tuple | None:
    player = state.get("player") or {}
    values = (player.get("map_bank"), player.get("map_number"),
             player.get("x"), player.get("y"))
    return None if any(v is None for v in values) else values


def _partyWiped(state: dict) -> bool:
    """True once every non-egg party member is at 0 HP.

    The blackout's text is no field message box, and it can run with
    in_battle already back to False - so the box test can miss it and hand
    the model an ordinary overworld report while the game is ignoring
    everything except A. Party HP is the one signal that sequence cannot
    hide from, and it is self-clearing, since a blackout always ends with a
    full heal.
    """
    party = [m for m in (state.get("party") or []) if not m.get("is_egg")]
    return bool(party) and all(int(m.get("hp") or 0) <= 0 for m in party)


# How observe starts the sentences it writes into dialogText when the game shows none of its own, and what NOTE
# says instead (None: the sentence itself). Its "nothing else can happen" alone had the model `wait` a dozen turns.
HARNESS_BOX = {"Your Pokemon have all fainted.": "Your Pokemon have all fainted. Press A to move the game's messages on "
                                                  "until you are back at a Pokemon Center: waiting does not move them."}


def _boxToNote(obs) -> None:
    """The harness's own sentence goes to NOTE, so the box block's "It says:" quotes only the game."""
    start = next((s for s in HARNESS_BOX if obs.dialogText.startswith(s)), None)
    if start is not None:
        obs.note = " ".join(n for n in (HARNESS_BOX[start] or obs.dialogText, obs.note) if n)
        obs.dialogText, obs.dialogTextLive = "", False


def _ballCount(state: dict) -> int:
    """How many Poke Balls of any kind are in the bag.

    Counted rather than listed because the only decision it feeds is "can you
    catch anything at all", and a model told it has three balls behaves the
    same as one told it has three Great Balls and a Poke Ball.
    """
    pocket = ((state.get("bag") or {}).get("poke_balls")) or []
    return sum(int(item.get("quantity") or 0) for item in pocket
               if "ball" in str(item.get("name", "")).lower())



# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------

class Watcher:
    """What PlayerAI tells whoever drives it, at fixed points of a turn.

    These defaults do nothing; run.py's Runner passes its own
    (PlayerAI.watcher) to show the turn on the page and age the request.
    """

    def turnStarted(self):
        """step() begins."""

    def turnEnded(self):
        """step() is over, also when it raised."""

    def moving(self, verb: str, args: list):
        """_perform is about to play the command."""

    def observing(self):
        """observe() begins, before it reads the inbox."""

    def observed(self, obs):
        """observe() is done; obs is what the report is rendered from."""

    def requestBlock(self, text: str) -> str:
        """The report's block for the operator's request."""
        return "\n".join([
            "SOMETHING JUST CAME IN",
            f'  "{text}"',
            ("  This is more urgent than the objective below - work on it now. "
            "If it isn't possible from where you are, say why with `note` and "
            "go back to the objective.")])



# The game's words in a result: a box up now, or pages a press read. Not battle text: a battle repeats its lines.
_ANSWER = re.compile(f'(?:{re.escape(dialog.SAYS)}|{re.escape(dialog.SAID)})("[^"]*"(?: / "[^"]*")*)')


def sameAnswer(history: list, window: int, repeats: int) -> str:
    """The fact that the game gave the same words repeats times or more in the last window turns, out of battle.

    The other alerts need the same command again, but each can in Vermilion Gym was a different command with the
    same answer, for 228 turns. Fact only, never what to do: fair information."""
    recent = history[-window:]
    said = [(e["action"], m.group(1)) for e in recent
            if not e.get("inBattle") and (m := _ANSWER.search(e.get("result") or ""))]
    words, count, by = _mostRepeated(said)
    if count < repeats:
        return ""
    return f"The game has answered {words} {count} times in your last {len(recent)} turns, to {by}."


def waysOff(destinations: list, limit: int = 3) -> str:
    """The nearest exits of this map as a fact, so a loop alert also says where the model can walk instead.

    A model stuck on a boulder never read the exit lines in PLACES, so it never left to reset the floor."""
    exits = sorted((e for e in destinations if e.get("category") == EXIT_CATEGORY and e["found"]),
                   key=lambda e: e["steps"])[:limit]
    return ("Exits you can walk to from here: " + ", ".join(f"{e['name']} ({e['steps']} steps)" for e in exits)
            + ".") if exits else ""


def sameRefusal(history: list, window: int, repeats: int) -> str:
    """The fact that one step was refused repeats times or more in the last window turns, whatever the commands.

    In the Game Corner `move right 1`, `move right 4`... bumped one slot machine 136 times: no two commands matched."""
    recent = history[-window:]
    refused = [(e["action"], e["refused"]) for e in recent if e.get("refused")]
    step, count, by = _mostRepeated(refused)
    if count < repeats:
        return ""
    mapName, tile, direction = step
    return (f"A step {direction.lower()} from tile {tile} on {mapName} has been refused {count} times "
            f"in your last {len(recent)} turns, to {by}.")


def _mostRepeated(pairs: list) -> tuple:
    """Of (command, outcome) pairs: the commonest outcome, its count, and how many commands gave it, as words."""
    if not pairs:
        return None, 0, ""
    outcome, count = Counter(o for _, o in pairs).most_common(1)[0]
    commands = len({a for a, o in pairs if o == outcome})
    return outcome, count, "the same command" if commands == 1 else f"{commands} different commands"


def loopAlert(history: list, cfg, oscillation: str = "") -> str:
    """The overworld loop facts both the report and the open-ground guard read, in one place."""
    recent = history[-cfg.repeatAlert:]
    if len(recent) >= cfg.repeatAlert and all(
            e["action"] == recent[0]["action"] and e["result"] == recent[0]["result"] for e in recent):
        return (f"you have done `{recent[0]['action']}` {len(recent)} times in a "
                f"row and nothing changed. Do something different - a "
                f"different direction, a different command, or `note` what "
                f"is blocking you.")
    return (oscillation or sameAnswer(history, cfg.answerWindow, cfg.answerRepeats)
            or sameRefusal(history, cfg.answerWindow, cfg.answerRepeats))


_WALK_WORDS = {"up": "north", "down": "south", "left": "west", "right": "east"}
_HEADING_WORDS = {"north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest"}


def _walkHeading(word: str) -> str:
    """A walk word as a PLACES heading, or '' when it names no direction."""
    word = word.lower()
    return _WALK_WORDS.get(word, word if word in _HEADING_WORDS else "")


def _commandHeading(action: str) -> str:
    """The direction a move or open-ground goto walks, or '' for any other command."""
    match = re.match(r"goto (?:open ground )?([a-z]+)", action, re.IGNORECASE)
    if action.startswith("move "):
        return _walkHeading(action.split()[1])
    return _walkHeading(match.group(1)) if match else ""


def loopDirections(history: list, cfg, oscillation: str = "") -> set[str]:
    """Headings the current loop warns about; '' means no heading can be told apart from it."""
    if not loopAlert(history, cfg, oscillation):
        return set()
    recent = history[-cfg.repeatAlert:]
    if len(recent) >= cfg.repeatAlert and all(
            e["action"] == recent[0]["action"] and e["result"] == recent[0]["result"] for e in recent):
        head = _commandHeading(recent[0]["action"])
        return {head} if head else {""}
    if oscillation:
        steps = [e for e in history if not e.get("inBattle")][-(2 * cfg.repeatAlert):]
        headings = {_commandHeading(e["action"]) for e in steps}
        return {""} if "" in headings else headings
    if sameAnswer(history, cfg.answerWindow, cfg.answerRepeats):
        return {""}
    refused = [(e["action"], e["refused"]) for e in history[-cfg.answerWindow:] if e.get("refused")]
    step, _count, _by = _mostRepeated(refused)
    head = _walkHeading(str(step[2])) if step else ""
    return {head} if head else {""}


# The game's own line at a trainer battle's end (LeafGreen v1.1), kept whole in the result by the battle quote.
_LOST = re.compile(r'"Player lost against ([^"]+?)!"')
_WON = re.compile(r'"Player defeated ([^"]+?)!"')
_ATTACKING = re.compile(r"attacking with (.+?) \(move slot")
OPENER_TRIES = 2  # a sleep or seed move named this often on one foe is left out of its plan: misses add up


def partyAtStart(party: list, watcher: PPWatcher) -> list:
    """Each member's HP and the moves under half their PP, as the LOST BATTLES block states them.

    Only the moves the HEALING block would flag: four moves on six members would bury the one that ran dry."""
    out = []
    for mon in party or []:
        if mon.get("is_egg"):
            continue
        nick, species = mon.get("nickname") or "", mon.get("species") or "?"
        low = []
        for move in mon.get("moves") or []:
            full = watcher.maxFor(mon, move) or 0
            pp = int(move.get("pp") or 0)
            if move.get("name") and (pp <= 0 or (full and pp < full * HEAL_PP_FRACTION)):
                low.append([move["name"], pp, full])
        out.append({"name": f"{nick} ({species})" if nick and nick != species else species,
                    "hp": int(mon.get("hp") or 0), "max_hp": int(mon.get("max_hp") or 0), "low": low})
    return out


def recordLosses(losses: dict, result: str, turn: int, party: list, start: list | None = None) -> None:
    """Count the losses to each trainer until the player beats them, with the party's levels at the last one.

    start is partyAtStart for that fight. A record from before it was kept has none."""
    for name in _WON.findall(result or ""):
        losses.pop(name, None)
    for name in _LOST.findall(result or ""):
        entry = losses.setdefault(name, {"n": 0})
        entry.pop("start", None)  # the last loss's, never an older fight's
        entry.update(n=entry["n"] + 1, turn=turn, levels=[p.get("level") or 0 for p in party],
                     time=datetime.now().isoformat(timespec="seconds"))  # a Load drops the losses after its save
        if start:
            entry["start"] = start


def _startedWith(start: list) -> str:
    parts = []
    for mon in start:
        facts = [f"{mon['hp']}/{mon['max_hp']} HP"]
        facts += [f"{name} {pp}/{full} PP" if full else f"{name} {pp} PP" for name, pp, full in mon["low"]]
        parts.append(f"{mon['name']}: {', '.join(facts)}.")
    return "When that fight began, " + " ".join(parts)


def lossPush(entry: dict, party: list, verdict: str | None, checkable: bool = True) -> str:
    """What the loss to one trainer still calls for: train, heal, healgo (heal, then goto), go (goto), check or none.

    verdict is READINESS for that trainer, None where the calculator has none (only the objective's trainer has).
    checkable: `check` accepts the trainer. A grunt has no recorded team, so there is nothing to push."""
    weaker = sum(p.get("level") or 0 for p in party) <= sum(entry.get("levels") or [])
    hurtNow = hpHurt(party)
    if weaker:
        return "train"
    if entry.get("start") and hpHurt(entry["start"]) and hurtNow:
        return "heal"
    if verdict is None:
        return "train" if hurtNow else "check" if checkable else "none"
    if verdict != "ready":
        return "train"
    return "healgo" if hurtNow else "go"


def trainCommand(party: list, slot: int | None = None) -> str:
    """`train`, or `train <slot>`: the 1-based slot READINESS names, else the weakest member who has not fainted.

    Only the lead earns XP. A named slot that cannot fight falls back to the weakest, as `train` would refuse it."""
    alive = [(p.get("level") or 0, i) for i, p in enumerate(party) if (p.get("hp", 1) or 0) > 0 and not p.get("is_egg")]
    named = [i for _, i in alive if slot and i == slot - 1]
    index = named[0] if named else min(alive)[1] if alive else 0
    return f"train {index + 1}" if index else "train"


def lossBlock(losses: dict, party: list, verdicts: dict | None = None, checkable: set | None = None,
              wild=None, slots: dict | None = None) -> str:
    """Out of battle, every trainer not yet beaten since a loss, with what is still wrong since.

    The model healed and walked straight back to Erika at the same levels, and the READINESS line still said READY:
    nothing in the report said it had just lost. It also kept training after a loss it had since fixed (Koga, hurt
    when it lost), because the block never stopped saying train. verdicts: READINESS per lowercased trainer name.
    checkable: the lowercased names `check` accepts, None for all. wild: asked only before a train push, whether
    `train` can reach wild Pokemon from here: in the locked Elite Four rooms it refused six times in a row.
    slots: READINESS's levels way slot per lowercased trainer name, so the push and that line name one member."""
    if not losses:
        return ""
    now = [p.get("level") or 0 for p in party]
    lines = ["LOST BATTLES"]
    trainable = None
    for name, e in losses.items():
        then = e.get("levels") or []
        n = e["n"]
        fact = (f"You lost to {name} on turn {e['turn']}." if n == 1
                else f"You have lost to {name} {n} times, the last on turn {e['turn']}.")
        levels = f"Your party's levels then: {', '.join(map(str, then))}. Now: {', '.join(map(str, now))}."
        if sum(now) <= sum(then):
            levels += " No levels gained since."
        if e.get("start"):
            levels += " " + _startedWith(e["start"])
        kind = lossPush(e, party, (verdicts or {}).get(name.lower()), checkable is None or name.lower() in checkable)
        train = trainCommand(party, (slots or {}).get(name.lower()))
        if kind == "train" and trainable is None:
            trainable = wild is None or wild()
        if kind == "heal":
            push = "You went in hurt last time and are hurt again: `heal`, then go back."
        elif kind == "healgo":
            push = f"You are stronger now, but the party is hurt: `heal`, then `goto {name}`."
        elif kind == "go":
            push = f"You are stronger and healed now: `goto {name}`."
        elif kind == "none":
            push = "You are stronger and healed now."
        elif kind == "check":
            push = f"You are stronger and healed now. `check {name}` to see whether you can take them."
        elif not trainable:
            push = f"{NO_WILD[0].upper()}{NO_WILD[1:]}, so `train` has to wait until you are out."
        elif n == 1:
            push = f"Train with `{train}` before you go back."
            if sum(now) <= sum(then):
                push = ("The same party will most likely lose the same way. " + push + " A READINESS line is the "
                        "calculator's guess, and this loss is what happened.")
        elif n == 2:
            push = (f"Do not challenge {name} again yet. Train with `{train}` until every Pokemon is clearly "
                    f"higher than at the last loss.")
        else:
            push = (f"STOP GOING BACK TO {name}. {n} tries at these levels have all failed. Train with `{train}` "
                    f"for several levels per Pokemon, or catch something stronger, before you fight {name} again.")
        lines.append(f"  {fact} {levels}\n  {push}")
    return "\n".join(lines)


class PlayerAI:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        if cfg.gameBackend == "new":
            game.require_migrated()
        print(f"Connecting to mGBA at {cfg.mgbaHost}:{cfg.mgbaPort} ...")
        self.client = MGBAClient(host=cfg.mgbaHost, port=cfg.mgbaPort)
        self.client.ping()

        # One client, shared by everything: the navigator's step verification,
        # the battle snapshot and our own screenshots all talk over the same
        # socket, so nothing can observe a different frame than anything else.
        self.nav = Navigator(client=self.client)
        self.maps = rommaps.need()
        self._lastHideFlag = self.maps.lastFlag
        self._save: tuple[set, dict] = (set(), {})  # the set flags and the save's vars, as observe() last read them
        self.battle = Session(data=GameData.load())
        self.roster = Roster.load()
        self.brain = Brain(cfg)

        self.book = (ObjectiveBook.load(cfg.objectivesPath)
                     if cfg.useObjectives else ObjectiveBook())
        self.memory = Memory.load(cfg.memoriesPath)
        self.actions = Actions(self.nav, cfg, memory=self.memory,
                               roster=self.roster, data=self.battle.data)

        # Turns continue across runs, so "you have been on this objective for
        # 40 turns" survives a restart - which is exactly when it matters.
        self.turn = int(self.memory.data.get("turns_played") or 0)
        self.commit = repoCommit()
        # Same reasoning as the turn counter: a hunt is exactly the sort of
        # thing an operator restarts the harness in the middle of, and coming
        # back with no idea why the player is standing in a field of grass is
        # the bug this whole mechanism exists to fix.
        self.pursuit = Pursuit.fromDict(self.memory.data.get("pursuit"))
        self.history = []
        self._readinessCache = {}
        self._foeKey: tuple | None = None   # the foe the last battle report showed, by species and level
        self._openerTries: dict = {}        # (foe key, move) -> times the model used it, this battle
        self._chainCache = {}
        # PP maxima are learned by watching, not read - see PPWatcher. It only
        # ever grows, so folding every turn's party into it is the whole job,
        # and the marks ride in memory so a restart doesn't unlearn them.
        self._pp = PPWatcher.fromDict(self.memory.data.get("pp_seen"))
        self._menuTurns = 0         # observations in a row on a full screen over the map
        self._failNote = ""         # _recordMove: this turn's command has failed here before
        self._nurseHeals = None     # _readHeals: the game's count at the last observation, None until one is read
        # Set after a `use`, per battler, checked on the next observation: the battle cursor
        # trick is the one assumption in here the game could still surprise us
        # on, so it gets verified against the PP that actually moved.
        self._pendingMove = None
        # And for `forget`, which has no undo at all - see _checkPendingForget.
        self._pendingForget = None
        # The ROM's move table and learnsets, for the level-up prompt. Optional
        # on purpose: it is one `python battle/rom_dump.py` away, and a run that
        # has not done that should still play, just without the advice.
        try:
            self.moveBook = MoveBook.load()
        except (LearnError, OSError, ValueError) as exc:
            self.moveBook = None
            print(f"move-learn advice disabled: {exc}")
        self.actions.moveBook = self.moveBook
        self._loadAddresses()

        # Set by main() when running in `gui` mode: an operator_inbox.OperatorInbox
        # shared with the Tkinter console. None everywhere else, so run()/observe()
        # behave exactly as before when nothing is watching.
        self.inbox: OperatorInbox | None = None
        self.watcher = Watcher()
        # The last report rendered in step(), so the feasibility worker can
        # judge a request against real game state without touching the mGBA
        # socket from its own thread (that socket belongs to this one).
        self.lastReport = ""
        # The snapshot observe() built this turn when Python drives; None under legacy, which reads GAME_STATE.
        self._snapshot: game.GameSnapshot | None = None
        # The last observation's battle flag, so /status can hide stuck counts mid-fight.
        self.inBattle = False

    def close(self):
        self.nav.close()

    def __enter__(self):
        return self

    def __exit__(self, excType, exc, tb):
        self.close()
        return False

    def _loadAddresses(self):
        """Register gStringVar4/gTasks if discover.py has found them before.

        Optional: without them SCREEN just omits dialog_text, and the box's
        words come only from the page drawn in it (menus.boxText).
        """
        path = HERE / "mGBA" / "addresses.json"
        if not path.exists():
            print("No mGBA/addresses.json - dialog text won't be in the report. "
                  "Run `python mGBA/discover.py` to add it.")
            return
        try:
            self.client.load_addrs(json.loads(path.read_text(encoding="utf-8")))
            print(f"Registered saved addresses from {path.name}")
        except (ValueError, MGBAError, OSError) as exc:
            print(f"Could not register saved addresses: {exc}")

    # ---- observation ------------------------------------------------------

    def _syncLegacyMap(self):
        """Read the set flags and vars, then put the planner's grids in step with the game."""
        try:
            client = self.nav.client
            flags = {int(f, 16) for f in client.flags(0, self._lastHideFlag).get("set", [])}
            saveBlock = int.from_bytes(client.peek(offmap.SAVE_BLOCK1_PTR, 4), "little")
            raw = client.peek(saveBlock + rommaps.VARS_AT, 0x200)
            self._syncMap(flags, {0x4000 + i: v for i, v in enumerate(struct.unpack("<256H", raw))}, saveBlock)
        except (MGBAError, ConnectionError, ValueError, struct.error):
            pass  # unread flags or vars: keep the last view, as the planner did before

    def _syncMap(self, flags: set, save: dict, saveBlock: int):
        """Keep _save and the planner's grids in step with the game's flags, vars and live map."""
        self._save = flags, save
        try:
            client = self.nav.client
            self.maps.show(self.nav.pf, flags, save, tiles.readLive(client, saveBlock, self.maps.rom),
                           tuple(client.peek(saveBlock + DYNAMIC_WARP, 2)))
        except (MGBAError, ConnectionError, ValueError, struct.error):
            pass  # unread live map: keep the last view, as the planner did before

    def observe(self) -> Observation:
        """One snapshot (new) or the legacy reads, then every sensor and the report's blocks."""
        self.watcher.observing()
        snapshot = None
        if self.cfg.gameBackend == "new":
            snapshot = game.read(self.client, rom=self.maps.rom)
            saveBlock = int.from_bytes(self.client.peek(offmap.SAVE_BLOCK1_PTR, 4), "little")
            # once a turn, before places: hide flags change by script (a pickup, an event), not mid-walk
            self._syncMap({flag for flag in snapshot.flags if flag <= self._lastHideFlag}, dict(snapshot.vars),
                          saveBlock)
            state = game.state_view(snapshot)
            screen = game.screen_view(snapshot)
        else:
            self._syncLegacyMap()
            state = self.client.game_state()
            screen = {}
            try:
                screen = self.client.screen()
            except MGBAError:
                pass   # SCREEN needs a GBA game loaded; not worth failing a turn over
        self._snapshot = snapshot
        self.client.screenshot(str(self.cfg.screenshotPath))

        inBattle = bool(state.get("in_battle"))
        self.inBattle = inBattle
        if inBattle:
            try:
                fieldOrderParty(self.client, state, battleMenu(screen.get("callback2")))
            except (MGBAError, ValueError):
                pass  # unread order: the party as read, as before
        obs = Observation(turn=self.turn, state=state, fix=None, screen=screen,
                          inBattle=inBattle,
                          screenshotPath=self.cfg.screenshotPath)
        try:
            obs.safari = safariCounts(self.client)
            obs.safariBattle = inBattle and safariBattle(self.client)
        except (MGBAError, ValueError, IndexError):
            pass  # unread: an ordinary battle and no Safari, as before
        obs.sendOut = inBattle and sendOutMenu(self.client, battleMenu(screen.get("callback2")))
        if obs.sendOut:
            try:
                out = fieldSlots(self.client, state)
            except (MGBAError, ValueError, IndexError):
                out = set()  # a fainted one out is left off by its HP anyway
            obs.sendOutAble = tuple(
                f"{pk.get('nickname') or pk.get('species')} ({pk.get('species')}) {pk['hp']}/{pk.get('max_hp')}"
                for i, pk in enumerate(state.get("party") or []) if i not in out and pk.get("hp", 0) > 0)
        # The keyboard screen has its own callback2.
        obs.namingOpen = namingScreenOpen(screen)
        if obs.namingOpen:
            obs.namingSoFar = currentName(self.client) or ""
        obs.menuScreen = self._menuScreen(screen, state, inBattle, obs.namingOpen)
        self._checkDialog(obs, state, screen, inBattle)
        if inBattle:
            obs.changeOffer = changeOffer(self.client, battleMenu(screen.get("callback2")))
            if obs.changeOffer == "question" and not obs.choiceOpen:
                obs.changeOffer = ""  # still printing: no YES/NO to answer yet
            obs.nextFoe = nextFoe(self.client) if obs.changeOffer else ""
        if obs.menuScreen:
            # A full screen's own menus (its YES/NO too) are no text box.
            obs.dialogOpen = obs.choiceOpen = False
            obs.noDialogNotice = ""
        elif not inBattle and not obs.namingOpen and self.nav.controlsLocked() and (obs.dialogOpen or self.nav.lockHolds()):
            # The lock holds the player with no box drawn while a field menu is up (START, the PC's).
            obs.held = not obs.dialogOpen
            obs.dialogOpen = True
            obs.noDialogNotice = ""
            if obs.held:  # gStringVar4 is no box's words here, but a menu's help may be drawn in the box
                obs.dialogText, obs.dialogTextLive = dialog.drawn(self.client), False
        # a box the game drew, before the overrides below guess one: a held menu and a guess are no talk
        boxDrawn = obs.dialogOpen and not obs.held
        if not inBattle and not obs.namingOpen and not obs.menuScreen:
            obs.menu = self.actions._readMenu(inBattle)
        obs.partyMenu = partySubmenu(self.client, screen.get("callback2"))
        obs.itemUse = itemUseLine(self.client, screen.get("callback2"), state) or ""
        # Counted through the PC's own menu: the box and it hand the player back and forth.
        self._menuTurns = self._menuTurns + 1 if obs.menuScreen or obs.held or obs.menu else 0

        # Overrides whatever the box test and in_battle just decided - see
        # _partyWiped for why the box test cannot see this one.
        if _partyWiped(state):
            obs.dialogOpen = True
            if not obs.dialogText:
                obs.dialogText = ("Your Pokemon have all fainted. The game is "
                                  "ending the battle and carrying you back to "
                                  "a Pokemon Center - nothing else can happen "
                                  "until that finishes.")
                obs.dialogTextLive = True

        if self.inbox is not None:
            request = self.inbox.request
            obs.liveRequest = request.text if request is not None else ""
            obs.requestBlock = self.watcher.requestBlock(obs.liveRequest) if obs.liveRequest else ""

        # Objectives first: the current one decides which destinations are worth
        # showing, so it has to be settled before the survey is filtered.
        entered = self.nav.takeEntered()
        obs.objectiveText = self._objectiveBlock(state, [e.map for e in entered])
        if self.memory is not None:  # after the sync, which drops the record on a new save
            real = [e for e in entered if mapKey(e.map) != f"{INTRO_RAM[0]}-{INTRO_RAM[1]}"]  # a real map too
            self.memory.visit(e.map for e in real)
            self.memory.arrive([(e.map, e.tile) for e in real if e.walked], self.turn)  # after the sync, which sets the objective
            if not (inBattle or obs.dialogOpen or obs.menuScreen or obs.namingOpen or obs.menu):
                obs.reviewTurns = self.memory.reviewDue(self.turn, self.cfg.reviewEvery)
            obs.visited = self.memory.visited()
        objective = (self.book.current(self.memory)
                     if self.cfg.useObjectives else None)

        # Before the battle table, because it decides whether there should be
        # one: a level-up prompt runs with in_battle still set, and the table is
        # advice for a fight that is not what the screen is asking about.
        self._checkLearn(obs, state, screen)
        if self.memory is not None:
            obs.lossBlock, obs.trainGo = self._lossFacts(state, objective)

        if inBattle:
            # RAM keeps the map and tile through a battle, so the log, the page
            # and notes keep the place. nav.observe() stays None in battle for
            # its step and walk callers.
            obs.fix = self.nav.tracker.locateFromState(self.nav._positionState())
            # The battle table is skipped while a learn prompt is up - see
            # render() - but who we are fighting is still worth knowing.
            battle = state.get("battle") or {}
            obs.doubleField = battlers(battle) if battle.get("double") else []
            if obs.learn is None and not obs.safariBattle:
                self._fillBattle(obs, state)
            pages, shown = battlePages(self.client)
            message = pages[shown] if shown is not None else ""
            obs.battleMessage = "" if message.startswith("What will") else message
            enemy = battle.get("enemy_active") or {}
            obs.foeSpecies = str(enemy.get("species") or "")
            obs.foeFainted = bool(enemy) and int(enemy.get("hp") or 0) <= 0
            if obs.doubleField:
                obs.foeFainted = not any(b.alive and not b.ours for b in obs.doubleField)
            # Only ever used to *withhold* catching advice, so a one-Pokemon
            # trainer reading as wild is the harmless direction to be wrong in:
            # the ball fails once and the model learns what it is fighting.
            obs.trainerBattle = int(state.get("enemy_party_count") or 0) > 1
            obs.foeOwned = (not obs.trainerBattle and not obs.foeFainted
                            and enemy.get("species_id") in ownedSpecies(self.client))
            foes = state.get("enemy_party") or []
            obs.foeCount = len(foes)
            obs.foeLeft = sum(1 for pk in foes if int(pk.get("hp") or 0) > 0)
        else:
            self._foeKey, self._openerTries = None, {}
            # observe() is the navigator's own fix, from RAM alone: None on a
            # map the tracker doesn't know.
            obs.fix, _pos = self.nav.observe()
            if obs.fix and obs.visited is not None:  # newer than takeEntered: a line to a part of this map has been there
                obs.visited.add(mapKey(obs.fix["mapName"]))
            obs.lostOnMap = self._lostOnMap(obs.fix)
            if (obs.fix is not None and self.cfg.showDestinations
                    and not obs._screenCovered()):
                found = self.nav.nearby(fix=obs.fix, gameState=state)
                found += self._exits(obs.fix, state, found)
                self._markWayBack(found, obs.fix["mapName"], self.nav.inferCapabilities(state))
                if obs.safari:
                    beyondSafariSteps(found, obs.safari["steps"])
                found.sort(key=lambda e: (not e["found"],
                                          e["steps"] if e["found"] else 0,
                                          e["name"].lower()))
                if objective is not None:
                    kept = [e for e in found
                            if not objective.hides(e["name"], e["category"])]
                    obs.hidden = len(found) - len(kept)
                    found = kept
                self._addOpenGround(found, obs.fix, state)
                obs.destinations = self._keepOwnExits(found, obs.fix["mapName"])
                if objective is not None:
                    self._markTaken(obs.destinations, self.nav.inferCapabilities(state))
                self._markObjectiveTrainer(obs.destinations, objective, obs.fix, state)
                self._markHint(obs, objective)
                obs.routeText = self._routeBlock(obs.fix["mapName"], objective)
            if obs.fix is not None:
                obs.marts = [(name, mart) for name in self.maps.clerks
                             if name == obs.fix["mapName"] or obs.visited and mapKey(name) in obs.visited
                             for mart in self.maps.marts(name, *self._save)]
            ram = self.nav._ramPos(state)
            people = npcs.read(self.nav.client, ram)
            met = self.actions.met
            met.check(self.nav.client, self.memory, people, ram, boxDrawn)
            if ram:
                self.actions.looked.forObjective(objective.id if objective is not None else None)
                looked = self.actions.looked.ids(ram)
                hidden = follow.stranded(self.nav, ram, obs.fix, self.nav.inferCapabilities(state))
                obs.people = npcs.report(people, ram, npcs.names(self.nav, people, ram, obs.fix),
                                         met.ids(self.memory, ram), follow.signs(ram), looked, hidden)
                obs.screenMap = tiles.screenMap(ram, {p.tile for p in people if not npcs.isThing(p)},
                                                things={p.tile for p in people if npcs.isThing(p)},
                                                read={key for kind, key in looked if kind == "sign"})
                obs.canExamine = bool(follow.things(self.nav, self.actions.looked, hidden))
                obs.onWarp = tiles.warpUnder(ram)

        if objective is not None:
            obs.hiddenPlaces = objective.hidden
            obs.hiddenReason = objective.hiddenReason

        # Healing advice is about the party, not the screen, so it is computed
        # whatever else is going on - but it is only rendered out of battle,
        # where walking to a nurse is a thing the player can actually do.
        self._pp.observe(state.get("party") or [])
        if self.memory is not None:  # kept across a restart mid-fight, dropped when the fight is over
            if inBattle:
                self.memory.data.setdefault("fight_start", partyAtStart(state.get("party") or [], self._pp))
            else:
                self.memory.data.pop("fight_start", None)
        if self.actions.itemEffects is None:
            try:
                self.actions.itemEffects = readItemEffects(self.client)
            except (MGBAError, ValueError):
                pass  # tried again next turn, and HEALING names no item meanwhile
        obs.healReasons, obs.healNotes = healReasons(state.get("party") or [], self._pp, state.get("bag"),
                                                     self.actions.itemEffects, self.moveBook)
        obs.healShop = self._healShop(obs, state) if obs.healReasons else None
        self._readHeals(obs)
        seen, owned = self._readDex(obs)
        if self.moveBook is not None and not obs.inBattle:
            obs.teachBlock = teaching.block(self.moveBook, state, seen, owned, lambda name: self._catchMap(obs, state, name))
        obs.mapItems = self.actions.mapItems(state)

        # The hunt ends when the party says it ended, the same way objectives do
        # - the model is never asked whether it caught the thing.
        self._retirePursuit(state)
        obs.pursuit = self.pursuit
        ram = _ramTuple(state)
        if self.pursuit is not None and ram is not None and self.memory is not None:
            obs.pursuitFailed = self.memory.failedMove(f"{ram[0]}-{ram[1]}", _moveKey(
                self.pursuit.verb, self.pursuit.target), self.turn)
        obs.balls = _ballCount(state)

        obs.note = " ".join(n for n in (self._checkPendingMove(state, inBattle),
                                        self._checkPendingForget(state),
                                        self._repeatAlert(obs),
                                        self._failNote) if n)
        _boxToNote(obs)
        offmap.markOffMap(obs, state)  # title and intro are not the map
        self.actions.boxes.update(obs)  # after markOffMap, which can open a box
        if self.memory is not None:  # after the objective block has advanced the walkthrough
            mapName = friendlyMapName(obs.fix["mapName"]) if obs.fix else ""
            self.memory.place = notes.where(mapName, self.book.current(self.memory))
        self.watcher.observed(obs)
        return obs

    # ---- what is on screen ------------------------------------------------

    def _callback2(self) -> str:
        """What the screen shows now: a fresh snapshot in new mode, else SCREEN."""
        if self.cfg.gameBackend == "new":
            return game.read(self.client, rom=self.maps.rom).screen.callback2
        return self.client.screen().get("callback2") or ""

    def _menuScreen(self, screen: dict, state: dict, inBattle: bool, naming: bool) -> str:
        """callback2 of a full screen over the map, "" on the map, in a battle or before the map.
        An id FIELD_MENUS does not name counts only if it holds through a fade."""
        cb = screen.get("callback2") or ""
        if not cb or cb in FIELD_SCREENS or inBattle or naming or ramOf(state) == INTRO_RAM:
            return ""
        if cb in FIELD_MENUS:
            return cb
        self.actions._gameSleep(BAG_FADE)
        try:
            return cb if self._callback2() == cb else ""
        except MGBAError:
            return ""

    def _checkDialog(self, obs: Observation, state: dict, screen: dict,
                     inBattle: bool):
        """Decide from RAM (ramBox) whether a message box is up, and whether a YES/NO waits on it.

        gStringVar4 says what the last message *was*, and keeps saying it long
        after the box has closed - so the text is only reported while RAM says
        a box is drawn. A battle's box is skipped: its own report describes the screen.
        Its YES/NO still counts, so the model gets `yes` and `no` there too.
        """
        if obs.namingOpen or not self.cfg.detectDialog:
            return
        choice = self.actions._readChoice(inBattle)
        if inBattle:
            obs.choiceOpen, obs.choiceCursor = choice["open"], choice["choice"] or ""
            return
        obs.dialogOpen = bool(ramBox(self.client, (screen or {}).get("callback2"), inBattle)) or choice["open"]
        obs.choiceOpen, obs.choiceCursor = choice["open"], choice["choice"] or ""
        if not obs.dialogOpen:
            # No box, and the last thing we did was press A at one anyway. The
            # model is arguing with the screenshot, so answer it directly.
            obs.noDialogNotice = self._lastActionWasAdvance()
            return
        obs.dialogText = dialog.words(self.client, (screen or {}).get("dialog_text", "") or "")

    def _lastActionWasAdvance(self) -> str:
        """Which of the two buttons a text box listens to last turn pressed, or ""."""
        if not self.history:
            return ""
        parts = str(self.history[-1].get("action", "")).lower().split()
        return parts[1].upper() if len(parts) >= 2 and parts[0] == "press" and parts[1] in ("a", "b") else ""

    def _lostOnMap(self, fix) -> bool:
        """Is the tile we think we're on one the player could not be standing on?

        Off the edge of the map rip, or inside a wall. Both mean the same thing:
        the RAM->image offset for this map is wrong, so every tile the planner
        reasons about is displaced. Routing quietly stops working - `nearby`
        finds nothing walkable, `goto` has nowhere to start - and from the
        outside that is indistinguishable from standing in a dead end, which is
        a thing a model will happily accept and keep pressing buttons about.
        """
        if fix is None:
            return False
        info = self.nav.pf.tileData.get(fix["mapName"])
        if not info:
            return False
        col, row = fix["tile"]
        if not (0 <= row < info["heightTiles"] and 0 <= col < info["widthTiles"]):
            return True
        # a ladder or warp pad is painted as wall so routes never cross it, yet arriving leaves you on it
        return info["tiles"][row][col] == BLOCKED and (fix["mapName"], col, row) not in self.maps.landings

    # ---- destinations -----------------------------------------------------

    def _exits(self, fix: dict, state: dict, existing: list) -> list:
        """The ways out of here, named after where they lead.

        nearby() ranks things that live *on* a map - people, items, doors worth
        interacting with. What it cannot offer is "leave", because the edge of
        Pallet Town is not an object. That gap is why a player told to go north
        to Route 1 walks to Professor Oak's lab instead: the lab was the only
        thing on the menu with a familiar name. Reading the exits out of the
        connection graph puts "Route 1" on the menu, one hop at a time.
        """
        pf = self.nav.pf
        curMap, curTile = fix["mapName"], tuple(fix["tile"])
        caps = self.nav.inferCapabilities(state)

        # Owner map -> the exits it owns. The current map first, then the maps
        # it opens onto, so a bedroom can still offer the town outside.
        owners, frontier = [curMap], [curMap]
        for _hop in range(EXIT_HOPS):
            nextHop = []
            for mapName in frontier:
                for conn in pf.connections.get(mapName, []):
                    target = conn.get("toMap")
                    if target and target != RETURN_TARGET and target not in owners:
                        owners.append(target)
                        nextHop.append(target)
            frontier = nextHop

        taken = {_norm(e["name"]) for e in existing}
        candidates = {}
        for owner in owners:
            for conn in pf.connections.get(owner, []):
                toMap = conn.get("toMap")
                landing = conn.get("toTile")
                if not toMap or not landing or toMap in (RETURN_TARGET, curMap):
                    continue
                if _norm(friendlyMapName(toMap)) in taken:
                    continue
                # Aim at where the door comes *out*, not at the door itself.
                # A goal on this side of a threshold is reached by standing on
                # the mat, which is not what "go to Pallet Town" means and
                # leaves the walk loop with nothing left to do; a goal on the
                # far side makes the crossing part of the route.
                # Every landing counts: a long edge lands on many tiles, and
                # when the first had no route Cerulean never offered Route 24.
                candidates.setdefault(toMap, []).append(tuple(landing))
        if cutOff := _cutOff(pf, curMap, curTile, caps):
            candidates[curMap] = cutOff

        results = []
        sink = io.StringIO()
        for target, landings in candidates.items():
            # One entry per part of the target a walk can't cross: with one entry, aimed at the nearest
            # landing, Rock Tunnel B1F offered only the ladder back and the Route 10 the model came in by.
            entries = []
            for part in _parts(pf, target, landings, caps):
                with contextlib.redirect_stdout(sink):
                    plan = pf.planToTiles(curMap, curTile, target, part,
                                          capabilities=caps,
                                          warpStack=self.nav.warpStack)
                path = plan.get("path") or []
                cross = next((i for i, step in enumerate(path) if step[0] != curMap), None)
                entries.append({
                    "kind": "exit", "category": EXIT_CATEGORY, "name": friendlyMapName(target),
                    "map": target, "tile": tuple(plan["target"]["tile"]), "interact": False,
                    "found": plan["found"],
                    "steps": pf.surveySteps(plan) if plan["found"] else None,
                    "reason": plan["reason"],
                    # the last tile here, the map the walk first steps onto and the tile it lands on, for _markWayBack
                    "via": (tuple(path[cross - 1][1:]), path[cross][0], tuple(path[cross][1:])) if cross else None,
                })
            found = [e for e in entries if e["found"]]
            here = target == curMap  # `goto` of the map you stand on goes nowhere, so even one line is a part
            if len(found) > 1 or found and here:
                _nameParts(pf, found)
            results += found or ([] if here else entries[:1])
        return results

    def _markWayBack(self, found: list, curMap: str, caps) -> None:
        """Mark the exits to the map the player came from: their walk leaves by the warp the player came in by, or
        they land in the part of it the player left. Down a Rock Tunnel ladder, the ladder back up was the nearest
        exit, and the model took it as the way on (run turn 11821). A far map whose walk only passes back through
        the entry is not the way back: Rocket Hideout B1F marked B3F and the Elevator."""
        came = self.nav.cameIn
        if not came or came["map"] != curMap:
            return
        tile, left = came["tile"], came.get("left")
        for e in found:
            if e["map"] != came["from"]:
                continue
            via = e.get("via")
            leaves = bool(via) and via[1] == came["from"] and abs(via[0][0] - tile[0]) + abs(via[0][1] - tile[1]) <= 1
            lands = (left is not None and e.get("category") == EXIT_CATEGORY
                     and len(_parts(self.nav.pf, e["map"], [tuple(left), tuple(e["tile"])], caps)) == 1)
            # a walk that leaves by the entry, then crosses the map to another part of it, is not the way back
            if lands or (leaves and (not e.get("part")
                                     or len(_parts(self.nav.pf, e["map"], [via[2], tuple(e["tile"])], caps)) == 1)):
                e["back"] = True

    @staticmethod
    def _inPart(pf, mapName: str, arrival: tuple, landing: tuple, caps) -> bool:
        """Whether an arrival is in the part of mapName an exit line's landing is in. A landing can be a wall in the
        grid (a cave mouth, a ladder), which no walk reaches, and the game walks the player off it: _parts kept the
        two apart, and Route 10's line read "not taken yet" after 29 arrivals. So a tile no neighbour walks back
        onto stands for the tiles beside it that it reaches too, and two parts join when tiles of theirs walk to
        each other both ways. A floor tile does not borrow its neighbours: above a ledge, that would reach the
        ledge's tile and join the part below it, which cannot walk back up."""
        def stand(tile):
            reach = pf._reachableFrom(mapName, tile, caps)
            near = [(tile[0] + dx, tile[1] + dy) for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0))]
            beside = [n for n in near if reach is not None and n in reach]
            if any(tile in (pf._reachableFrom(mapName, n, caps) or ()) for n in beside):
                return [tile]
            # a pad between two grounds that no walk joins: the player stays on it, and neither ground is its part
            if any(b not in (pf._reachableFrom(mapName, a, caps) or ()) for a in beside for b in beside):
                return [tile]
            return [tile, *beside]

        for a in stand(arrival):
            reachA = pf._reachableFrom(mapName, a, caps)
            for b in stand(landing):
                reachB = pf._reachableFrom(mapName, b, caps)
                if a == b or reachA is None or reachB is None or (b in reachA and a in reachB):
                    return True
        return False

    def _markTaken(self, found: list, caps) -> None:
        """Set "taken" on each exit: how often this objective arrived in the part of its map the exit lands in
        (_inPart). Kept out of the name, which goto matches."""
        if self.memory is None:
            return
        for e in found:
            if e.get("category") == EXIT_CATEGORY:
                e["taken"] = sum(n for tile, n in self.memory.arrivals(mapKey(e["map"])).items()
                                 if self._inPart(self.nav.pf, e["map"], tile, tuple(e["tile"]), caps))

    def _keepOwnExits(self, found: list, curMap: str) -> list:
        """Put this map's own exits first and mark them "own", which _places lists past destinationLimit: nearer
        houses pushed Route 4 off Route 3's list and the S.S. Anne off Vermilion's. Every door counts, dead ends
        too: keeping only the doors that lead on dropped the S.S. Anne captain's office. Nothing is dropped.
        Every part of a split exit is kept too: Rock Tunnel B1F listed Route 10's north part and cut its south part."""
        conns = [c for c in self.nav.pf.connections.get(curMap, [])
                 if c.get("toTile") and c.get("toMap") not in (None, curMap, RETURN_TARGET)]
        own = {c["toMap"] for c in conns}
        reach = [e for e in found if e["found"]]
        keep = [e for e in reach if e.get("own") or e["category"] == EXIT_CATEGORY and (e["map"] in own or e.get("part"))]
        for e in keep:
            e["own"] = True
        rest = [e for e in reach if not any(e is k for k in keep)]
        room = max(self.cfg.destinationLimit - len(keep), 0)
        head = sorted(keep + rest[:room], key=lambda e: (e["steps"], e["name"].lower()))
        return head + rest[room:] + [e for e in found if not e["found"]]

    def _addOpenGround(self, found: list, fix: dict, state: dict) -> None:
        """One PLACES line for fresh ground, by direction only.

        The on-screen patch goes in by steps. When the screen has none, a patch past it keeps a fair choice."""
        oscillation = self._oscillationAlert()
        alert = loopAlert(self.history, self.cfg, oscillation)
        avoid = loopDirections(self.history, self.cfg, oscillation) if alert else set()
        pf, name, tile = self.nav.pf, fix["mapName"], tuple(fix["tile"])
        caps = self.nav.inferCapabilities(state)
        warps = {(x, y) for n, x, y in self.maps.warpTiles if n == name}  # a step onto one would leave the ground
        walked = self.nav.walked[self.maps.maps[name]] | warps
        end = _openGround(pf, name, tile, caps, walked, avoid)
        far = end is None
        if far:
            # A loop with no direction is the local maximum this line exists to get out of.
            end = _openGround(pf, name, tile, caps, walked, {h for h in avoid if h}, onScreen=False)
        if end is None:
            return
        plan = pf.planToTile(name, tile, name, end, capabilities=caps, warpStack=self.nav.warpStack)
        if not plan["found"]:
            return
        line = {"kind": "ground", "category": "ground", "name": f"open ground {_heading(tile, end)}, not walked yet",
                "map": name, "tile": end, "interact": False, "found": True, "steps": pf.surveySteps(plan),
                "reason": "ok", "own": True}
        if far:
            found.insert(0, line)
        else:
            found.insert(next((i for i, e in enumerate(found) if not e["found"] or e["steps"] >= line["steps"]), len(found)), line)

    def _markHint(self, obs: Observation, objective) -> None:
        """A fact under the hint for its maps goto would refuse now: the run asked for one such place 58 times from
        inside the Safari Zone. The hint stays, since it is right for later, and the line states the fact only."""
        hint = objective.hint if objective is not None else ""
        far = self.actions.hintedBeyond(obs, hint) if hint else []
        if far:
            line = f"  Hint: {hint}"
            obs.objectiveText = obs.objectiveText.replace(
                line, f"{line}\n  Out of goto's range from here: {', '.join(far)}.")

    def _routeBlock(self, mapName: str, objective) -> str:
        """The objective's route (objectives.json "route"), and where on it the player stands. The model looped
        Vermilion City, Route 11 and the cave entrance for 1,400 turns with the way in its text and in no list.
        Off the route: the first map on the way to the nearest one."""
        route = objective.route if objective is not None else []
        if not route:
            return ""
        here = friendlyMapName(mapName)
        line = f"YOUR ROUTE  (the maps this objective runs through, in order)\n  {' > '.join(route)}\n"
        if here in route:
            at = route.index(here)
            return line + (f"  You are on {here}, the end of it." if at == len(route) - 1
                           else f"  You are on {here}, map {at + 1} of {len(route)} on it.")
        ways = [self.nav.pf._findMapRoute(mapName, m, warpStack=self.nav.warpStack)
                for m in self.nav.pf.connections if friendlyMapName(m) in route]
        ways = [w for w in ways if w]
        if not ways:
            return line + f"  You are on {here}, which is not on it."
        return line + (f"  You are on {here}, which is not on it. The nearest map on it is "
                       f"{friendlyMapName(min(ways, key=len)[-1][1])}.")

    def _readHeals(self, obs: Observation) -> None:
        """obs.respawn from RAM, and memory's last_heal when the nurse's count rose since the last observation."""
        try:
            read = offmap.respawnAndHeals(self.client)
        except (MGBAError, ConnectionError, struct.error):
            return
        if read is None:
            return
        at, heals = read
        obs.respawn = self.maps.names.get(at, "")
        if self.memory is None:
            return
        if self._nurseHeals is not None and heals > self._nurseHeals:
            where = obs.fix["mapName"] if obs.fix else obs.respawn
            self.memory.data["last_heal"] = {"turn": self.turn - 1, "map": where}  # the command before this report
        self._nurseHeals = heals
        obs.lastHeal = self.memory.data.get("last_heal")

    def dexCaught(self) -> int:
        """The Kanto Pokedex's caught count, for an objective's dex_caught."""
        return kantoCount(ownedSpecies(self.client))

    def _readDex(self, obs: Observation) -> tuple:
        """obs.dexCounts, the Pokedex's Kanto caught and seen, and obs.wildHere: this map's wild species, the seen
        ones by name, caught or not, and a count of the rest, never named (decided 2026-10-30, user). Returns the
        (seen, owned) species, empty before the Pokedex."""
        try:
            if not hasPokedex(self.client):
                return {}, {}
            seen, owned = seenSpecies(self.client), ownedSpecies(self.client)
        except (MGBAError, ConnectionError, struct.error):
            return {}, {}
        obs.dexCounts = (kantoCount(owned), kantoCount(seen))
        mapName = obs.fix["mapName"] if obs.fix else ""
        here = dict.fromkeys(e["id"] for e in self.nav.pf.encountersOn(mapName))
        met = self.memory.data.get("met_wild", {}).get(mapName, {}) if self.memory is not None else {}
        obs.wildHere = ([(seen[sid], sid in owned, met.get((seen[sid] or "").lower())) for sid in here if sid in seen],
                         sum(sid not in seen for sid in here))
        return seen, owned

    def _catchMap(self, obs: Observation, state: dict, name: str) -> str | None:
        """The map `catch name` would walk to from here, or None. The live planner: observe synced its flags, and
        without them Snorlax walls off everything north of Route 12."""
        if obs.fix is None:
            return None
        plan = self.nav.pf.planToCatch(name, obs.fix["mapName"], tuple(obs.fix["tile"]),
                                       capabilities=self.nav.inferCapabilities(state), warpStack=self.nav.warpStack)
        return friendlyMapName(plan["target"]["map"]) if plan["found"] else None

    def _healShop(self, obs: Observation, state: dict) -> tuple | None:
        """(map, steps, [(ware, label)]) for the nearest clerk in PLACES who sells what fixes a nurse reason."""
        steps = {(e["map"], tuple(e.get("tile") or ())): e["steps"] for e in obs.destinations if e["found"]}
        best = None
        for name, mart in obs.marts:
            far = steps.get((name, tuple(mart.tile)))
            if far is not None and (best is None or far < best[1]) and (
                    fixes := shopFixes(state.get("party") or [], mart.stock, state.get("bag"), self.actions.itemEffects)):
                best = (name, far, fixes)
        return best

    def _markObjectiveTrainer(self, found: list, objective, fix: dict | None = None, state=None) -> None:
        """Mark "objective" the places that are the objective's trainer, by ROM trainer id: _places lists them past
        destinationLimit, untagged, or says no route reaches them, and what shuts the way ("blocked": blockedWords).
        Giovanni, 130 steps away, was cut unsaid. Not while the objective is to get ready for him."""
        if objective is None or not objective.trainer or "ready_for" in objective.done:
            return
        ids = set((self.roster.get(objective.trainer) or {}).get("ids") or ())
        trainers = self.nav.pf.objectTrainers
        for e in found:
            if e["kind"] == "object" and ids & set(trainers.get((e["map"], *e["tile"])) or ()):
                e["objective"] = True
                if fix is not None and not e["found"]:
                    e["blocked"] = blockedWords(self.nav, fix, state, e)

    # ---- objectives -------------------------------------------------------

    def _objectiveBlock(self, state: dict, passed=()) -> str:
        """Advance the walkthrough if it's earned, then render where we are. passed: Navigator.takeEntered."""
        if not self.cfg.useObjectives or not len(self.book):
            return ""
        snapshot = self._snapshot
        self.book.sync(state, self.memory, turn=self.turn,
                       trainerReady=lambda tid: self._ready(state, tid),
                       setFlags=(lambda: set(snapshot.flags)) if snapshot is not None
                       else (lambda: readSetFlags(self.client)),
                       setVars=(lambda: dict(snapshot.vars)) if snapshot is not None
                       else (lambda: readVars(self.client)),
                       passed=passed, dexCaught=self.dexCaught)
        objective = self.book.current(self.memory)

        readiness = ""
        if objective is not None and objective.trainer:
            readiness = "\n  ".join(filter(None, [self._readinessLine(state, objective.trainer),
                                                  self._chainLine(state, objective.trainer)]))
        if objective is not None:
            readiness = "\n  ".join(filter(None, [readiness, *self._foeLines(state, objective)]))
        return renderObjective(self.book, self.memory, self.turn,
                               readiness=readiness,
                               noteLimit=self.cfg.noteLimit)

    def _foeLines(self, state: dict, objective) -> list:
        """The READINESS line of each foe the objective names, as the party is now: a nurse is not on the way, and
        the rival on 7F beat the party twice with a move at 0 PP that the healed answer counted on."""
        ctx = self.book.ctx
        return [self._readinessLine(state, foe["trainer"], healed=False) for foe in objective.foes
                if ctx is None or not isSatisfied(foe.get("until"), ctx)]

    def _readiness(self, state: dict, trainerId: str, healed: bool = True):
        """assess() for a trainer, cached until the party actually changes.

        Cheap enough to run every turn, but it is a few hundred damage rolls
        and the answer cannot change while you stand still.
        """
        starter = self.memory.starter
        team = self.roster.team(trainerId, variant=starter)
        if not team:
            return None
        party = state.get("party") or []
        heals = bagHeals(state.get("bag"), self.actions.healAmounts())
        cures = bagCures(state.get("bag"), self.actions.itemEffects)
        foeItems = trainerHeals(self.roster.items(trainerId), self.actions.healAmounts())
        # observe() fills obs.marts after the objective block, so this reads the visited maps itself
        visited = self.memory.visited()
        marts = [(name, mart) for name in self.maps.clerks if mapKey(name) in visited
                 for mart in self.maps.marts(name, *self._save)
                 if any(ware.item in (self.actions.itemHeals or {}) for ware in mart.stock)]
        money = int((state.get("player") or {}).get("money") or 0)
        # The starter is in the key even though it cannot change within a run:
        # it can go from unknown to known on the turn you pick one, and that
        # swaps the rival's whole team under an otherwise identical signature.
        # Hurt, HP and PP are part of the answer, so they are part of the key.
        signature = (trainerId, starter, healed, tuple(
            (p.get("species"), p.get("level"), p.get("max_hp"),
             tuple(m.get("name") for m in p.get("moves", [])))
            + (() if healed else (p.get("hp"), tuple(m.get("pp") for m in p.get("moves", []))))
            for p in party), tuple(heals), tuple(cures), money,
            tuple((name, tuple(w.item for w in mart.stock)) for name, mart in marts))
        if signature not in self._readinessCache:
            alone = self.roster.alone(trainerId)
            report = assess(self.battle.data, party, team, healed=healed, heals=heals, book=self.moveBook,
                            cures=cures, foeItems=foeItems, alone=alone)
            # The ways assume a heal, so they say nothing about a party that is hurt now.
            ways = (waysToReady(self.battle.data, party, team, heals, self.moveBook, marts, money,
                                self.actions.itemHeals, friendlyMapName, cures, foeItems, alone)
                    if healed and report["verdict"] != "ready" else None)
            # one entry per trainer and mode: the objective's trainer and a foe on the way alternate every turn
            self._readinessCache = {k: v for k, v in self._readinessCache.items() if k[:3:2] != (trainerId, healed)}
            self._readinessCache[signature] = (report, ways)
        return self._readinessCache[signature]

    def _readinessLine(self, state: dict, trainerId: str, healed: bool = True) -> str:
        cached = self._readiness(state, trainerId, healed)
        if cached is None:
            starter = self.memory.starter
            extra = (f" --starter {starter}"
                     if starter and self.roster.varies(trainerId) else "")
            return (f"(no team recorded for {trainerId} yet - fight them once, "
                    f"then run `python battle/matchup.py capture {trainerId}"
                    f"{extra}`)")
        report, ways = cached
        entry = self.roster.get(trainerId) or {}
        name = entry.get("name") or trainerId
        if healed:
            return summarizeReadiness(report, name, ways=ways)
        return (f"READINESS vs {name}, with your party's HP and PP as they are now: "
                f"{VERDICT_LABEL.get(report['verdict'], report['verdict'])} - {report['summary']}.")

    def _chain(self, state: dict, trainerId: str) -> dict | None:
        """The run from the objective's Elite Four member on, no heal between, over the members the player has met.

        An unmet member's team is no player's knowledge, so the run stops before the first one and only counts the rest.
        Healed at Lorelei, whose nurse is outside. From Bruno on the doors behind are locked: the party as it is now."""
        if trainerId.lower() not in ELITE_CHAIN:
            return None
        start = ELITE_CHAIN.index(trainerId.lower())
        met = self.actions._metTrainers()
        members = (ELITE_CHAIN[start], *itertools.takewhile(lambda t: t in met, ELITE_CHAIN[start + 1:]))
        if len(members) < 2:
            return None
        healed = start == 0
        party, bag, starter = state.get("party") or [], state.get("bag"), self.memory.starter
        heals = bagHeals(bag, self.actions.healAmounts())
        cures = bagCures(bag, self.actions.itemEffects)
        key = (members, starter, healed, tuple(
            (p.get("species"), p.get("level"), p.get("max_hp"), tuple(m.get("name") for m in p.get("moves", [])))
            + (() if healed else (p.get("hp"), tuple(m.get("pp") for m in p.get("moves", []))))
            for p in party), tuple(heals), tuple(cures))
        if self._chainCache.get("key") != key:
            chain = (self.battle.data, party, members, self.roster, starter)
            report = assessChain(*chain, healed, heals, self.moveBook, cures, self.actions.healAmounts())
            # From Bruno on the doors behind are locked and no wild Pokemon can be reached, so no training is named.
            found = (chainLevelsNeeded(*chain, self.moveBook, cures, self.actions.healAmounts())
                     if healed and report["verdict"] not in ("ready", "unknown") else None)
            self._chainCache = {"key": key, "report": report, "train": levelsWay(party, found),
                                "backed": found[2] if found else None, "members": members, "healed": healed}
        return self._chainCache

    def _chainLine(self, state: dict, trainerId: str) -> str:
        chain = self._chain(state, trainerId)
        if chain is None or chain["report"]["verdict"] == "unknown":
            return ""
        report, train, members, healed = chain["report"], chain["train"], chain["members"], chain["healed"]
        names = [(self.roster.get(t) or {}).get("name") or t for t in members]
        now = "" if healed else ", with your party's HP and PP as they are now"
        rest = len(ELITE_CHAIN) - ELITE_CHAIN.index(members[0]) - len(members)
        unmet = f" (the {rest} fight(s) after {names[-1]} not counted: you have not met them)" if rest else ""
        line = (f"READINESS for the run, {' then '.join(names)} with no heal between{now}{unmet}: "
                f"{VERDICT_LABEL.get(report['verdict'], report['verdict'])} - {report['summary']}.")
        if train:
            line += (f" Training that gives the most foes a second answer: {wayText(train)}. Then "
                     f"{chain['backed']} of {report['foes']} foes have one.")
        elif healed and report["verdict"] != "ready":
            line += f" Training any one member for {MAX_LEVEL_SEARCH} levels gives no more foes a second answer."
        return line

    def _lossFacts(self, state: dict, objective) -> tuple[str, str]:
        """(the LOST BATTLES block, the objective's trainer when READY, lost to, and no push to them says train)."""
        losses, party = self.memory.data.get("losses") or {}, state.get("party") or []
        verdicts, slots, ready = {}, {}, ""
        if objective is not None and objective.trainer:
            cached = self._readiness(state, objective.trainer)
            name = ((self.roster.get(objective.trainer) or {}).get("name") or objective.trainer).lower()
            if cached:
                verdicts[name] = cached[0]["verdict"]
                levels = next((w for w in cached[1] or [] if w.get("kind") == "levels"), None)
                # Lorelei READY alone has no ways, while the run line still names whom to train
                levels = levels or (self._chain(state, objective.trainer) or {}).get("train")
                if levels:
                    slots[name] = levels["slot"]
            entry = next((e for k, e in losses.items() if k.lower() == name), None)
            if entry is not None and verdicts.get(name) == "ready" and lossPush(entry, party, "ready") != "train":
                ready = (self.roster.get(objective.trainer) or {}).get("name") or objective.trainer
        known = [(t, t) for t in self.roster.ids()]
        checkable = {k.lower() for k in losses if _bestMatch(k, known)}
        return lossBlock(losses, party, verdicts, checkable, lambda: self.actions.wildReachable(state), slots), ready

    def _ready(self, state: dict, trainerId: str) -> bool:
        cached = self._readiness(state, trainerId)
        return bool(cached and cached[0]["verdict"] == "ready")

    def _repeatAlert(self, obs) -> str:
        """Call out a loop out of battle, since the model can't feel itself repeating."""
        if obs.inBattle:
            return ""
        if alert := loopAlert(self.history, self.cfg, self._oscillationAlert()):
            return f"{alert} {waysOff(obs.destinations)}".strip()
        return ""

    def _oscillationAlert(self) -> str:
        """Call out two commands undoing each other, turn after turn.

        The plain repeat check cannot see this: every turn has a different
        action from the one before it, and every turn *succeeds*. A model
        walking to Route 22 and then walking back to Route 2 is told "arrived"
        both times, and nothing in the report contradicts it - so it can spend
        a hundred turns crossing the same town, which is exactly what it did.

        Two distinct actions switching back and forth is the whole signal. It does not say
        which one is wrong, because the harness does not know - only that the
        pair is going nowhere and the model should break the tie itself.
        Battle turns are left out: a wild fight between every two walks hid the loop, and a repeat
        of one command inside it (heal, heal, collect) is still the same two goals pulling apart.
        """
        recent = [e for e in self.history if not e.get("inBattle")][-(2 * self.cfg.repeatAlert):]
        if len(recent) < 4:
            return ""
        steps = [(e["action"], e["result"]) for e in recent]
        distinct = {a for a, _r in steps}
        if len(distinct) != 2:
            return ""
        if sum(steps[i][0] != steps[i - 1][0] for i in range(1, len(steps))) < self.cfg.repeatAlert:
            return ""
        two, one = dict.fromkeys(a for a, _r in reversed(steps))
        return (f"you have been switching between `{one}` and `{two}` for "
                f"{len(steps)} turns - they are undoing each other. Whatever you are trying "
                f"to reach, these two commands are not getting you there: pick "
                f"a different one, `move` the last stretch yourself, or `note` "
                f"what is going wrong.")

    # ---- the goal you walked here for -------------------------------------

    def _setPursuit(self, verb: str, args: list, result: str, state: dict):
        """Remember a walking goal, unless the command already finished it.

        Called after the command ran, so the navigator's own verdict is
        available: a `goto` that arrived is nothing to remember, and a `catch`
        that ended in a battle is everything to remember.
        """
        if verb not in INTENT_VERBS:
            return
        target = self.actions.lastTarget or " ".join(args)
        status = self.actions.lastStatus
        if result.startswith(("that didn't work", "the emulator refused")):
            # Refused before it walked a step, so nothing was set. A pursuit whose own place lost its route goes
            # (see the nagging below), but a hunt must survive a goto refused for anywhere else.
            if (status == "no_route" and self.pursuit is not None
                    and _moveKey(verb, target) == _moveKey(self.pursuit.verb, self.pursuit.target)):
                self._clearPursuit()
            return

        # Healing is a detour, not a change of mind - and it is something a hunt
        # makes *more* likely, so letting it overwrite one would lose the goal
        # exactly when the model was pursuing it properly. Everything else names
        # a destination out loud, and that is a decision: it replaces whatever
        # was standing, which is also the only way for the model to put a hunt
        # down without waiting out the timeout.
        if verb == "heal" and self.pursuit is not None:
            return

        # The map could not route there at all, or the walk ran into something
        # it could not pass, so there is nothing to come back to. Nagging the
        # model to retry a walk that has already failed is how a reminder
        # becomes a loop. A gave_up only ran out of steps: it stays (_pursuitBlock).
        if status in ("no_route", "stuck", "trained"):  # trained: `train team` found no member under its level
            self._clearPursuit()
            return

        # A hunt is for a Pokemon you do not have. Asking to catch one already
        # owned is not a second hunt - it is the objective's own advice
        # being followed ("`catch <species>` walks to grass holding that species
        # and paces until something appears" is how the training objectives tell
        # the model to go find a wild battle). Reading that as a commitment is
        # what left a caught Caterpie being hunted for another two hundred
        # turns, with every unrelated wild battle interrupted to say so. The
        # walk still happens - it is a good way to find a fight - but nothing is
        # remembered, so nothing nags.
        if verb == "catch" and self._owns(state, target):
            self._clearPursuit()
            return

        # During a dex objective, training where every wild species on the map
        # is already caught adds nothing to the Pokedex. The walk still runs (it
        # still finds a fight), but nothing is remembered, so the report stops
        # urging `train` again. Outside a dex objective, keep the pursuit so
        # levelling runs still get the reminder.
        if verb == "train":
            obs = self.actions.observation
            fix = getattr(obs, "fix", None) if obs is not None else None
            nav = getattr(self.actions, "nav", None)
            caps = frozenset(nav.inferCapabilities(state or {})) if (nav is not None and state is not None and hasattr(nav, "inferCapabilities")) else set()
            if fix is not None:
                plan = self.actions.nav.pf.planToTrain(fix["mapName"], tuple(fix["tile"]), capabilities=set(caps), warpStack=self.actions.nav.warpStack)
                dest = plan.get("target", {}).get("map") if isinstance(plan.get("target"), dict) else None
                dest = dest or fix["mapName"]
            else:
                dest = None
            if dest is not None:
                seen = seenSpecies(self.client)
                owned = ownedSpecies(self.client)
                here = dict.fromkeys(e["id"] for e in self.actions.nav.pf.encountersOn(dest))
                named = [(seen[sid], sid in owned) for sid in here if sid in seen]
                unseen = sum(sid not in seen for sid in here)
            else:
                named, unseen = (obs.wildHere if obs is not None else ((), 0))
                named = [e[:2] if isinstance(e, tuple) else e for e in named]
            objective = (self.memory.data.get("objective_id") or "") if self.memory else ""
            if objective.startswith("catch-") and unseen == 0 and named and all(e[1] for e in named):
                self._clearPursuit()
                return

        # The pacing verbs are the exception to "done means done": their success
        # condition is a battle, not an arrival, so reaching the grass is the
        # start of the job rather than the end of it (see _retirePursuit).
        if verb not in PACING_VERBS and status in DONE_STATUSES:
            self._clearPursuit()
            return
        self.pursuit = Pursuit(verb=verb, target=target, turn=self.turn)
        self._savePursuit()

    def _recordMove(self, verb: str, args: list, result: str, state: dict):
        """Keep a walk command that failed from this map, and say so once it has failed here before.

        The model retried one failing walk hundreds of times, spread over so many
        turns that neither the history nor _repeatAlert could see it. The note
        states the count. Whether to try again is the model's call.
        state: from before the command, so the map is the one it started on.
        """
        self._failNote = ""
        ram = _ramTuple(state)
        if verb not in WALK_VERBS or verb == "move" or ram is None or self.memory is None:
            return
        where, target = f"{ram[0]}-{ram[1]}", self.actions.lastTarget or " ".join(args)
        status = self.actions.lastStatus
        if status in DONE_STATUSES:
            self.memory.clearFail(where, _moveKey(verb, target))
        elif status in FAILED_STATUSES:
            entry = self.memory.recordFail(where, _moveKey(verb, target), self.turn, result)
            if entry["n"] >= 2:
                self._failNote = f"`{verb} {target}` has now failed {entry['n']} times from this map."

    def _clearPursuit(self):
        self.pursuit = None
        self._savePursuit()

    def _savePursuit(self):
        # Written through immediately rather than left for step()'s save, so a
        # hunt started from the manual console survives a Ctrl-C too.
        self.memory.data["pursuit"] = (self.pursuit.asDict()
                                       if self.pursuit is not None else None)
        self.memory.save()

    def _retirePursuit(self, state: dict):
        """Drop a pursuit that has been achieved, or that nobody is pursuing.

        The timeout is the important half. A reminder that cannot expire stops
        being a reminder and becomes furniture - the model reads past it, and
        worse, an operator request that moved the player somewhere else entirely
        would be argued with by a block still insisting on a hunt from an hour
        ago.
        """
        if self.pursuit is None:
            return
        # One is enough. A hunt cannot be for a second copy of something,
        # because nothing tells a second copy apart from a training run through
        # the same grass.
        if (self.pursuit.verb == "catch"
                and self._owns(state, self.pursuit.target)):
            print(f"pursuit: a {self.pursuit.target} is owned - "
                  f"hunt complete.")
            self.memory.note(f"caught a {self.pursuit.target}", self.turn)
            self._clearPursuit()
            return
        if self.turn - self.pursuit.turn > self.cfg.pursuitTimeout:
            print(f"pursuit: giving up on `{self.pursuit.command}` after "
                  f"{self.cfg.pursuitTimeout} turns.")
            self._clearPursuit()

    def _owns(self, state: dict, species: str) -> bool:
        """In the party or caught by the Pokedex: a Pokemon caught with six in the party goes to the PC."""
        want = _norm(species)
        held = [mon.get("species", "") for mon in state.get("party") or []] + list(ownedSpecies(self.client).values())
        return bool(want) and any(_norm(name) == want for name in held)

    def _statusWarnings(self, foe: Pokemon, names: list, battler: int = 1) -> tuple:
        """A status move fails on a foe that has a status already or is of a type the status cannot touch: the game says
        "But it failed" or "It doesn't affect" only after the turn is spent. `battler`: which foe, 1 or a double's 3."""
        if self.moveBook is None:
            return ()
        who = foe.species or "the foe"
        held = {
            EFFECT_CONFUSE: "confused" if foeConfused(self.client, battler) else "",
            EFFECT_LEECH_SEED: "seeded" if foeSeeded(self.client, battler) else "",
        }
        major = STATUS_WORDS.get(foe.status, "")
        found = []
        for name in names:
            effect = (self.moveBook.move(name) or {}).get("effect", -1)
            reason = major if effect in MAJOR_STATUS_EFFECTS else held.get(effect, "")
            if reason:
                reason = f"already {reason}"
            else:
                immune = next((t for t in STATUS_IMMUNE_TYPES.get(effect, ()) if t in foe.types), "")
                reason = f"{immune}-type" if immune else ""
            if reason:
                found.append(f"{name} will fail: {who} is {reason}.")
        return tuple(found)

    def _fillDouble(self, obs: Observation, state: dict):
        """Both sides of a double, the asked Pokemon's moves, and a pick of a move and its target that counts the
        partner's choice. No opener plan: it rates one foe at a time."""
        battle = state.get("battle") or {}
        obs.battleReport = _captureText(printDouble, self.battle, battle)
        me = next((b for b in obs.doubleField if b.battler == int(battle.get("asking") or 0)), None)
        if me is None or not me.alive:
            return
        names = move_names(me.raw)
        obs.moveSlots = [(name, i) for i, name in enumerate(names)]
        obs.statusWarnings = tuple(w for foe in obs.doubleField if foe.alive and not foe.ours and foe.mon
                                   for w in self._statusWarnings(foe.mon, names, foe.battler))
        partner = next((b for b in obs.doubleField if b.ours and b.battler != me.battler), None)
        found = picks(self.battle, me, obs.doubleField, partner)
        obs.doubleTargets = bestTargets(found)
        pp = {m["name"]: int(m.get("pp") or 0) for m in me.raw.get("moves") or []}
        if found and found[0].value > 0:
            best = found[0]
            aim = f" on {best.target.name.lower()}" if best.target is not None else ""
            after = (f", after {partner.name}'s {partner.raw['chosen_move']}"
                     if partner is not None and partner.raw.get("chosen_move") else "")
            kos = f", and should knock out {best.kos}" if best.kos else ""
            obs.recommendation = (
                f"CALCULATOR'S PICK: `use {best.move.lower()}{aim}` - about {best.value:.0f} damage lands on foes "
                f"still standing{after}{kos}. You do not have to take this advice, but you need a reason not to.")
        elif pp and all(v <= 0 for v in pp.values()):
            obs.recommendation = (
                f"CALCULATOR'S PICK: Struggle - every move of {me.name} is out of PP. `use` with any move name "
                f"picks FIGHT and the game struggles at a random foe; it hurts {me.name} by a quarter of the damage.")
        else:
            obs.recommendation = f"CALCULATOR'S PICK: none of {me.name}'s usable moves damages a foe still standing."

    def _fillBattle(self, obs: Observation, state: dict):
        if obs.doubleField:
            self._fillDouble(obs, state)
            return
        snap = Snapshot.capture(cast(MGBAClient, _CachedState(state)))
        obs.battleReport = _captureText(print_matchup, self.battle, snap)
        you, foe = snap.you, snap.foe
        if you is None or foe is None:
            return
        if (not obs.trainerBattle and obs.fix is not None and foe is not None
                and getattr(foe, "level", None) is not None and self.memory is not None):
            mw = self.memory.data.setdefault("met_wild", {})
            mp = mw.setdefault(obs.fix["mapName"], {})
            key = (foe.species or "").lower()
            lvl = int(foe.level)
            if key in mp:
                mp[key][0] = min(mp[key][0], lvl)
                mp[key][1] = max(mp[key][1], lvl)
            else:
                mp[key] = [lvl, lvl]

        names = move_names(snap.you_raw)
        obs.moveSlots = [(name, i) for i, name in enumerate(names)]
        obs.statusWarnings = self._statusWarnings(foe, names)

        rows = build_rows(self.battle, you, foe, names, snap.you_raw)
        # PP is a precondition, not a tiebreak. The rows are sorted by expected
        # damage alone, so the old pick would name a move at zero PP whenever it
        # was the strongest one - and this block is the most prescriptive line
        # in the whole report ("you need a reason not to"), so the model took
        # the advice, the game refused the move, and the turn was spent finding
        # that out. A move that cannot be picked is not the best move.
        best = next((r for r in rows if r.is_damaging and r.is_usable), None)
        spent = next((r for r in rows if r.is_damaging and not r.is_usable), None)
        self._foeKey = (foe.species, foe.level)
        catching = worthABall(obs)
        if catching:
            best = min((r for r in rows if r.is_damaging and r.is_usable),
                       key=lambda r: r.expected, default=None)
        plan = self._openerPlan(state, snap) if (best is not None and not catching) else []
        if catching and best is not None:
            obs.recommendation = (
                f"CALCULATOR'S PICK: {best.move.name} - lowest expected damage "
                f"({best.expected:.0f} per turn, {ko_text(best, foe)}, "
                f"{best.accuracy:.0%} accurate) to weaken the foe without "
                f"knocking it out, so it stays catchable. You do not have to "
                f"take this advice, but you need a reason not to.")
        elif plan:
            obs.recommendation = (
                f"CALCULATOR'S PICK: {plan[0]} - this foe goes down for the least HP with "
                f"{', then '.join(plan)}, the plan READINESS rates fights by. You do not have to "
                f"take this advice, but you need a reason not to.")
        elif best is not None:
            obs.recommendation = (
                f"CALCULATOR'S PICK: {best.move.name} - highest expected damage "
                f"of the moves you can still use ({best.expected:.0f} per turn, "
                f"{ko_text(best, foe)}, {best.accuracy:.0%} accurate). You "
                f"do not have to take this advice, but you need a reason not to.")
            # Named rather than silently skipped: a model that can see the
            # stronger move in the table and no mention of it in the pick reads
            # the pick as broken and argues with it.
            if spent is not None and spent.expected > best.expected:
                obs.recommendation += (
                    f" {spent.move.name} would hit harder but is out of PP - a "
                    f"Pokemon Center refills it.")
        elif rows and not any(r.is_usable for r in rows):
            obs.recommendation = (
                "CALCULATOR'S PICK: Struggle - every move is out of PP. `use` "
                "with any move name picks FIGHT and the game struggles; it "
                "hurts you by a quarter of the damage it does. Switch first "
                "if another Pokemon still has PP.")
        elif spent is not None:
            obs.recommendation = (
                f"CALCULATOR'S PICK: none - the only moves that damage this foe "
                f"are out of PP ({spent.move.name}). Switch, use an item, or run; "
                f"attacking now means Struggle, which hurts you too.")
        elif rows:
            obs.recommendation = ("CALCULATOR'S PICK: none of your moves damage "
                                  "this foe. Consider switching or running.")

    def _countTry(self, result: str):
        """One more use of the move a `use` result names, on the foe the report showed: _openerPlan's tries."""
        if (hit := _ATTACKING.search(result or "")) and self._foeKey is not None:
            key = (self._foeKey, hit.group(1))
            self._openerTries[key] = self._openerTries.get(key, 0) + 1

    def _openerPlan(self, state: dict, snap: Snapshot) -> list:
        """The duel plan's sleep and seed openers, then its attack, in a trainer battle; [] when attacking costs least.
        Not against wild Pokemon, where openers only burn PP. An opener tried OPENER_TRIES times on this foe is out."""
        if self.moveBook is None or snap.you is None or snap.foe is None \
                or int(state.get("enemy_party_count") or 0) <= 1:
            return []
        tried = {(self.moveBook.move(name) or {}).get("effect") for (foe, name), n in self._openerTries.items()
                 if foe == self._foeKey and n >= OPENER_TRIES}
        skip = tried | ({EFFECT_LEECH_SEED} if foeSeeded(self.client) else set())
        pp = {m["name"]: int(m.get("pp") or 0) for m in snap.you_raw.get("moves", []) if m.get("name")}
        return openerNow(self.battle.data, Combatant(snap.you_raw, snap.you, pp), Combatant(snap.foe_raw, snap.foe),
                         self.moveBook, skip)

    def _checkLearn(self, obs: Observation, state: dict, screen: dict):
        """Is the game asking which move to delete, and what should it be?

        Failing quietly is the right failure here. If the move book was never
        dumped, or the emulator refuses a read, the worst outcome is the report
        the harness produced before any of this existed - which is bad, but it
        is bad in the way it already was, and a turn that raises instead takes
        the whole run down over a prompt that appears twice an hour.
        """
        if self.moveBook is None:
            return
        try:
            pending = pendingLearn(self.moveBook, self.client, screen, state)
        except (MGBAError, ValueError, LearnError, KeyError):
            return
        if pending is None:
            return

        obs.learn = pending
        try:
            obs.learnBlock = learnReport(self.moveBook, pending,
                                         rankLearn(self.moveBook, pending))
        except (LearnError, KeyError, ValueError):
            obs.learn = None
            return

        # The two message stages really are yes/no questions, so they borrow the
        # machinery that answers those rather than growing a second pair of
        # verbs that mean the same thing.
        if pending.stage in ("question", "giveup"):
            menu = self.actions._readChoice(obs.inBattle)
            obs.choiceOpen = True
            obs.choiceCursor = menu.get("choice") or ""
        elif pending.stage == "intro":
            # The messages before the question are an ordinary text box, and A
            # is the only thing that moves them along - so they get the dialog
            # context, which takes the battle commands off the menu. Saying
            # nothing here would leave the model with `use` and `switch` during
            # the two turns that lead into the decision.
            obs.dialogOpen = True
            # And it gets the real text, which gStringVar4 does not have: in a
            # battle that buffer is still showing the last thing an NPC said.
            obs.dialogText = pending.text
            obs.dialogTextLive = True

    def _checkPendingForget(self, state: dict) -> str:
        """Did the move we deleted actually go, and did the new one arrive?

        The one action with no undo gets the most direct check in the harness:
        not PP, not a quantity, but the move list itself. A cursor that landed
        one row off deletes the wrong move and looks exactly like success from
        the outside, and this is the turn to say so - while the model still has
        the context to understand what happened.
        """
        pending, self._pendingForget = self._pendingForget, None
        if not pending:
            return ""

        mon = next((m for m in (state.get("party") or [])
                    if m.get("species") == pending["species"]), None)
        if mon is None:
            return ""
        names = {_norm(m.get("name", "")) for m in (mon.get("moves") or [])}
        if not names:
            return ""
        gone = _norm(pending["forgot"]) not in names
        arrived = _norm(pending["learned"]) in names
        if gone and arrived:
            return ""       # exactly what was asked for
        if not arrived and not gone:
            return (f"{pending['species']} still knows {pending['forgot']} and "
                    f"did not learn {pending['learned']} - nothing was deleted, "
                    f"so the prompt was probably answered some other way. Check "
                    f"the screen before trying again.")
        if arrived and not gone:
            return (f"{pending['species']} learned {pending['learned']}, but "
                    f"{pending['forgot']} is still there - a different move was "
                    f"deleted instead. Its moves are now "
                    f"{', '.join(m['name'] for m in mon.get('moves') or [])}.")
        return (f"{pending['forgot']} is gone but {pending['learned']} was not "
                f"learned. Its moves are now "
                f"{', '.join(m['name'] for m in mon.get('moves') or [])}.")

    def _checkPendingMove(self, state: dict, inBattle: bool) -> str:
        """Confirm the move we selected is the move whose PP went down.

        Selecting a move means navigating a cursor we can't read, so this is the
        cheapest honest check available: if a different move's PP dropped, the
        cursor was somewhere we didn't expect and the model deserves to be told
        rather than left wondering why it never used Ember.
        """
        pendings, self._pendingMove = self._pendingMove, None
        if not pendings or not inBattle:
            return ""

        battle = state.get("battle") or {}
        kept, said = {}, []
        for battler, pending in pendings.items():
            active = next((b for b in battle.get("battlers") or () if b.get("battler") == battler),
                          battle.get("player_active") or {})
            if active.get("species") != pending["species"]:
                continue
            current = {m["name"]: m["pp"] for m in active.get("moves", [])}
            if pending["name"] not in current:
                continue
            spent = [name for name, pp in current.items()
                     if pp < pending["pp"].get(name, pp)]
            if not spent:
                if battle.get("double"):
                    kept[battler] = pending  # the first of a double's choices spends its PP after the partner's
                continue     # the turn hasn't resolved yet; nothing to judge
            if pending["name"] in spent:
                continue
            said.append(f"the game used {spent[0]}, not {pending['name']} - the battle "
                        f"menu cursor was not where the harness expected. Re-check the "
                        f"move list before attacking again.")
        self._pendingMove = kept or None
        return " ".join(said)

    # ---- one turn ---------------------------------------------------------

    def step(self) -> dict:
        self.watcher.turnStarted()
        try:
            return self._turn()
        finally:
            self.watcher.turnEnded()

    def _turn(self) -> dict:
        self.turn += 1
        self.actions.turn = self.turn
        obs = self.observe()
        self.actions.observation = obs
        if self.cfg.gameBackend == "shadow":
            self._shadowLog()

        report = obs.render(self.cfg, self.history)
        self.lastReport = report
        print(f"\n{'=' * 72}")
        print(report)
        print("-" * 72)

        if obs.menuScreen in FIELD_MENUS and self._menuTurns > MENU_ESCAPE_TURNS:
            # A safety net, not the model's turn: it saw the menu block for MENU_ESCAPE_TURNS turns.
            command, reply, think = "(harness) press b", "", ""
            result = self.actions.leaveMenu(obs.menuScreen, self._menuTurns - 1)
            self._menuTurns = 0  # a menu B could not close gets the model's turns again first
            print(f"ACTION: {command}\nRESULT: {result}")
            entry = {"turn": self.turn, "action": command, "result": result,
                     "think": think, "inBattle": False}
            self.history.append(entry)
            self.memory.data["turns_played"] = self.turn
            self.memory.save()
            self._log(obs, report, reply, entry)
            return entry

        verb, args, reply = self.brain.decide(report, obs.screenshotPath,
                                              obs.legalVerbs())
        think = self._extractThought(reply)
        if think:
            print(f"MODEL: {think}")

        if verb is None:
            verb, args = self._fallback(obs)
            print(f"MODEL gave no usable command; falling back to `{verb}"
                  f"{' ' + ' '.join(args) if args else ''}`")
            print(f"  raw reply: {reply.strip()[:200]}")

        command = f"{verb} {' '.join(args)}".strip()
        print(f"ACTION: {command}")

        result = self._perform(verb, args, obs)
        print(f"RESULT: {result}")

        self._setPursuit(verb, args, result, obs.state)
        self._recordMove(verb, args, result, obs.state)
        self._countTry(result)
        if self.memory is not None:  # outside Memory.DEFAULTS: kept across a restart, dropped with a new save
            recordLosses(self.memory.data.setdefault("losses", {}), result, self.turn, obs.state.get("party") or [],
                         self.memory.data.get("fight_start"))

        # Tagged with the context it was chosen in, not the one it produced: a
        # `catch` that ends in a battle is still a thing you did on the map, and
        # filing it under the battle is how it disappears from the overworld
        # story it belongs to.
        entry = {"turn": self.turn, "action": command, "result": result,
                 "think": think, "inBattle": obs.inBattle, "refused": self.actions.lastRefused}
        self.history.append(entry)
        self.memory.data["turns_played"] = self.turn
        self.memory.data["last_action"] = command
        self.memory.data["pp_seen"] = self._pp.asDict()
        self.memory.save()
        self._log(obs, report, reply, entry)
        return entry

    def _perform(self, verb: str, args: list, obs: Observation) -> str:
        self.watcher.moving(verb, args)
        try:
            if verb == "use" and obs.inBattle:
                # Snapshot the PP before the taps so _checkPendingMove has a
                # baseline to compare against next turn.
                battle = obs.state.get("battle") or {}
                active = battle.get("player_active") or {}
                words, _aim = splitAim(args)
                hit = _bestMatch(" ".join(words), obs.moveSlots) if words else None
                if hit is not None:
                    self._pendingMove = {**(self._pendingMove or {}), battle.get("asking", 0): {
                        "name": hit[0],
                        "species": active.get("species"),
                        "pp": {m["name"]: m["pp"] for m in active.get("moves", [])},
                    }}
            outcome = self.actions.execute(verb, args)
            # Same arrangement for `forget`: the action knows which move it
            # aimed at, and next turn checks the party rather than trusting it.
            self._pendingForget = self.actions.lastForget
            return outcome
        except ActionError as exc:
            self._pendingMove = None
            return f"that didn't work: {exc}"
        except (MGBAError, ValueError) as exc:
            self._pendingMove = None
            return f"the emulator refused that: {exc}"

    def _fallback(self, obs: Observation):
        """What to do when the model produced nothing we could parse.

        With the map covered (dialog, cutscene) the only useful move is to
        advance the text; anywhere else, do nothing rather than press a button
        we didn't choose.
        """
        if obs.namingOpen:
            # Never a blind A here: on the keyboard screen the cursor may be
            # sitting on OK, and pressing it accepts whatever is typed.
            return "wait", ["1"]
        if not obs.inBattle and obs.fix is None:
            return "press", ["a"]
        return "wait", ["1"]

    @staticmethod
    def _extractThought(reply: str) -> str:
        match = re.search(r"^[\s>*\-]*think\s*[:\-]\s*(.+)$", reply or "",
                          re.IGNORECASE | re.MULTILINE)
        return match.group(1).strip().strip("*") if match else ""

    def _shadowLog(self):
        """One parity line a turn: the new snapshot beside the legacy reads, and every section they disagree on.

        Shadow never fails a turn. A failed read prints why and writes no line."""
        try:
            snapshot, legacy = game.read_with_legacy(self.client, rom=self.maps.rom)
            game.write_parity(self.cfg.logPath, game.parity_record(self.turn, snapshot, legacy))
        except (MGBAError, OSError, ValueError, struct.error) as exc:
            print(f"parity: no line this turn ({exc})")

    def _log(self, obs, report, reply, entry):
        if not self.cfg.logPath:
            return
        record = self._record(obs, report, reply, entry)
        with self.cfg.logPath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    def _record(self, obs, report, reply, entry) -> dict:
        asks = [] if entry["action"].startswith("(harness)") else list(self.brain.asks)  # the safety net asks nothing
        return {
            "time": datetime.now().isoformat(timespec="seconds"),
            "turn": entry["turn"], "commit": self.commit, "in_battle": obs.inBattle,
            "map": obs.fix["mapName"] if obs.fix else None,
            "tile": list(obs.fix["tile"]) if obs.fix else None,
            "report": report, "reply": reply,
            "action": entry["action"], "result": entry["result"],
            "asks": asks, "reasks": max(len(asks) - 1, 0),
        }

    # ---- run modes --------------------------------------------------------

    def run(self, maxTurns: int | None = None):
        print("\nPlaying. Ctrl-C to stop.")
        # Counted for this run, not since the save began: self.turn continues
        # across restarts so the objective clock survives them, which would
        # make `--turns 3` mean "stop at turn 3, i.e. immediately".
        taken = 0
        wasPaused = False
        try:
            while maxTurns is None or taken < maxTurns:
                if self.inbox is not None and self.inbox.stopped:
                    break
                if self.inbox is not None and self.inbox.paused:
                    if not wasPaused:
                        print("\n-- paused by operator --")
                        wasPaused = True
                    time.sleep(0.2)
                    continue
                if wasPaused:
                    print("-- resumed --")
                    wasPaused = False
                try:
                    self.step()
                    taken += 1
                except (MGBAError, ValueError) as exc:
                    print(f"Turn failed: {exc}")
                except ConnectionError as exc:
                    print(f"Lost the emulator: {exc}")
                    break
                except ollama.ResponseError as exc:
                    print(f"Ollama refused the request: {exc}")
                    break
                except httpx.TimeoutException:
                    break  # Brain._chat printed the give-up; exit 1 so start.sh restarts the runner
                time.sleep(self.cfg.turnDelay)
        except KeyboardInterrupt:
            print("\nStopped.")
        print(f"Played {taken} turn(s) this run ({self.turn} on this save).")

    def dryRun(self):
        """One turn that asks the model and prints its choice, executing nothing."""
        self.turn += 1
        obs = self.observe()
        self.actions.observation = obs
        report = obs.render(self.cfg, self.history)
        print(report)
        print("-" * 72)
        verb, args, reply = self.brain.decide(report, obs.screenshotPath,
                                              obs.legalVerbs())
        print(f"RAW REPLY:\n{reply}")
        print(f"\nPARSED: {verb} {args}  (not executed)")


# --------------------------------------------------------------------------
# Manual console — the same tool layer, driven by a human
# --------------------------------------------------------------------------

MANUAL_HELP = """Commands (the same grammar the model uses):
  <any game command>   press a / move up 3 / goto pokemon center / use ember ...
                       note <text> / check brock
  obs                  build and print this turn's report
  ask                  run one full model turn
  raw                  print the model's last raw reply
  memory               print memories.json as the harness sees it
  drop <text|all>      drop remembered notes matching that text
  help / quit

`forget` is a game command now - it deletes a move at a level-up prompt - so
the memory version is spelled `drop`.
"""


def manual(player: PlayerAI):
    print("=== player_ai manual console ===")
    print(MANUAL_HELP)
    player.actions.turn = player.turn
    obs = player.observe()
    player.actions.observation = obs
    print(obs.render(player.cfg, player.history))

    while True:
        try:
            line = input("\nplay> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        low = line.lower()

        try:
            if low in ("q", "quit", "exit"):
                break
            if low in ("help", "?"):
                print(MANUAL_HELP)
                continue
            if low in ("obs", "state", "report"):
                obs = player.observe()
                player.actions.observation = obs
                print(obs.render(player.cfg, player.history))
                continue
            if low == "ask":
                player.step()
                continue
            if low == "raw":
                print(player.brain.lastReply or "(nothing asked yet)")
                continue
            if low == "memory":
                print(json.dumps(player.memory.data, indent=2))
                continue
            # `forget` used to live here and mean "drop a memory". It is a game
            # command now - the one that deletes a move at a level-up prompt -
            # and two meanings for a word that destroys something in both
            # senses is not a collision worth keeping. The memory version moved
            # to `drop`; anyone reaching for the old spelling gets told so
            # rather than silently deleting notes about Growl.
            if low.startswith("drop"):
                target = line[len("drop"):].strip()
                if not target:
                    print("Usage: drop <text|all>")
                else:
                    print(f"dropped {player.memory.forget(target)} note(s)")
                continue

            parsed = parseCommand(line)
            if parsed is None:
                print(f"Not a command I know: {line!r}")
                continue
            obs = player.observe()
            player.actions.observation = obs
            outcome = player._perform(parsed[0], parsed[1], obs)
            # An operator typing `catch pidgey` in here means it just as much as
            # the model does, and the reminder is the same one either way.
            player._setPursuit(parsed[0], parsed[1], outcome, obs.state)
            print(outcome)
        except ConnectionError as exc:
            print(f"Lost the emulator: {exc}")
            break

    print("Disconnected.")


# --------------------------------------------------------------------------
# GUI mode — an operator console next to the terminal
# --------------------------------------------------------------------------


def runGui(player: PlayerAI, maxTurns: int | None):
    """Play with a Tkinter console alongside it: pause, resume, and hand the
    model a short-term request. All the usual THINK/ACTION/RESULT printing
    still happens in the terminal - the window only owns pause and input.

    Every submitted request is judged before the model ever sees it: a free
    instant filter, then a separate model call that reviews it against the
    current game state (see feasibility.py). That runs on its own thread too,
    so a slow judgment never stalls a turn or freezes the window.

    Tkinter needs the main thread, so the play loop runs on a background
    thread instead; every side only ever touches the shared OperatorInbox.
    """
    from feasibility import FeasibilityWorker, Referee
    from operator_gui import OperatorGui
    from operator_inbox import OperatorInbox

    inbox = OperatorInbox()
    player.inbox = inbox

    playThread = threading.Thread(target=lambda: player.run(maxTurns=maxTurns),
                                  daemon=True)
    playThread.start()

    referee = Referee(player.cfg.model, ollamaHost=player.cfg.ollamaHost,
                      timeout=player.cfg.modelTimeout)
    worker = FeasibilityWorker(inbox, referee,
                               getSituationReport=lambda: player.lastReport)
    worker.start()

    OperatorGui(inbox).run()   # blocks until the window is closed

    inbox.stop()
    playThread.join(timeout=5)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def buildConfig(args) -> Config:
    cfg = Config(model=args.model, ollamaHost=args.ollama_host,
                 mgbaHost=args.host, mgbaPort=args.port,
                 goal=args.goal or "", logPath=args.log)
    cfg.modelTimeout = args.model_timeout
    cfg.sendImage = not args.no_image
    cfg.showDestinations = not args.no_places
    cfg.temperature = args.temperature
    cfg.turnDelay = args.delay
    cfg.objectivesPath = Path(args.objectives).resolve()
    cfg.memoriesPath = Path(args.memories).resolve()
    cfg.useObjectives = not args.no_objectives
    cfg.think = args.think or False
    cfg.gameBackend = getattr(args, "game_backend", Config.gameBackend)
    if args.think:
        cfg.numPredict = max(cfg.numPredict, 1024)   # room to think AND answer
    if getattr(args, "num_predict", None):
        cfg.numPredict = args.num_predict
    if args.screenshot:
        cfg.screenshotPath = Path(args.screenshot).resolve()
    return cfg


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "\n").splitlines()[1])
    parser.add_argument("mode", nargs="?", default="play",
                        choices=("play", "once", "manual", "dry-run", "gui"))
    parser.add_argument("--model", default=Config.model)
    parser.add_argument("--ollama-host", default=None,
                        help="e.g. http://192.168.1.20:11434")
    parser.add_argument("--model-timeout", type=float, default=Config.modelTimeout,
                        help="seconds before an unanswered model call ends the run")
    parser.add_argument("--host", default=Config.mgbaHost)
    parser.add_argument("--port", type=int, default=Config.mgbaPort)
    parser.add_argument("--goal", default=None,
                        help="one line of intent shown to the model every turn")
    parser.add_argument("--turns", type=int, default=None,
                        help="stop after this many turns")
    parser.add_argument("--temperature", type=float, default=Config.temperature)
    parser.add_argument("--delay", type=float, default=Config.turnDelay,
                        help="seconds between turns")
    parser.add_argument("--screenshot", default=None,
                        help="where to write the frame the model sees")
    parser.add_argument("--think", action="store_true",
                        help="let a thinking model reason before answering "
                             "(slower, and it may never reach the ACTION line)")
    parser.add_argument("--no-image", action="store_true",
                        help="text-only prompts (for models without vision)")
    parser.add_argument("--no-places", action="store_true",
                        help="skip the walkable-destination survey each turn")
    parser.add_argument("--objectives", type=Path, default=Config.objectivesPath,
                        help="walkthrough to follow (objectives.json)")
    parser.add_argument("--memories", type=Path, default=Config.memoriesPath,
                        help="where progress and notes are stored")
    parser.add_argument("--no-objectives", action="store_true",
                        help="play with no walkthrough (notes still work)")
    parser.add_argument("--log", type=Path, default=None,
                        help="append every turn to this JSONL file")
    args = parser.parse_args()

    cfg = buildConfig(args)

    try:
        player = PlayerAI(cfg)
    except OSError as exc:
        print(f"Could not connect to mGBA on {cfg.mgbaHost}:{cfg.mgbaPort} - {exc}")
        print("Load mGBA/mgba_server.lua in mGBA (Tools > Scripting) and retry.")
        return 1

    with player:
        if args.mode != "manual":
            player.brain.preload()
        if args.mode == "manual":
            manual(player)
        elif args.mode == "dry-run":
            player.dryRun()
        elif args.mode == "once":
            player.step()
        elif args.mode == "gui":
            runGui(player, args.turns)
        else:
            player.run(maxTurns=args.turns)
    return 0


if __name__ == "__main__":
    sys.exit(main())
