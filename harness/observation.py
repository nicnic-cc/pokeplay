"""The report the model reads each turn: the Observation dataclass and the text it renders from the game's state."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import dialog
import menus
import offmap
from battle_ram import (
    BAG_POCKETS,
    BATTLE_MENUS,
    BATTLE_MOVED,
    BATTLE_SAID,
    PARTY_SCREEN,
    SAFARI_NO_TRAINING,
    SAFARI_VERBS,
    SEND_OUT_HINT,
    partyMenuLine,
)
from commands import COMMANDS, Command
from matching import _norm, friendlyIds, friendlyMapName
from objectives import mapKey
from pursuit import Pursuit
from rommaps import POKE_BALLS

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "battle"))

from move_learn import SUMMARY_CALLBACK

if TYPE_CHECKING:
    from player_ai import Config

# Guess: a foe more than this many levels below the lead dies in one hit and
# teaches nothing. Used by the training dissuasion only.
TRAIN_LEVEL_MARGIN = 5


def worthABall(obs) -> bool:
    return (not getattr(obs, "trainerBattle", False)
            and not getattr(obs, "safariBattle", False)
            and not getattr(obs, "foeOwned", True)
            and getattr(obs, "balls", 0) > 0)


def wildLevelsTooLow(lead_level: int, met_ranges) -> bool:
    levels = [r[1] for r in met_ranges if isinstance(r, (list, tuple)) and len(r) >= 2 and r[1] is not None]
    return bool(levels) and max(levels) < lead_level - TRAIN_LEVEL_MARGIN


# How many characters of an open text box the report quotes: the whole gStringVar4 buffer (0x200 bytes).
DIALOG_TEXT_CAP = 512

# The full screens the model can open from START or a PC, measured from each: what to call it, and
# how to leave it. Each closes with B; the box's first B asks "Continue BOX operations?", and B
# answers NO.
FIELD_MENUS = {
    "0808CDAD": ("the PC's POKéMON Storage box",
                 "B, then B again at \"Continue BOX operations?\" closes it"),
    "08102525": ("the POKéDEX", "B closes it"),
    PARTY_SCREEN: ("the party menu", "B closes it"),
    SUMMARY_CALLBACK: ("a Pokemon's summary", "B goes back to the party menu, and B again closes that"),
    "08107F31": ("the bag", "B closes it"),
    "08089059": ("the TRAINER CARD", "B closes it"),
    "08088345": ("the OPTION screen", "B closes it"),
    "0809ADCD": ("the mart's BUY list", "B closes it, and a few more Bs leave the shop; `buy <item>` from the map is the way to buy"),
}
MENU_ESCAPE_TURNS = 5  # turns on one of FIELD_MENUS before the harness presses B out of it itself

# Map exits offered as destinations, so "leave town and go north" is something
# the player can ask for by name. Only the current map's exits and those one
# hop away: that is enough to get out of a building and out of a town, and it
# keeps the survey to a handful of extra route plans per turn.
EXIT_HOPS = 1
EXIT_CATEGORY = "exit"
NOT_BEEN = " (not been there yet)"  # an exit to a map not in Memory.visited


def _wares(stock) -> str:
    return ", ".join(f"{w.name} ${w.price}" for w in stock)


def takenMark(count: int, notBeen: bool = False) -> str:
    """What an exit line ends with after NOT_BEEN: how often the player arrived in its part of the map during this
    objective. A line that already says it is a map not been to leaves "not taken yet" off."""
    if count:
        return f"  taken {count} {'time' if count == 1 else 'times'} on this objective"
    return "" if notBeen else "  not taken yet"


@dataclass
class Observation:
    turn: int
    state: dict                         # full state dict
    fix: dict | None                    # locationTracker fix, None if unknown
    screen: dict = field(default_factory=dict)
    inBattle: bool = False
    battleReport: str = ""
    battleMessage: str = ""             # the battle's text box (battlePages), "" at "What will X do?"
    recommendation: str = ""
    healReasons: list = field(default_factory=list)  # what only a nurse fixes (heal.healReasons)
    healNotes: list = field(default_factory=list)    # what the bag or one more fight fixes
    healShop: tuple | None = None  # (map, steps, [(rommaps.Ware, label)]): PlayerAI._healShop
    respawn: str = ""                   # the town a blackout sends you to, from RAM (offmap.respawnAndHeals)
    lastHeal: dict | None = None        # {"turn", "map"} of the last nurse heal: PlayerAI._readHeals
    dexCounts: tuple | None = None      # (caught, seen) in the Kanto Pokedex, None before Oak gives it: PlayerAI._readDex
    wildHere: tuple = ((), 0)           # ([(seen species, caught, met range or None)], how many more not seen yet) on this map
    moveSlots: list = field(default_factory=list)   # [(moveName, slotIndex)]
    destinations: list = field(default_factory=list)
    screenshotPath: Path | None = None
    note: str = ""                      # harness-level warnings for the model
    objectiveText: str = ""             # from objectives.renderObjective
    routeText: str = ""                 # PlayerAI._routeBlock: the objective's route and the next map on it
    reviewTurns: int = 0                # Memory.reviewDue: turns with no new map entered, on the turn the review is asked
    hiddenPlaces: list = field(default_factory=list)   # patterns this objective hides
    hiddenReason: str = ""              # why, told to the model if it asks anyway
    hidden: int = 0                     # how many destinations were filtered out
    visited: set | None = None          # Memory.visited keys; None marks no exit
    namingOpen: bool = False            # the keyboard screen is asking for a name
    namingSoFar: str = ""               # what is already typed into it
    menuScreen: str = ""                # callback2 of a full screen over the map (PlayerAI._menuScreen)
    held: bool = False                  # the game holds the player with no box drawn: a field menu (START, the PC's)
    menu: dict | None = None            # a list menu up, from RAM (menus.read): its lines and the cursor's line
    liveRequest: str = ""               # a short-term ask from the operator GUI
    requestBlock: str = ""              # how the report shows it (Watcher.requestBlock)
    dialogOpen: bool = False            # a message box is covering the screen
    dialogText: str = ""                # what it says, if gStringVar4 is known
    dialogTextLive: bool = False        # ...and that text is current, not stale
    choiceOpen: bool = False            # a YES/NO menu is waiting on an answer
    choiceCursor: str = ""              # which of the two it is currently on
    noDialogNotice: str = ""            # the button (A or B) last pressed at no box; say so outright
    lostOnMap: bool = False             # our tile is one nobody could stand on
    pursuit: Pursuit | None = None    # the walking goal still outstanding
    pursuitFailed: dict | None = None  # Memory.failedMove of that goal from this map
    foeSpecies: str = ""                # who is across from us, in battle
    trainerBattle: bool = False         # more than one enemy Pokemon: not wild
    foeFainted: bool = False            # in battle, the foe across from us is at 0 HP
    statusWarnings: tuple = ()          # status moves that would fail on the foe's present status
    doubleField: list = field(default_factory=list)   # doubles.Battler on the field in a double, [] in a single
    doubleTargets: dict = field(default_factory=dict)  # {MOVE: battler} the pick aims each one-target move at
    foeOwned: bool = False             # a wild foe of a species the Pokedex marks caught
    foeCount: int = 0                   # a trainer's Pokemon, the balls the game shows
    foeLeft: int = 0                    # ...of those, how many can still fight
    sendOut: bool = False               # the party menu up must send someone out (sendOutMenu)
    sendOutAble: tuple = ()             # ...and who it can send: "NAME (SPECIES) hp/max", not out, not fainted
    partyMenu: dict | None = None       # one Pokemon's menu open on the party list (partySubmenu)
    itemUse: str = ""                   # what the party screen asks while a bag item is in use (itemUseLine)
    changeOffer: str = ""               # a trainer's offer to change Pokemon: "question", "list" (changeOffer) or ""
    nextFoe: str = ""                   # the Pokemon that trainer sends out next (nextFoe)
    balls: int = 0                      # Poke Balls in the bag, all kinds
    safari: dict | None = None          # Safari Balls and steps left in the Safari Zone (safariCounts)
    safariBattle: bool = False          # the battle's menu is BALL, BAIT, ROCK and RUN
    learn: Any = None                   # move_learn.Pending, if a prompt is up
    learnBlock: str = ""                # the ranked advice for that prompt
    teachBlock: str = ""                # teach.block: an HM nobody knows, and whom to teach it
    mapItems: list = field(default_factory=list)  # Actions.mapItems: what `bag` uses on the map
    screenMap: str = ""                 # the screen as text (tiles.screenMap), out of battle
    onWarp: dict | None = None          # the warp under @ (tiles.warpUnder), out of battle
    people: str = ""                    # PEOPLE and THINGS NEAR YOU (npcs.report), out of battle
    canExamine: bool = True             # something on screen for `examine` (follow.things), out of battle
    toldBlock: str = ""                 # what the last closed box said (dialog.Conversation.update)
    lossBlock: str = ""                 # lossBlock: trainers lost to and not beaten since, out of battle
    trainGo: str = ""                   # the trainer READINESS calls READY and the model lost to, with no train push left
    marts: list = field(default_factory=list)  # [(map, rommaps.Mart)] selling now on this map and maps visited

    # ---- rendering --------------------------------------------------------

    def render(self, cfg: Config, history: list) -> str:
        blocks = [f"=== TURN {self.turn} ==="]
        if cfg.goal:
            blocks.append(f"WHAT YOUR OPERATOR ASKED FOR: {cfg.goal}")
        if self.requestBlock:
            blocks.append(self.requestBlock)
        if self.objectiveText:
            blocks.append(self.objectiveText)
        if self.routeText:
            blocks.append(self.routeText)
        if self.reviewTurns:
            blocks.append(f"REVIEW\n  You have been on this objective {self.reviewTurns} turns without entering a "
                          "map you had not entered before.\n  Read the notes above first. Reply with one "
                          "`note <text>` command naming one thing you tried since your last note that those notes "
                          "do not already say, and one thing you have not tried.\n  Do not repeat a note above. If "
                          "you cannot name anything new, act normally instead.")
        if not self.inBattle:
            blocks.append(self.lossBlock)
        # Before anything else about the world: if a box or a keyboard is up,
        # none of the world matters this turn.
        if self.namingOpen:
            blocks.append(self._namingBlock())
        elif self.menuScreen:
            blocks.append(self._menuBlock())
        elif self.dialogOpen:
            blocks.append(self._dialogBlock())
            # After the box, not instead of it: the model still needs to know
            # it cannot walk, and this is the part it must not skim.
            if self.choiceOpen:
                blocks.append(self._choiceBlock())
            elif self.menu and not self.held:
                blocks.append(self._listMenuBlock())
        elif self.menu:
            blocks.append(self._listMenuBlock())
        elif self.noDialogNotice:
            blocks.append(self._noDialogBlock())
        blocks.append(self.toldBlock)  # right after the box block: what the closed box said goes in front
        blocks.append(self._situation())
        if self.learn is not None:
            # Deliberately instead of the battle report, not alongside it. The
            # game is still `in_battle` here, so everything the battle branch
            # below prints is true of the fight underneath and false of the
            # screen: a damage table invites `use ember`, `use` is four button
            # presses, and those presses go into a move list. The two blocks
            # cannot both be obeyed, so only one of them is shown.
            blocks.append(self.learnBlock)
        elif self.inBattle and self._screenCovered():
            # A battle is still running underneath a nickname keyboard - the
            # catch succeeded, the screen moved on, and in_battle stays set
            # until the naming is done. Everything the battle branch prints
            # below invites a battle command, and every battle command in here
            # is four or five button presses. Printed under "an on-screen
            # keyboard is up", that is a straight contradiction, and the model
            # settles it the way anyone would: by believing the bigger, more
            # concrete half and answering the battle. The presses then go into
            # the keyboard, and the Pokemon you just caught ends up called
            # TUNOIJDEXM. So while the screen is covered, the battle is not
            # asking you anything, and the report does not pretend otherwise.
            pass
        elif self.inBattle and self.safariBattle:
            # No damage table, party or bag: none of them takes part, and `use` would throw a ball.
            blocks += [self._safariBlock(), self._ownedFoe()]
        elif self.inBattle:
            blocks.append(self.battleReport)
            if self.trainerBattle and self.doubleField:
                # "1 more to send out" read as a foe to come while it already stood on the field
                standing = sum(1 for b in self.doubleField if b.alive and not b.ours)
                blocks.append(f"TRAINER BATTLE: they have {self.foeCount} Pokemon, {standing} on the field and "
                              f"{max(0, self.foeLeft - standing)} more to come. You cannot run.")
            elif self.trainerBattle:
                # Without it the model reads the first foe's faint as the
                # battle's end. The game shows these as balls, so a player knows.
                blocks.append(f"TRAINER BATTLE: the trainer has {self.foeCount} Pokemon, "
                              f"{self.foeLeft} still able to fight. You cannot run.")
            # A fainted foe leaves only text to press through, and a send-out
            # menu only a switch: a pick then invites a move that cannot land.
            if self.recommendation and not self.foeFainted and not self.sendOut:
                blocks.append(self.recommendation)
            # Deliberately after the calculator's pick. In a catch it advises
            # weakening, but the catch block still has the last word.
            blocks += [self._pursuitBlock(cfg), self._ownedFoe()]
            blocks += self.statusWarnings
            # The party matters in battle too - `switch` is only a real option
            # if the model can see what else is alive and how healthy it is.
            blocks.append(self._party())
            blocks.append(self._bag(cfg.bagLimit))
        else:
            if not self._screenCovered():
                blocks += [self.screenMap, self.people]
            blocks.append(self._party())
            blocks.append(self._pokedex())
            blocks.append(self.teachBlock)
            # `heal` is a walking command, so it belongs with the places for
            # exactly the same reason: offering it while a box is up would
            # contradict the block that just said you cannot walk.
            if not self._screenCovered():
                blocks.append(self._mapBag())
                blocks.append(self._healing())
            # No point listing places to walk to in the same breath as
            # refusing to walk - that is the contradiction the model would
            # resolve by walking.
            if cfg.showDestinations and not self._screenCovered():
                blocks.append(self._places(cfg.destinationLimit))
            # Out here it is a reminder rather than a correction, so it sits
            # with the other things you could walk to and do.
            blocks.append(self._pursuitBlock(cfg))
        if self.note:
            blocks.append(f"NOTE: {self.note}")
        if history:
            blocks.append(self._history(history, cfg.historyLength))
            blocks.append(self._recall(history, cfg.recallLength))
        blocks.append(self._commandHelp())
        return friendlyIds("\n\n".join(b for b in blocks if b))

    def _screenCovered(self) -> bool:
        """Something has taken the pad: a keyboard, or a text box.

        Not "can I walk" - that was the only thing it used to gate, but it is
        the same question for a battle. Whatever is underneath, while one of
        these is up every button press belongs to it.
        """
        return (self.namingOpen or bool(self.menuScreen)
                or self.dialogOpen)

    def legalVerbs(self) -> set:
        """The commands this turn's report offers - the menu, as a set."""
        return {c.name for c in COMMANDS if self.offers(c)}

    def offers(self, command: Command) -> bool:
        """Whether this turn's report offers the command: its context, a list menu for a listmenu one, switch at a
        trainer's change question, or bag on the map. Not "any" for bag: that would offer it on a naming keyboard."""
        if command.name == "examine" and not self.canExamine:
            return False
        return (command.context in ("any", self.context) or (command.context == "listmenu" and bool(self.menu))
                or (self.context == "safari" and command.name in SAFARI_VERBS)
                or (command.name == "switch" and self.changeOffer == "question")
                or (command.name == "bag" and self.context == "overworld"))

    @property
    def context(self) -> str:
        """Which slice of the command table is legal right now.

        One definition, used twice: to decide what the report offers (below)
        and to decide what Actions.execute will actually run. Those used to be
        the same list only by coincidence - the report would take `bag` off the
        menu during a naming screen and the harness would still happily run it,
        which is how the keyboard got typed into.
        """
        if self.namingOpen:
            return "naming"
        if self.menuScreen:
            return "menu"
        # Ahead of the battle branch, and ahead of `choice` only for the list
        # stage: the two message stages of a learn prompt really are yes/no
        # questions and are answered with the commands that answer those. The
        # list is its own thing, and every battle command is wrong while it is
        # up.
        if self.learn is not None and self.learn.stage == "list":
            return "learn"
        if self.choiceOpen:
            # A question is its own context, and a narrower one than dialog:
            # `press` stays available, but `yes` and `no` are the answers, and
            # listing them is what keeps the model from reaching for B.
            return "choice"
        if self.dialogOpen:
            return "dialog"
        if self.inBattle:
            return "safari" if self.safariBattle else "battle"
        return "overworld"

    def _safariBlock(self) -> str:
        balls = (self.safari or {}).get("balls", 0)
        foe = f"the wild {self.foeSpecies}" if self.foeSpecies else "the wild Pokemon"
        return "\n".join([
            "SAFARI ZONE BATTLE",
            "  Your Pokemon do not fight here. The battle menu is BALL, BAIT, ROCK and RUN.",
            f"  `bag safari ball` throws one of your {balls} Safari Balls at {foe}.",
            "  `bag bait`: it is less likely to run away, and harder to catch.",
            "  `bag rock`: it is easier to catch, and more likely to run away.",
            "  `run` leaves the battle. The foe may run away after any turn."])

    def _ownedFoe(self) -> str:
        if self.trainerBattle or self.safariBattle:
            return ""
        if not self.foeOwned:
            balls = "you have no Poke Balls - buy some at a mart first" if not self.balls else "weaken it first, then `bag poke ball`"
            return (f"YOU DO NOT HAVE THIS POKEMON YET\n  {self.foeSpecies.upper()} is not in your Pokedex, so a "
                    f"ball can catch it. {balls}.")
        leave = "`run`, and look for one you do not have" if self.safariBattle else "Win the fight or `run`"
        return (f"YOU ALREADY HAVE A {self.foeSpecies.upper()}\n  The Pokedex marks it caught, and one of each is "
                f"enough, so a ball thrown at it is refused. {leave}.")

    def _menuBlock(self) -> str:
        name, leave = FIELD_MENUS.get(self.menuScreen, ("", ""))
        if not name:
            return "\n".join([  # noqa: FLY002 - one prompt line per item
                "A FULL SCREEN IS UP, COVERING THE MAP.",
                ("  You are not on the map: walking, talking and `goto` do "
                 "nothing here. Look at the screenshot and use `press` for "
                 "what it asks.")])
        if self.partyMenu:
            leave = "B goes back to the party list, and B again closes that"
        on = self.itemUse or (self.partyMenu and partyMenuLine(self.partyMenu))
        return "\n".join([
            f"A FULL SCREEN IS OPEN OVER THE MAP: {name}.",
            *([f"  On it, {on}."] if on else []),
            ("  You are not on the map: walking, talking and `goto` do nothing "
             "until it is closed." + ("" if self.itemUse else f" {leave[0].upper()}{leave[1:]}.")),
            (f"  The arrows only move around inside it. Left open for "
             f"{MENU_ESCAPE_TURNS} turns, the harness closes it for you.")])

    def _namingBlock(self) -> str:
        if intro := offmap.namingBlock(self.state, self.namingSoFar):
            return intro
        lines = ["THE GAME IS ASKING YOU TO NAME SOMETHING.",
                 ("  An on-screen keyboard is up. Do NOT try to walk or to press "
                 "letters one at a time - that is how a Pokemon ends up called "
                 "FFFF.")]
        if self.namingSoFar:
            lines.append(f'  Typed so far (it will be cleared first): '
                         f'"{self.namingSoFar}"')
        lines.append("  Answer with `name <what to call it>`, using 1-10 "
                     "letters, and the keyboard will be typed and confirmed for "
                     "you.")
        # A nickname is the one thing in this whole run that is purely the
        # model's own, and it is stuck on that Pokemon for the rest of the
        # playthrough - so ask for something with a bit of character. It also
        # makes every later report easier to read: SPARKY and PEBBLES are
        # easier to tell apart at a glance than PIKACHU and GEODUDE.
        lines.append("  Make it cute or silly - a pun on the species, a food, "
                     "a tiny joke. SPARKY, NOODLE, SIR LEAF and BONK are all "
                     "better than naming it after its own species. Letters and "
                     "spaces only, and pick something you have not used on "
                     "another Pokemon already.")
        return "\n".join(lines)

    def _dialogBlock(self) -> str:
        if self.held and self.menu:
            return self._listMenuBlock()
        if self.held:
            return "\n".join([  # noqa: FLY002 - one prompt line per item
                "THE GAME IS HOLDING YOU: A BOX, A MENU OR A SCENE IS UP.",
                ("  You cannot walk until it ends. Look at the screenshot to "
                 "see which it is."),
                ("  In a menu (the PC's, a shop's) the arrows move the cursor, "
                 "A picks the line it is on and B backs out. In text, A reads on.")])

        lines = ["A TEXT BOX IS OPEN ON SCREEN."]
        if self.dialogText:
            flat = " ".join(self.dialogText.split())
            lines.append(f'  It says: "{flat[:DIALOG_TEXT_CAP]}"')
            # Only hedge when the text is actually hedgeable. gStringVar4 keeps
            # the last message long after its box has gone, so the caveat is
            # honest there - but a battle message is read live out of its own
            # buffer, and warning the model that accurate text might be stale
            # teaches it to ignore the one line on screen that is certain.
            if not self.dialogTextLive:
                lines.append("  (That text is the last message the game wrote, "
                             "which it keeps after a box closes - so it may be "
                             "older than what is on screen.)")
        lines.append("  While text is on screen the game ignores every button "
                     "except A and B. You cannot walk anywhere, and no amount "
                     "of moving will change that.")
        # With a menu up these two buttons stop being "advance" and "also
        # advance" and become two different answers, so the advice above it has
        # to be withdrawn rather than added to.
        if self.choiceOpen:
            lines.append("  This box is NOT waiting to be advanced - see the "
                         "question below it.")
        else:
            lines.append("  Press A to advance the text. Long conversations take "
                         "several presses; keep going until the box is gone.")
        if self.dialogText:
            lines.append(dialog.READ_IT)
        return "\n".join(lines)

    def _listMenuBlock(self) -> str:
        says = [f'  The text box says: "{" ".join(self.dialogText.split())[:DIALOG_TEXT_CAP]}"'] if self.dialogText else []
        return "\n".join([
            "THE GAME IS HOLDING YOU: A MENU IS UP. YOU CANNOT WALK UNTIL IT CLOSES.",
            f"  {menus.describe(cast(dict, self.menu))}",  # every caller tests self.menu
            *says,
            ("  `pick <line>` picks a line by its words or number, e.g. `pick 2`. Up and down move the cursor, "
            "A picks the line it is on, B backs out.")])

    def _choiceBlock(self) -> str:
        """Say that the box is a question, and that B is one of the answers.

        This is the block that stops a starter going unnamed. Every other piece
        of the report treats a message box as something to get through: "press A
        to advance", "keep going until the box is gone", "the game ignores every
        button except A and B". All of that is true of a wall of text and all of
        it is wrong here, because B is not a faster A - it is NO. A model that
        has been told twice that B is safe will use it, the question is answered
        no, and the one naming screen in the run is gone for good with nothing on
        screen to suggest anything was missed.

        So the question is quoted on its own, the two buttons are given their
        real meanings, and `yes`/`no` are offered so the answer never has to be
        assembled out of cursor moves.
        """
        lines = ["THE BOX IS ASKING YOU A QUESTION - YES or NO."]
        if self.dialogText:
            flat = " ".join(self.dialogText.split())
            lines.append(f'  The question: "{flat[:200]}"')
        if self.choiceCursor:
            lines.append(f"  The cursor is on {self.choiceCursor.upper()} right "
                         f"now. A picks whatever it is on.")
        lines.append("  B does NOT skip this and it does NOT advance the text. "
                     "B answers NO. So does walking away from it - there is no "
                     "neutral button here, and no way to come back and answer "
                     "again later.")
        lines.append("  Answer with `yes` or `no`, which moves the cursor and "
                     "confirms for you. Decide which one you actually want "
                     "before you answer.")
        # The question that costs the most to get wrong, and the one the model
        # is most likely to reflex past, because it arrives in the middle of a
        # long unskippable conversation where B really had been harmless.
        if "nickname" in self.dialogText.lower():
            lines.append("  This one is the nickname prompt. YES opens the "
                         "keyboard and lets you name it; NO leaves it called "
                         "after its own species forever. You want YES.")
        return "\n".join(lines)

    def _noDialogBlock(self) -> str:
        """Contradict the hallucination outright, once it has started.

        Saying nothing about dialog is not the same as saying there is none.
        The model is looking at a 240x160 screenshot with a strong prior that
        a gym contains a trainer who talks, and silence in the report leaves
        that prior unopposed - it will narrate a conversation nobody is
        having and press A at it indefinitely. Only shown once the pressing
        has actually started, so an ordinary turn is not cluttered with a
        denial of something nobody suggested.
        """
        button = self.noDialogNotice
        again = f"  Pressing {button} again will do the same nothing."
        if button == "A":  # only A talks to someone
            again += (" To talk to someone you have to be standing next to them and facing "
                      "them - use `goto` to walk to them by name, which handles that for you.")
        return "\n".join([
            "THERE IS NO TEXT BOX ON SCREEN.",
            (f"  You pressed {button} and nothing answered. Whatever the screenshot "
            "looks like, nobody is talking to you: there is no conversation "
            "to advance and no menu waiting on you."),
            again])

    def _situation(self) -> str:
        p = self.state.get("player", {})
        lines = ["WHERE YOU ARE"]
        if self.inBattle:
            lines.append("  You are in a BATTLE. The overworld map is not visible.")
            menu = BATTLE_MENUS.get(self.screen.get("callback2"), "")
            active = (self.state.get("battle") or {}).get("player_active") or {}
            out = f"{active.get('nickname') or active.get('species', '?')} ({active.get('species', '?')})"
            if menu and self.learn is None and self.sendOut:
                lines.append(f"  The {menu} is open over the battle: {SEND_OUT_HINT}.")
                # The model read four 0 HP rows in the party as "all fainted" and wrote it was soft-locked.
                lines.append("  Able to fight: " + (", ".join(self.sendOutAble) or "nobody") + ".")
            elif menu and self.learn is None and self.changeOffer == "list":
                lines.append(f"  The {menu} is open over the battle: you are choosing who faces {self.nextFoe}. "
                             f"`switch <name>` sends that one in, B keeps {out} in. {self.nextFoe} comes out "
                             f"either way.")
            elif menu and self.learn is None and self.itemUse:
                lines.append(f"  The {menu} is open over the battle: {self.itemUse}.")
            elif menu and self.learn is None:
                lines.append(f"  The {menu} is open over the battle." + (
                    "" if self.partyMenu else " Press B to back out to the battle menu."))
            elif self.battleMessage:
                lines.append(f'  The battle\'s text box says: "{self.battleMessage}"')
            if menu and self.learn is None and self.partyMenu and not self.itemUse:
                lines.append(f"  On it, {partyMenuLine(self.partyMenu)}.")
            if self.changeOffer == "question" and not menu:
                lines.append(f"  The trainer is about to send out {self.nextFoe}, and you may change Pokemon "
                             f"before it does. `no` keeps {out} in, `switch <name>` sends that one in instead, "
                             f"and A answers YES and opens the party list.")
            # A menu's own line says how to leave it: an A here would open what the cursor is on
            elif self.doubleField and not menu and not self.foeFainted and (
                    fallen := [b.name for b in self.doubleField if not b.ours and not b.alive]):
                standing = " and ".join(b.name for b in self.doubleField if not b.ours and b.alive)
                lines.append(f"  {' and '.join(fallen)} has fainted. {standing} is still fighting.")
            elif self.foeFainted and not menu:
                # A model reads 0 HP as the battle being over and reaches for
                # map commands while the EXP and prize text still has to play.
                # Not "the battle is ending": a trainer may send out another.
                foe = "Both foes on the field have" if self.doubleField else "The foe has"
                if self.trainerBattle and self.foeLeft:
                    lines.append(f"  {foe} fainted, but the trainer has {self.foeLeft} more "
                                 "Pokemon to send out. Press A to move the text on.")
                else:
                    lines.append(f"  {foe} fainted, but the battle is not over yet: "
                                 "the game still has text to show. Press A to move it on. "
                                 "This report will say when you are back on the map.")
        elif self.menuScreen:
            lines.append("  Map:   behind the screen above; you are back on it "
                         "once that closes.")
        elif self.fix is not None:
            lines.append(f"  Map:   {self.fix['mapName']}  "
                         f"tile {tuple(self.fix['tile'])}")
            if line := self._onWarpLine():
                lines.append(f"  {line}")
        else:
            lines.append("  Map:   unknown - a dialog box, a cutscene or a "
                         "screen transition is covering the map.")
        lines.append(f"  RAM:   position ({p.get('x')}, {p.get('y')})  "
                     f"map id ({p.get('map_bank')}, {p.get('map_number')})")
        lines.append(f"  Money: ${p.get('money', 0):,}   Badges: {p.get('badges', 0)}")
        if self.safari:
            lines.append(f"  Safari Zone: {self.safari['steps']} steps and {self.safari['balls']} Safari Balls left. "
                         f"When either runs out, the game sends you back to the gate. {SAFARI_NO_TRAINING}")

        # The message text deliberately isn't repeated here: gStringVar4 keeps
        # the last thing said long after its box has closed, so quoting it
        # unconditionally would put words on screen that aren't there. When a
        # box really is up, the block above has already shown them.
        return "\n".join(lines)

    def _onWarpLine(self) -> str:
        """The warp the player stands on, which the screen's @ hides: arrived on stairs, the model walked off them
        straight back the way it came, turn after turn."""
        warp = self.onWarp
        if not warp:
            return ""
        to = f" to {friendlyMapName(warp['toMap'])}" if warp["toMap"] else ""
        line = f"You are standing on the {warp['word']}{to}."
        if warp["step"]:
            line += f" A step {warp['step'].lower()} takes {'them' if warp['word'] == 'stairs' else 'it'}."
        return line

    def _party(self) -> str:
        party = self.state.get("party") or []
        if not party:
            return "YOUR PARTY\n  (empty)"
        lines = ["YOUR PARTY"]
        for i, pk in enumerate(party, 1):
            status = "" if pk.get("status") == "OK" else f" [{pk.get('status')}]"
            pct = 100 * pk.get("hp", 0) / max(1, pk.get("max_hp", 1))
            types = pk.get("type1", "?")
            if pk.get("type2") and pk["type2"] != pk.get("type1"):
                types += f"/{pk['type2']}"
            moves = ", ".join(f"{m['name']}({m['pp']}pp)" for m in pk.get("moves", []))
            lines.append(f"  {i}. {pk.get('nickname')} ({pk.get('species')}) "
                         f"Lv{pk.get('level')}  HP {pk.get('hp')}/{pk.get('max_hp')} "
                         f"({pct:.0f}%)  {types}{status}")
            if moves:
                lines.append(f"     moves: {moves}")
        return "\n".join(lines)

    def _bag(self, limit: int) -> str:
        """What you are carrying, by name, so an item can be asked for by name.

        The bag is the one part of the save that appeared nowhere in this report
        before, which left the model choosing items it could not know it had -
        and the only way to find out was to open the bag and go looking, which
        is the wandering this block exists to stop. Listing it also makes `bag
        <item>` usable the first time: a name copied off the report always
        matches.

        Key items are counted rather than named on purpose. Naming them invites
        trying one, and nothing in that pocket does anything in a battle.
        """
        bag = self.state.get("bag") or {}
        lines = ["WHAT IS IN YOUR BAG  (command: bag <item name>)"]
        usable = 0
        for key, label in BAG_POCKETS:
            entries = bag.get(key) or []
            if key == "key_items":
                if entries:
                    lines.append(f"  {label}: {len(entries)} of them, and none "
                                 f"of them does anything in a battle. There is "
                                 f"no reason to open this pocket.")
                continue
            # Named items the game refuses in a battle get tried over and over
            # (an Escape Rope against a trainer), so they are only counted.
            unusable = sum(1 for e in entries if e.get("battle_usage") == 0)
            entries = [e for e in entries if e.get("battle_usage") != 0]
            if not entries:
                lines.append(f"  {label}: " + (f"{unusable} item(s), none usable "
                             f"in a battle." if unusable else "empty."))
                continue
            usable += len(entries)
            names = ", ".join(f"{e.get('name')} x{e.get('quantity')}"
                              for e in entries[:limit])
            if len(entries) > limit:
                names += f", and {len(entries) - limit} more"
            if unusable:
                names += (f" (and {unusable} that "
                          f"{'does' if unusable == 1 else 'do'} nothing in a battle)")
            lines.append(f"  {label}: {names}")
        if not usable:
            return ("WHAT IS IN YOUR BAG\n  Nothing you could use in a battle. "
                    "Fight, switch or run.")
        lines.append("  Name the item and the pocket is handled for you: `bag "
                     "poke ball`, `bag potion`. You never need to press left or "
                     "right to change pocket yourself.")
        return "\n".join(lines)

    def _mapBag(self) -> str:
        """The bag's medicines and PP items: the battle's bag block shows only in battle, and HEALING's advice to
        use one needs the count. A stone names whom it evolves, as the party screen does."""
        party = self.state.get("party") or []

        def entry(name: str, count: int, slots: list) -> str:
            fits = ", ".join(f"{i + 1}. {party[i].get('nickname') or party[i].get('species')} "
                             f"({party[i].get('species')})" for i in slots if i < len(party))
            return f"{name} x{count}" + (f" (evolves {fits})" if fits else "")

        return ("BAG: " + ", ".join(entry(*item) for item in self.mapItems)) if self.mapItems else ""

    def _pokedex(self) -> str:
        if self.dexCounts is None:
            return ""
        caught, seen = self.dexCounts
        lines = [f"POKEDEX: {caught} caught, {seen} seen"]
        named, unseen = self.wildHere
        if named or unseen:
            wild = []
            for entry in named:
                if len(entry) == 3:
                    name, have, met = entry
                else:
                    name, have, met = entry[0], entry[1], None
                if isinstance(met, (list, tuple)) and len(met) >= 2:
                    mn, mx = met[0], met[1]
                else:
                    mn, mx = None, None
                tag = f"Lv{mn}-{mx}" if mn is not None else ""
                caught = " (caught)" if have else ""
                wild.append(f"{name} {tag}{caught}".strip())
            if unseen:
                wild.append(f"{unseen} {'kind' if unseen == 1 else 'kinds'} you have not seen yet")
            lines.append(f"  Wild Pokemon here: {', '.join(wild)}.")
        return "\n".join(lines)

    def _healing(self) -> str:
        """Say whether the nurse has anything to do, and name it if she does.

        The reasons are listed rather than summarised because a model told
        "your party is hurt" heals and moves on, while a model told "BULBY is
        on 6/23 HP" can also decide that a Potion, or one more fight, is the
        better answer.
        """
        if not (self.state.get("party") or []):
            return ""
        if not self.healReasons and not self.healNotes:
            return ("HEALING\n"
                    "  Nothing here needs a Pokemon Center: nobody has fainted or is statused, your lead is above "
                    "half HP and the rest above a quarter, and every move has more than half its PP. Walking back "
                    "to a nurse now would only cost you turns.")
        if self.healReasons:
            lines = ["HEALING  (command: heal)", "  A Pokemon Center would fix:"]
            lines += [f"    - {reason}" for reason in self.healReasons]
        else:
            lines = ["HEALING", ("  Nothing here needs a Pokemon Center. Walking back to a nurse now would only "
                                 "cost you turns.")]
        if self.healNotes:
            lines.append("  No walk needed for these:")
            lines += [f"    - {note}" for note in self.healNotes]
        if self.healReasons and self.healShop:
            name, steps, fixes = self.healShop
            who: dict = {}
            for ware, label in fixes:
                who.setdefault(ware, []).append(label)
            wares = ", ".join(f"{w.name} ${w.price} for {' and '.join(dict.fromkeys(labels))}" for w, labels in who.items())
            lines.append(f"  Or buy the fix: {wares} at {friendlyMapName(name)}, {steps} steps away - "
                         f"`buy {next(iter(who)).name.lower()}` at its clerk.")
        if self.healReasons:
            lines.append("  Heal before anything risky - a trainer, a cave, or a long route.")
        if line := self._lastHealLine():
            lines.append(line)
        return "\n".join(lines)

    def _lastHealLine(self) -> str:
        said = []
        if self.lastHeal:
            ago = max(0, self.turn - self.lastHeal["turn"])
            said.append(f"Last nurse heal: {friendlyMapName(self.lastHeal['map'])}, turn {self.lastHeal['turn']} "
                        f"({ago} turns ago).")
        if self.respawn:
            town = friendlyMapName(self.respawn)
            said.append("A blackout sends you home to Pallet Town." if town == "Pallet Town"
                        else f"A blackout sends you to the Pokemon Center in {town}.")
        return ("  " + " ".join(said)) if said else ""

    def listed(self, limit: int) -> list:
        """The lines _places prints. Goto's map names stop here: destinations is the whole ROM's survey."""
        if self.lostOnMap:
            return []
        reachable = [e for e in self.destinations if e["found"]]
        lines = reachable[:max(limit, sum(1 for x in reachable if x.get("own")))]
        return lines + [e for e in reachable[len(lines):] if e.get("objective")]

    def _places(self, limit: int) -> str:
        # A lost fix has to be named as one. "Nowhere is reachable" is a
        # statement about the map; "I don't know where you are" is a statement
        # about the harness, and only the second one suggests the fix, which is
        # to walk a few tiles somewhere the map can be recognised from.
        if self.lostOnMap:
            return ("PLACES YOU CAN WALK TO\n"
                    "  I have lost track of exactly where you are on this map, "
                    "so I can't route you anywhere yet.\n"
                    "  Use `move` a few tiles - away from doorways and the edge "
                    "of the map - and it should sort itself out. `goto` will "
                    "work again once it does.")

        listed = self.listed(limit)
        if not listed:
            body = ("PLACES YOU CAN WALK TO\n  (none reachable from here - use "
                    "`move` to explore)")
        else:
            lines = ["PLACES YOU CAN WALK TO  (command: goto <name>)"]
            for e in listed:
                back = ", the way you came in" if e.get("back") else ""
                new = (NOT_BEEN if self.visited is not None and e["category"] == EXIT_CATEGORY
                       and mapKey(e["map"]) not in self.visited else "")  # never in name: goto matches it
                taken = takenMark(e["taken"], bool(new)) if e.get("taken") is not None else ""
                stock = next((m.stock for name, m in self.marts
                              if (name, m.tile) == (e["map"], tuple(e.get("tile") or ()))), None)
                sells = f"  sells {_wares(stock)}" if stock else ""
                money = int(self.state.get("player", {}).get("money") or 0)
                if stock and money < min(w.price for w in stock):
                    sells += f"  - you have ${money}, so you cannot buy anything here"
                lines.append(f"  {e['steps']:>4} steps  {e['name']}  "
                             f"[{e['category']}{back}] on {e['map']}{new}{taken}{sells}")
            body = "\n".join(lines)
        # Say that something was withheld and why. Silently shortening the list
        # would leave the model wondering where the lab went and arguing with
        # its own memory; one sentence turns a missing option into information.
        if self.hidden and self.hiddenReason:
            body += f"\n  Not listed right now: {self.hiddenReason}"
        for e in self.destinations:
            if e.get("objective") and not e["found"]:
                body += (f"\n  Not listed: {e['name']} on {friendlyMapName(e['map'])}: "
                         f"{e.get('blocked') or 'no route there from here is known'}.")
        beyond = sum(1 for e in self.destinations if e.get("beyondSafari"))
        if beyond and self.safari:
            body += (f"\n  Not listed: {beyond} place(s) farther than the {self.safari['steps']} steps the Safari "
                     "Zone has left.")
        return body

    @staticmethod
    def _lineCap(result: str) -> int | None:
        """How many characters of a result the history keeps: a box's words need more room, battle quotes all of it."""
        if BATTLE_SAID in result or BATTLE_MOVED in result:
            return None
        return 260 if dialog.SAYS in result or dialog.SAID in result else 180

    @staticmethod
    def _line(entry: dict) -> str:
        # `check` answers with a whole report; the history only needs the
        # gist of it, and the full text was already shown the turn it ran.
        result = " ".join(str(entry["result"]).split())
        cap = Observation._lineCap(result)
        if cap is not None and len(result) > cap:
            result = result[:cap - 3] + "..."
        return f"  turn {entry['turn']}: {entry['action']} -> {result}"

    def _history(self, history: list, limit: int) -> str:
        """The last few turns *of the situation we are in now*.

        Split by context, because one unbroken list is two conversations
        interleaved and the model answers the one it can see. Six turns of
        battle menus shove the walk that led into the battle off the end of the
        list; six turns of walking do the same to the fight you were in a
        minute ago. Each half is only noise to the other half's decision - what
        the other half is *for* is _recall(), which keeps a few lines of it.
        """
        if self.inBattle:
            # Only the battle going on now. Training battles come back to back,
            # one `train` turn apart, and the last one's "fainted" and "the
            # battle is over" read as this foe's.
            mine = history[self._battleStart(history):]
        else:
            mine = [e for e in history if not e.get("inBattle")]
        lines = [self._line(e) for e in mine[-limit:]]
        # The battle turns are hidden out here, but the jump in the turn numbers
        # is not. Name the gap rather than leave the model to explain it.
        if not self.inBattle and history and history[-1].get("inBattle"):
            fought = 0
            for entry in reversed(history):
                if not entry.get("inBattle"):
                    break
                fought += 1
            lines.append(f"  (then you fought a battle for {fought} turn(s). "
                         f"It is over now - you are back on the map.)")
        if not lines:
            return ""
        header = ("WHAT YOU HAVE DONE IN THIS BATTLE" if self.inBattle
                  else "WHAT YOU JUST DID")
        return "\n".join([header] + lines)

    @staticmethod
    def _battleStart(history: list) -> int:
        """Where the battle going on now begins in the history: its turns and the command before them that started
        it, logged out of battle since an entry holds the state its command began in."""
        start = len(history)
        while start and history[start - 1].get("inBattle"):
            start -= 1
        return max(0, start - 1)

    def _recall(self, history: list, limit: int) -> str:
        """In battle, the last few overworld turns: why you are standing here.

        Only in that direction. Walking away from a fight you have already won
        needs no reminder of how you won it, but fighting is something that
        *happens to* a plan, and the plan is off-screen for the duration.
        """
        if not self.inBattle or limit <= 0:
            return ""
        before = [e for e in history[:self._battleStart(history)] if not e.get("inBattle")][-limit:]
        if not before:
            return ""
        lines = ["WHAT YOU WERE DOING BEFORE THE BATTLE STARTED"]
        lines += [self._line(e) for e in before]
        # Only spell out the moral when no pursuit block already has. With one
        # up there this would be a second, vaguer version of the same sentence -
        # and in the catch case it would contradict it, since then the battle is
        # not an interruption of the plan, it is the plan.
        if self.pursuit is None:
            lines.append("  The battle interrupted that, and finishing the "
                         "battle does not finish it.")
        return "\n".join(lines)

    # ---- the goal you walked here for -------------------------------------

    def _pursuitBlock(self, cfg: Config) -> str:
        """Say out loud what the model came here to do, every turn until it is done."""
        p = self.pursuit
        if p is None:
            return ""
        age = max(0, self.turn - p.turn)
        when = "this turn" if age <= 0 else f"{age} turn(s) ago"
        if p.verb == "catch":
            return self._catchBlock(p, when, age, cfg)
        if p.verb == "train":
            return self._trainBlock()
        if self.pursuitFailed is not None:
            # A walk that ran out of steps here before: "run it again" would push the retry the record warns of.
            f = self.pursuitFailed
            return "\n".join([
                f"UNFINISHED: `{p.command}`",
                (f"  You started that {when}. It has failed {f['n']} time(s) from this map, "
                 f"the last at turn {f['turn']}: {f['why']}")])
        if not self.inBattle:
            return "\n".join([
                f"UNFINISHED: `{p.command}`",
                (f"  You started that {when} and were interrupted before you got "
                f"there. Run `{p.command}` again to carry on - it picks up from "
                f"wherever you are standing now - or choose a different goal on "
                f"purpose. Do not just drift off it.")])
        return "\n".join([
            f"YOU WERE PART-WAY THROUGH `{p.command}` WHEN THIS BATTLE STARTED",
            (f"  You set that {when}. The battle comes first, but winning it does "
            f"not finish it: run `{p.command}` again once you are back on the map.")])

    def _trainBlock(self) -> str:
        """The training reminder - deliberately the quietest block in here.

        A training battle needs no instructions: the damage table and the
        calculator's pick already say exactly what to do, and they are right,
        which is the whole difference between this and a catch. So in a battle
        this says one thing the other blocks cannot - that winning is the point
        and no ball is wanted - and out of one it answers the only question
        training actually raises, which is "what now?" after the battle ends.
        """
        p = self.pursuit
        if self.inBattle and self.liveRequest:
            # An ask from the operator outranks the training plan, and it may
            # be the ball this block would otherwise forbid.
            return ("YOU CAME OUT HERE TO TRAIN, BUT WHAT JUST CAME IN COMES "
                    "FIRST.\n  If it asks for something in this fight, do it; "
                    "otherwise win it.")
        if self.safari:
            return ("YOU CAME OUT HERE TO TRAIN, BUT THIS IS THE SAFARI ZONE\n"
                    f"  {SAFARI_NO_TRAINING} To train, `goto` back through the Safari Zone places to the Safari Zone "
                    "Entrance. Answer YES if the gate asks to leave early, then `train`.")
        if self.inBattle and worthABall(self):
            return ("YOU CAME OUT HERE TO TRAIN, BUT THIS FOE IS NEW\n"
                    "  It is not in your Pokedex yet. Weaken it and `bag poke ball` "
                    "instead of winning - a win here wastes the catch.")
        if self.inBattle:
            return ("YOU CAME OUT HERE TO TRAIN, AND THIS IS THE FIGHT.\n"
                    "  Win it - the experience is the point, and nothing here "
                    "is worth a Poke Ball.")
        if self.trainGo:
            return ("YOU ARE TRAINING IN THE GRASS, AND YOU ARE READY\n"
                    f"  The readiness line at the top of the report says you are ready: stop training and "
                    f"`goto {self.trainGo}`. `heal` first if the party needs it.")
        party = self.state.get("party") or []
        lead_level = int((party[0] or {}).get("level") or 0) if party else 0
        named, _ = self.wildHere
        met_ranges = [e[2] for e in named if len(e) == 3]
        if lead_level and wildLevelsTooLow(lead_level, met_ranges):
            return ("YOU ARE TRAINING IN THE GRASS\n"
                    "  Foes here are far below your level, so they die in one hit.")
        if p is not None and p.target.split()[:1] == ["team"]:
            return (f"YOU ARE TRAINING THE TEAM IN THE GRASS\n"
                    f"  `{p.command}` again to walk back and find the next wild battle: it puts the next Pokemon under "
                    "that level in slot 1 and the lead from before back, as each reaches it. `heal` when the party "
                    "needs it - healing does not lose your place.")
        return ("YOU ARE TRAINING IN THE GRASS\n"
                "  `train` again to walk back and find the next wild battle. "
                "Keep going until the readiness line at the top of the report "
                "says you are ready, and `heal` when the party needs it - "
                "healing does not lose your place.")

    def _catchBlock(self, p: Pursuit, when: str, age: int,
                    cfg: Config) -> str:
        """The catch reminder, which is the whole reason any of this is here.

        A wild Pokemon is caught by *not* winning the fight, and every other
        block in a battle report is pointed at winning it - the damage table is
        sorted by how much it kills, and the calculator's pick is phrased as
        advice you need a reason to refuse. Reminding the model of the hunt in
        general terms loses to that. So this block contradicts it in the
        specific, in order, in the imperative.
        """
        want = (p.target or "it").upper()
        if not self.inBattle:
            lines = [
                f"YOU ARE STILL HUNTING A {want}",
                (f"  You decided to catch one {when} and you have not got it yet. "
                f"`catch {p.target}` walks to the grass it lives in and paces "
                f"there until one appears; run it again, and keep running it "
                f"after each wild battle, until a {want} is in your party."),
                self._throwable()]
            balls = [f"{friendlyMapName(name)} ({_wares([w for w in m.stock if w.pocket == POKE_BALLS])})"
                     for name, m in self.marts if any(w.pocket == POKE_BALLS for w in m.stock)]
            if not self.balls and not self.safari and balls:
                lines.append(f"  Marts you have been to that sell them: {'; '.join(dict.fromkeys(balls))}.")
            # Halfway to the timeout, stop asserting the goal and ask about it.
            # A reminder that only ever insists is one the model cannot answer,
            # and a hunt it has quietly stopped wanting still costs it a block
            # of contradiction in every wild battle until it expires.
            if age >= cfg.pursuitTimeout // 2:
                lines.append(
                    f"  That is a long time to be looking. Do you still want a "
                    f"{want}? If not, just do something else - any `goto`, "
                    f"`catch` or `collect` takes its place and this stops being "
                    f"mentioned. It is dropped on its own at "
                    f"{cfg.pursuitTimeout} turns.")
            return "\n".join(lines)

        if not self._foeIsHunted():
            foe = (self.foeSpecies or "this one").upper()
            leave = ("It is not in your Pokedex yet, so a ball can catch it too. "
                     if worthABall(self) else
                     "Beating it and running from it are both fine; save the balls. ")
            return "\n".join([
                f"THIS IS NOT THE {want} YOU CAME FOR - it is a {foe}.",
                (f"  {leave}Either way the hunt is not over, so `catch {p.target}` "
                f"again once you are back on the map.")])

        if self.trainerBattle:
            return "\n".join([
                f"THAT {want} BELONGS TO A TRAINER - YOU CANNOT CATCH IT",
                ("  Balls do not work on another trainer's Pokemon; the game will "
                "refuse and waste your turn. Win this fight normally, then "
                f"`catch {p.target}` again to find a wild one in the grass.")])

        if self.foeFainted:
            # The hunt ends only when the species reaches the party, not
            # when this one is lost.
            return "\n".join([
                f"THE {want} YOU CAME FOR HAS FAINTED - IT CANNOT BE CAUGHT NOW.",
                (f"  The hunt is not over. Once you are back on the map, "
                f"`catch {p.target}` again to find another.")])

        if not worthABall(self):
            why = ("You have no Poke Balls" if not self.balls
                   else "You already have this Pokemon, so a ball is refused")
            tail = " Buy Poke Balls before the next hunt." if not self.balls else ""
            return "\n".join([
                f"THIS IS THE {want} YOU CAME FOR, BUT A BALL WILL NOT WORK.",
                f"  {why}. Win or `run`.{tail}"])

        lines = [
            f"THIS IS THE {want} YOU CAME FOR. CATCH IT - DO NOT KNOCK IT OUT.",
            ("  A fainted Pokemon cannot be caught. The CALCULATOR'S PICK above "
            "advises weakening - this is the reason not to take a harder hit."),
            ("  1. Attack with your WEAKEST move until its HP bar is low, and "
            "stop the moment it is. If it is already low, do not attack at all."),
            ("  2. `bag poke ball` to throw one. That one command opens the bag, "
            "finds the right pocket and throws it - do not steer the menu "
            "yourself."),
            ("  3. If the ball breaks, throw another. Putting it to sleep or "
            "paralysing it first makes them stick far better."),
        ]
        lines.append(f"  You are carrying {self.balls} Poke Ball(s).")
        return "\n".join(lines)

    def _throwable(self) -> str:
        """The balls the next throw can use: a Safari battle takes only Safari Balls, never the bag's."""
        if self.safari:
            n = self.safari["balls"]
            return f"  You have {n} Safari Ball(s) left." if n else "  You have no Safari Balls left."
        if not self.balls:
            return "  You have no Poke Balls. Buy some at a Poke Mart before the hunt."
        return f"  You are carrying {self.balls} Poke Ball(s)."

    def _foeIsHunted(self) -> bool:
        p = self.pursuit
        if p is None or not self.foeSpecies or not p.target:
            return False
        return _norm(self.foeSpecies) == _norm(p.target)

    def _commandHelp(self) -> str:
        # With a box up, the only legal context is the one every command shares
        # ('any'), which leaves press/wait/note/check and takes walking off the
        # menu entirely. Telling a model not to walk is weaker than not
        # offering it - the same reason objectives hide misleading places. The
        # same `context` now also gates execution, so this list is a promise
        # rather than a suggestion.
        lines = ["COMMANDS YOU CAN USE RIGHT NOW"]
        for cmd in COMMANDS:
            if self.offers(cmd):
                lines.append(f"  {cmd.usage:<34} {cmd.help}")
        return "\n".join(lines)
