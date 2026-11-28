"""The command table and the reply parser: what the model may say, and how its words become one command.

`COMMANDS` is the one table the prompt's command list and the dispatcher both read. `parseCommand` turns a
reply into (verb, args) and spell-corrects the verb. Nothing here touches the game.
"""

from __future__ import annotations

import difflib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from matching import _norm, _tokens

sys.path.insert(0, str(Path(__file__).resolve().parent / "mGBA"))
from mgba_client import BUTTONS

DIRECTIONS = ("Up", "Down", "Left", "Right")
DIR_ALIASES = {"u": "Up", "up": "Up", "n": "Up", "north": "Up",
               "d": "Down", "down": "Down", "s": "Down", "south": "Down",
               "l": "Left", "left": "Left", "w": "Left", "west": "Left",
               "r": "Right", "right": "Right", "e": "Right", "east": "Right"}


class ActionError(RuntimeError):
    """The command was understood but can't be run (bad argument, wrong screen)."""


@dataclass
class Command:
    name: str
    usage: str
    help: str
    aliases: tuple = ()
    context: str = "any"          # 'any' | 'battle' | 'overworld' | ... | 'listmenu': while a list menu is up


COMMANDS = (
    Command("press", "press <button> [times]",
            "Tap a button: a, b, up, down, left, right, start, select. "
            "Use this for dialog, menus and anything the other commands can't do.",
            aliases=("tap", "button", "hit")),
    Command("move", "move <up|down|left|right> [steps]",
            "Walk that way, one verified tile at a time. Stops early if blocked.",
            aliases=("walk", "step", "go"), context="overworld"),
    Command("goto", "goto <place>",
            "Walk all the way to one of the places listed above. Handles doors, "
            "routes and pathfinding for you, and with STRENGTH pushes the boulders the way needs.",
            aliases=("travel", "goto_place", "navigate"), context="overworld"),
    Command("talk", "talk [person]",
            "Walk up to someone on screen and talk to them, even while they move: `talk` picks the nearest, "
            "`talk <name>` the one named in PEOPLE NEAR YOU, e.g. `talk scientist`. When several share a name, add "
            "where its line says they stand, e.g. `talk youngster 2 up, 1 left`.",
            aliases=("speak",), context="overworld"),
    Command("examine", "examine [thing]",
            "Walk up to a thing on screen, face it and press A: `examine` picks the nearest, `examine <thing>` "
            "the one named in THINGS NEAR YOU, e.g. `examine sign`. When several share a name, add where its line "
            "says it is, e.g. `examine sign 1 down, 2 right`.",
            aliases=("inspect", "look"), context="overworld"),
    Command("heal", "heal",
            "Walk to the nearest Pokemon Center and step up to the nurse. "
            "Only worth it when the HEALING block above lists something a Pokemon Center would fix.",
            aliases=("pc", "center"), context="overworld"),
    Command("train", "train [party number, name or `team <level>`]",
            "Walk to the nearest wild grass and pace until something attacks. "
            "Use this to level up - you do not have to name a species, and "
            "nothing is expected to be caught. Only the Pokemon that fought gets XP, so `train` levels your lead. "
            "`train 2` moves party member 2 to slot 1, walks to the grass, and puts "
            "the lead from before back in slot 1 once the battle is over. `train team 30` does that for the lowest "
            "Pokemon under Lv30, one after another, until none is: run it again after each battle. Every Pokemon "
            "that fought in a battle shares its XP, so one that leads and is switched out after a single turn still "
            "gets a share. The battle is yours to play: nothing switches for you in it.",
            # Deliberately not "fight": that is `use`'s, and it means the FIGHT
            # button in a battle, which is the more urgent of the two readings.
            aliases=("grind", "level", "levelup"), context="overworld"),
    Command("catch", "catch <species>",
            "Walk to grass where that species lives and pace until one appears, "
            "so you can throw a ball at it. Only for when you actually want to "
            "own one - to level up, use `train`.",
            context="overworld"),
    Command("collect", "collect <item>",
            "Walk to the nearest uncollected item ball of that name and pick it up. `collect item ball` takes the "
            "nearest one of any name.",
            aliases=("pickup", "grab"), context="overworld"),
    Command("teach", "teach <move> <party number or name> [forget <move>]",
            "Teach the move in a TM or HM from your bag to one party member, e.g. `teach cut 3`. A party member "
            "who knows four moves needs `forget <move>`, e.g. `teach cut 1 forget growl`. An HM move cannot be "
            "forgotten later, and a TM is used up.",
            context="overworld"),
    Command("apply", "apply <move name> here",
            "Use a field move your party knows on the spot you are facing, e.g. `apply cut here`. "
            "It does not walk or pick a person or thing.",
            context="overworld"),
    Command("use", "use <move name>",
            "Attack with one of your moves. Name the move, e.g. `use ember`.",
            aliases=("attack", "fight", "move_use"), context="battle"),
    Command("switch", "switch <pokemon>",
            "Send out a different Pokemon from your party.",
            aliases=("swap", "sub"), context="battle"),
    Command("bag", "bag [item name]",
            "Use an item from your bag, e.g. `bag poke ball` or `bag potion` - "
            "it finds the right pocket and the right line for you. An ETHER is "
            "for one move: `bag ether tackle`, or with no move named the one with "
            "the fewest PP left. On the map it uses a medicine or a PP item on the "
            "Pokemon named (`bag potion 2`) or else the first who needs it, and an "
            "evolution stone on the Pokemon named (`bag moon stone 4`). In a "
            "battle, plain `bag` just opens it and leaves you to press the "
            "directions yourself.",
            # on the map too: Observation.offers
            aliases=("item", "items", "use_item", "throw"), context="battle"),
    Command("buy", "buy <item> [count]",
            "Inside a mart: walk to the clerk who sells it and buy that many, e.g. `buy potion 3` (1 if no count). "
            "What each clerk sells and the price is on its line in the places list.",
            aliases=("purchase", "shop"), context="overworld"),
    Command("run", "run",
            "Try to flee the battle. Only works against wild Pokemon.",
            aliases=("flee", "escape"), context="battle"),
    Command("note", "note <something worth remembering>",
            "Write one short fact into your memory so you still have it in a "
            "hundred turns: where a door was, what an NPC told you, what did "
            "not work.",
            aliases=("remember", "write")),
    Command("unnote", "unnote <words from a note>",
            "Drop a note you wrote that is no longer true, named by words from it, e.g. `unnote the gym door`. "
            "Every note containing those words goes."),
    Command("check", "check <trainer>",
            "Ask the damage calculator whether your party could beat a trainer "
            "you have beaten or lost to, and what to train.",
            aliases=("assess", "readiness", "scout")),
    Command("forget", "forget <move name>",
            "Pick which of the four old moves to delete so the new one can be "
            "learned, e.g. `forget growl`. The harness aims the cursor and "
            "confirms. This cannot be undone.",
            aliases=("delete", "replace", "overwrite"), context="learn"),
    Command("keep", "keep",
            "Turn the new move down and keep the current four. Backs out of "
            "the move list.",
            aliases=("skip", "refuse_move"), context="learn"),
    Command("name", "name <a short name>",
            "Type a name on the keyboard screen and confirm it. Give a cute or "
            "silly name of 1-10 letters, e.g. `name noodle`; the harness "
            "presses the keys.",
            aliases=("nickname", "call", "type"), context="naming"),
    Command("yes", "yes",
            "Answer YES to the YES/NO question on screen. Moves the cursor to "
            "YES and confirms it.",
            aliases=("confirm", "accept", "ok", "yeah", "yep", "sure"),
            context="choice"),
    Command("no", "no",
            "Answer NO to the YES/NO question on screen. Moves the cursor to NO "
            "and confirms it. Only pick this if you have read the question and "
            "mean it.",
            aliases=("decline", "refuse", "cancel", "nope"), context="choice"),
    Command("pick", "pick <line>",
            "Pick a line in the menu on screen by its words or its number from the top, e.g. `pick deposit` "
            "or `pick 2`. Moves the cursor there and presses A.",
            aliases=("choose",), context="listmenu"),
    Command("wait", "wait [seconds]",
            "Do nothing and let an animation or cutscene finish.",
            aliases=("idle", "nothing", "pass")),
)

# Verbs the parser will not spell-correct *into*. Everything else in here is
# worth guessing at, because guessing wrong costs a turn: a misread `goto` walks
# somewhere silly and the next turn walks back. An answer to a yes/no question
# is the one thing that cannot be taken back - the question is gone either way
# - so these two have to be spelled. See _parseLine.
NO_FUZZY = ("yes", "no")

# Why a command was refused, by the context we are actually in. Written as the
# reason plus what to do instead: "you can't do that" spends a turn, "you can't
# do that, here is the thing that works" spends a turn and buys a recovery.
CONTEXT_REFUSALS = {
    "naming": ("an on-screen keyboard is up, and every button press types a "
               "letter into the name - which is how a Pokemon ends up called "
               "FFFF. Answer with `name <what to call it>` and the keyboard is "
               "typed and confirmed for you. Whatever else was happening is "
               "waiting behind this screen and will still be there"),
    "choice": ("the game is asking you a yes/no question and nothing else can "
               "happen until you answer it. Use `yes` or `no`"),
    "learn": ("a move list is open, waiting for you to say which move to "
              "delete so a new one can be learned. Nothing else can happen "
              "until you answer. Use `forget <move name>`, or `keep` to turn "
              "the new move down"),
    "dialog": ("there is a text box on screen, and the game ignores every "
               "button except A and B until it is cleared. `press a` to "
               "advance it"),
    "battle": "you are in a battle, and that only works out on the map",
    "safari": ("this is a Safari Zone battle: your Pokemon do not fight, and its menu is BALL, BAIT, ROCK and "
               "RUN. Use `bag safari ball`, `bag bait`, `bag rock` or `run`"),
    "menu": ("a full screen is open over the map (the report's first block "
             "says which), and walking, talking and battle commands do nothing "
             "in it. Use `press`"),
    "overworld": "that only works during a battle, and you are not in one",
}

VERB_LOOKUP = {}
for _c in COMMANDS:
    VERB_LOOKUP[_c.name] = _c.name
    for _a in _c.aliases:
        # Two commands claiming one word is a silent bug: the table is built in
        # order, so the loser just quietly stops being reachable by that name,
        # and nothing about the command list shows it. Say so at import instead
        # of letting `fight` mean whichever command happens to be defined last.
        if _a in VERB_LOOKUP:
            raise ValueError(f"alias {_a!r} is claimed by both "
                             f"{VERB_LOOKUP[_a]!r} and {_c.name!r}")
        VERB_LOOKUP[_a] = _c.name

FUZZY_POOL = [_w for _w, _v in VERB_LOOKUP.items() if _v not in NO_FUZZY]


def _isPlaceholder(verb: str, words: str) -> bool:
    """`talk person` copies the usage line's `[person]`: it means no name, not a turn lost to "nobody is called person".

    Read from the usage text so the two stay in step when the help changes.
    """
    usage = next(c.usage for c in COMMANDS if c.name == verb)
    return bool(words) and _tokens(words) == _tokens(usage.split(" ", 1)[1])


# Anchored on the ACTION: line, but tolerant of the wrappers small models add
# around it (**ACTION:**, "action -", a bullet, a trailing period).
ACTION_RE = re.compile(r"^[\s>*\-•]*action\s*[:\-]?\s*(.+)$",
                       re.IGNORECASE | re.MULTILINE)
CLEAN_RE = re.compile(r"^[\s`*_\"'\[(]+|[\s`*_\"'.!\])]+$")


def parseCommand(reply: str):
    """Pull (verb, args) out of a model reply, or return None.

    Three passes, most trustworthy first: the ACTION: line the format asks for,
    a JSON object in case the model reached for tool-calling on its own, then
    any line whose first word is a verb we know - which catches the very common
    "it just answered `press a`" case.
    """
    if not reply:
        return None

    matches = ACTION_RE.findall(reply)
    for raw in reversed(matches):
        parsed = _parseLine(raw)
        if parsed:
            return parsed

    for blob in re.findall(r"\{[^{}]*\}", reply):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        verb = data.get("action") or data.get("command") or data.get("name")
        if verb:
            argument = data.get("argument") or data.get("arg") or data.get("target") or ""
            parsed = _parseLine(f"{verb} {argument}")
            if parsed:
                return parsed

    for line in reversed([ln for ln in reply.splitlines() if ln.strip()]):
        parsed = _parseLine(line)
        if parsed:
            return parsed
    return None


def _parseLine(line: str):
    """One candidate line -> (verb, args), if it starts with a command we know."""
    text = CLEAN_RE.sub("", line.strip())
    text = re.sub(r"^(?:think|reasoning|thought)\s*[:\-].*$", "", text,
                  flags=re.IGNORECASE).strip()
    if not text:
        return None
    tokens = [t for t in re.split(r"[\s,]+", text) if t]
    if not tokens:
        return None

    head = _norm(tokens[0])
    verb = VERB_LOOKUP.get(head)

    # A bare button or direction is an action even without a verb, and models
    # answer that way constantly.
    if verb is None and head in DIR_ALIASES:
        return "move", [DIR_ALIASES[head]] + tokens[1:]
    if verb is None and head.upper() in BUTTONS:
        return "press", tokens
    if verb is None:
        # Note the pool: difflib scores "now" against "no" at exactly the 0.8
        # cutoff, so a stray word of prose was being read as an answer to a
        # yes/no question. Those two are spelled or not meant.
        close = difflib.get_close_matches(head, FUZZY_POOL, n=1, cutoff=0.8)
        verb = VERB_LOOKUP[close[0]] if close else None
    if verb is None:
        return None

    args = [CLEAN_RE.sub("", t) for t in tokens[1:]]
    args = [a for a in args if a and _norm(a) not in ("to", "the", "at", "with")]

    # `move`/`go` reads as `goto` when what follows is a place, not a direction.
    if verb == "move" and args and _norm(args[0]) not in DIR_ALIASES:
        verb = "goto"
    return verb, args
