"""Is this party strong enough to beat that trainer yet?

The damage calculator answers "what does this move do right now". This answers
the question the player actually asks before walking into a gym: *should I go
in, or should I train first?*

It does that by running the calculator over every pairing of your party against
a stored enemy team and asking two different questions:

  coverage — for each of their Pokemon, does anything of yours beat it 1-on-1?
             This is the question that matters when you're willing to switch.
  sweep    — can ONE of your Pokemon walk through the whole team without
             fainting? HP carries between their Pokemon but theirs is restored,
             which is what makes a gym harder than the sum of its parts.

Both are decided on expected damage per turn (accuracy- and crit-weighted, from
damage_calc.expected_damage), turned into turns-to-KO, and compared with speed
breaking the tie. Nothing here is a simulation of the real battle: it assumes
best move every turn and no switching mid-fight. It counts what a careful
player does with what the party has (decided 2026-10-29, user): healing items
from the bag, and a sleep move or LEECH SEED when it shortens the duel or saves
HP. The foe is not a plain damage dealer either (decided 2026-11-15, user): a
foe holding a sleep, confuse or paralyse move spends a turn on it, once, and
the lead loses turns to it unless the bag holds a cure (one turn to use it).
A charge move (SOLARBEAM, SKY ATTACK, RAZOR WIND, FLY, DIG) deals half per
turn, and the trainer's own healing items add HP to remove from its team.
All the lengths are guesses: sleep is the mean of the game's 1 to 4 lost turns,
confusion and paralysis are smaller numbers set below, the foe's items are
used on its highest-level Pokemon at a quarter HP, and the weather is ignored
except that SOLARBEAM is not charged in sun. assessChain runs the five Elite
Four fights in a row with no heal between, and rates RISKY at best a run with
a foe that only one member beats one-on-one. Callers that pass no items and no
move book get the plain calculator.

Enemy teams live in trainers.json, in exactly the shape state dict reports a
Pokemon - so recording a new one is a copy, not a transcription:

    python battle/matchup.py capture brock --name "Leader BROCK"

Most teams are a fixed fact about the game. Your rival's are not: every fight
with him is built around the starter that counters yours, so his entries store
`parties` keyed by your starter rather than one `party`, and both the CLI and
Roster.team need to be told which one you took. The CLI works it out from your
party if you don't say (see Roster.team and objectives.starterOf).

Usage:
    python battle/matchup.py list                # known trainers
    python battle/matchup.py brock               # assess the live party
    python battle/matchup.py brock --level 18    # what-if at a higher level
    python battle/matchup.py capture <id>        # record the foe you're fighting
    python battle/matchup.py capture rival-route22 --starter bulbasaur

    from matchup import Roster, assess
    report = assess(gameData, party, roster.team("brock"))
    report["verdict"]        # 'ready' | 'risky' | 'not_ready'
    roster.team("rival-route22", variant="bulbasaur")
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent, HERE.parent / "mGBA"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from damage_calc import (
    Context,
    DataError,
    Field,
    GameData,
    Pokemon,
    accuracy_chance,
    expected_damage,
)
from live_calc import to_pokemon
from move_learn import (
    EFFECT_CONFUSE,
    EFFECT_LEECH_SEED,
    EFFECT_PARALYSE,
    EFFECT_SLEEP,
    STATUS_IMMUNE_TYPES,
    LearnError,
    MoveBook,
)

TRAINER_FILE = HERE / "trainers.json"

# A sweep that ends on fumes is not a plan, it's a coin flip - one crit or one
# unlucky roll and the run is over. Below this fraction of max HP we call the
# fight winnable but risky rather than ready.
COMFORTABLE_HP = 0.25

# Turns of daylight between KOing them and being KOed. A margin of 1 means a
# single miss erases the lead, so it counts as risky, not ready.
COMFORTABLE_MARGIN = 2

# Cap on the "train this many levels" search, so an unwinnable matchup returns
# "not with this party" instead of promising level 60.
MAX_LEVEL_SEARCH = 15

# Sleep lasts a counter of 2 to 5 that loses 1 per try to move, so the sleeper
# loses 1 to 4 turns (read from pokefirered's Cmd_setsleep and CANCELLER_ASLEEP,
# not simulated). The mean is a guess. Early Bird is ignored.
SLEEP_FREE_TURNS = 2.5

# Guesses for what a foe's confuse and paralyse move costs the lead: confusion lasts 1 to 4 turns and half of them
# end in a self-hit, and paralysis skips a quarter of the turns left in the duel (its speed cut is not counted).
CONFUSE_LOST_TURNS = 1.25
PARALYSE_SKIP_SHARE = 0.25
# Using a cure item takes one turn, which the foe hits through.
CURE_TURNS = 1.0

# Foe moves that take two turns (ROM effect ids, moveData.json): SOLARBEAM, SKY ATTACK, RAZOR WIND, FLY and DIG.
EFFECT_SOLARBEAM, CHARGE_EFFECTS = 151, frozenset({151, 75, 39, 155})

# Byte 3 of an item's effect bytes (battle_ram.readItemEffects): the statuses it cures.
CURE_BITS = {EFFECT_SLEEP: 0x20, EFFECT_PARALYSE: 0x02, EFFECT_CONFUSE: 0x01}
FOE_STATUS_WORDS = {EFFECT_SLEEP: "puts you to sleep", EFFECT_CONFUSE: "confuses you",
                    EFFECT_PARALYSE: "paralyses you"}

# The foe's AI uses a healing item at a quarter of its HP, so one heals at most the other three quarters.
FOE_ITEM_MAX_SHARE = 0.75

# Leech Seed takes this fraction of the foe's max HP each turn and gives it to the user.
SEED_FRACTION = 1 / 8

# The most of one healing item the list of ways to READY asks for.
WAYS_ITEM_MAX = 10


# --------------------------------------------------------------------------
# Combatants
# --------------------------------------------------------------------------


@dataclass
class Combatant:
    """A Pokemon plus the raw state dict it came from (which holds its moves)."""

    raw: dict
    mon: Pokemon
    # Turns each move can still be used, or None for unlimited: a nurse fills every move, and a recorded foe is fresh.
    ppLeft: dict | None = None
    # Turns the foe spends on its own healing items, which hit nobody.
    itemTurns: float = 0.0

    @classmethod
    def build(cls, raw: dict, healed: bool = False) -> Combatant:
        mon = to_pokemon(raw)
        if healed:
            mon.current_hp = mon.max_hp
        left = None if healed else {m["name"]: int(m.get("pp") or 0) for m in raw.get("moves", []) if m.get("name")}
        return cls(raw=raw, mon=mon, ppLeft=left)

    @property
    def name(self) -> str:
        nick = self.raw.get("nickname") or self.mon.species
        return nick if nick.upper() == self.mon.species.upper() else \
            f"{nick} ({self.mon.species})"

    @property
    def label(self) -> str:
        return f"Lv{self.mon.level} {self.name}"

    def moves(self) -> list:
        return [m["name"] for m in self.raw.get("moves", [])
                if m.get("name") and (self.ppLeft is None or self.ppLeft.get(m["name"], 0) > 0)]


def _effectiveSpeed(mon: Pokemon) -> int:
    speed = mon.stat("spe")
    if mon.status == "paralysis":
        speed //= 4
    return max(1, speed)


# --------------------------------------------------------------------------
# One pairing
# --------------------------------------------------------------------------


def bestAttack(data: GameData, attacker: Combatant, defender: Combatant, book=None, field: Field | None = None):
    """(moveName, expectedDamagePerTurn) for the attacker's best damaging move. With a move book a charge move
    deals half per turn, as it takes two."""
    best, bestScore = None, 0.0
    field = field or Field()
    for name in attacker.moves():
        try:
            score = expected_damage(data, attacker.mon, defender.mon, name, field, Context())
        except DataError:
            continue        # a move that isn't in moves.json yet
        effect = (book.move(name) or {}).get("effect") if book is not None else None
        if effect in CHARGE_EFFECTS and not (effect == EFFECT_SOLARBEAM and field.weather == "sun"):
            score /= 2
        if score > bestScore:
            best, bestScore = name, score
    return best, bestScore


def _turns(hp: int, perTurn: float):
    """Turns to remove `hp`, or None if this attacker can never get there."""
    if perTurn <= 0:
        return None
    return max(1, math.ceil(hp / perTurn))


def _killPlan(data: GameData, you: Combatant, foe: Combatant, book=None):
    """(turns to KO, first move, its damage per turn, PP spent by move). A move that runs dry mid-fight hands over to
    the next best, so the turns are real; with no PP limit it is one move all the way."""
    move, dps = bestAttack(data, you, foe, book)
    if you.ppLeft is None:
        return _turns(foe.mon.current_hp, dps), move, dps, {}
    left, used, turns, hp = dict(you.ppLeft), {}, 0, foe.mon.current_hp
    cur, curDps = move, dps
    while cur is not None and curDps > 0:
        n = min(math.ceil(hp / curDps), left[cur])
        hp -= curDps * n
        turns += n
        left[cur] -= n
        used[cur] = used.get(cur, 0) + n
        if hp <= 0:
            return max(1, turns), move, dps, used
        cur, curDps = bestAttack(data, Combatant(you.raw, you.mon, left), foe, book)
    return None, move, dps, used


def _statusMoves(data: GameData, you: Combatant, foe: Combatant, book, skip=()) -> dict:
    """{effect id: (chance to land, move name)} for the sleep and Leech Seed moves `you` can use on `foe`.

    Moves are found by their ROM effect id in the move book, never by name."""
    found = {}
    for name in you.moves():
        effect = (book.move(name) or {}).get("effect")
        if effect not in (EFFECT_SLEEP, EFFECT_LEECH_SEED) or effect in skip:
            continue
        if any(t in STATUS_IMMUNE_TYPES.get(effect, ()) for t in foe.mon.types):
            continue
        if effect == EFFECT_SLEEP and foe.mon.status:  # the game fails sleep on a foe with any status
            continue
        try:
            chance = accuracy_chance(data.move(name), you.mon, foe.mon)
        except DataError:
            continue
        if chance > found.get(effect, (0, ""))[0]:
            found[effect] = (chance, name)
    return found


def _opening(data: GameData, you: Combatant, foe: Combatant, book, theirDps: float, youFirst: bool,
             skip=()) -> dict:
    """The kill plan with the opening that costs the least HP: none, a sleep move, Leech Seed, or sleep then seed.

    An opener spends a turn the foe hits through. Sleep buys free turns weighted by its accuracy, and the seed
    drains the foe each turn after and heals you."""
    toWin, _, dps, used = _killPlan(data, you, foe, book)
    best = {"turns": toWin, "free": 0.0, "drain": 0.0, "moves": [], "used": used}
    if book is None or toWin is None:
        return best
    status = _statusMoves(data, you, foe, book, skip)
    hp, first = foe.mon.current_hp, 1 if youFirst else 0
    cost = theirDps * max(0, toWin - first)
    if cost <= 0:
        return best  # down before it hits back: an opener only adds turns, however much the seed would heal
    for sleep, seed in ((True, False), (False, True), (True, True)):
        if (sleep and EFFECT_SLEEP not in status) or (seed and EFFECT_LEECH_SEED not in status):
            continue
        moves = [status[e][1] for e, on in ((EFFECT_SLEEP, sleep), (EFFECT_LEECH_SEED, seed)) if on]
        if you.mon.current_hp <= theirDps * len(moves):
            continue  # the hits through the opener turns end you before it pays
        drainPerTurn = status[EFFECT_LEECH_SEED][0] * foe.mon.max_hp * SEED_FRACTION if seed else 0.0
        guess = _turns(hp, dps + drainPerTurn) or 1
        wounded = Combatant(foe.raw, _clone(foe.mon, max(1, hp - drainPerTurn * guess)), foe.ppLeft)
        attackTurns, _, _, used = _killPlan(data, you, wounded, book)
        if attackTurns is None:
            continue
        free = status[EFFECT_SLEEP][0] * SLEEP_FREE_TURNS if sleep else 0.0
        turns = attackTurns + len(moves)
        drain = drainPerTurn * attackTurns
        net = theirDps * max(0, turns - free - first) - drain
        if net < cost:
            cost = net
            spent = dict(used)
            for name in moves:
                spent[name] = spent.get(name, 0) + 1
            best = {"turns": turns, "free": free, "drain": drain, "moves": moves, "used": spent}
    return best


def openerNow(data: GameData, you: Combatant, foe: Combatant, book, skip=()) -> list:
    """The opener moves duel's plan starts with from here, in order, then its attack: [] when attacking costs least.

    skip: the effects to leave out, the seed on a seeded foe or an opener tried enough on this one."""
    if book is None:
        return []
    _, theirDps = bestAttack(data, foe, you, book)
    plan = _opening(data, you, foe, book, theirDps, _effectiveSpeed(you.mon) >= _effectiveSpeed(foe.mon), skip)
    if not plan["moves"]:
        return []
    attack = next((name for name in plan["used"] if name not in plan["moves"]), None)
    return plan["moves"] + ([attack] if attack else [])


def _foeStatus(data: GameData, foe: Combatant, you: Combatant, book, cures, turns: float) -> list:
    """What the foe's sleep, confuse and paralyse moves cost `you`, one use each, found by ROM effect id.

    Each entry: effect, move, chance to land, turns `you` loses (one turn when a cure in `cures` is worth it, else
    the guess for that status) and that cure's name or None. Nothing lands on a lead that already has a status."""
    if book is None or you.mon.status:
        return []
    found = {}
    for name in foe.moves():
        effect = (book.move(name) or {}).get("effect")
        if effect not in FOE_STATUS_WORDS:
            continue
        try:
            chance = accuracy_chance(data.move(name), foe.mon, you.mon)
        except DataError:
            continue
        if chance > found.get(effect, (0, ""))[0]:
            found[effect] = (chance, name)
    out = []
    for effect, (chance, name) in found.items():
        lost = {EFFECT_SLEEP: SLEEP_FREE_TURNS, EFFECT_CONFUSE: CONFUSE_LOST_TURNS,
                EFFECT_PARALYSE: PARALYSE_SKIP_SHARE * turns}[effect]
        cure = next((c[0] for c in sorted(cures, key=lambda c: c[1].bit_count())
                     if c[1] & CURE_BITS[effect] and c[2] >= chance), None)
        if cure and CURE_TURNS < lost:
            lost = CURE_TURNS
        else:
            cure = None
        out.append({"effect": effect, "move": name, "chance": chance, "lost": lost, "cure": cure})
    return out


def duel(data: GameData, you: Combatant, foe: Combatant, book=None, cures=()) -> dict:
    """Who wins a straight 1-on-1, and by how many turns. `book` (a MoveBook) lets sleep, Leech Seed and the foe's
    status and charge moves count, and `cures` (name, status bits, count) shorten what the foe's status costs."""
    _, yourMove, yourDps, _ = _killPlan(data, you, foe, book)
    theirMove, theirDps = bestAttack(data, foe, you, book)
    youFirst = _effectiveSpeed(you.mon) >= _effectiveSpeed(foe.mon)
    plan = _opening(data, you, foe, book, theirDps, youFirst)
    toWin, free = plan["turns"], plan["free"]

    # Each status move takes a foe turn that hits nobody, and wins back the turns it costs the lead.
    statuses = _foeStatus(data, foe, you, book, cures, toWin or 0)
    extra = sum(max(0.0, s["chance"] * s["lost"] - 1) for s in statuses) - foe.itemTurns
    toLose = _turns(you.mon.current_hp + plan["drain"], theirDps)
    # The foe's attacks before it falls: moving first means you land the killing blow on the tying turn.
    theirAttacks = (toWin or 0) - free + extra

    if toWin is None:
        wins = False
    elif toLose is None:
        wins = True
    else:
        wins = theirAttacks <= toLose if youFirst else theirAttacks < toLose

    return {
        "you": you.label, "foe": foe.label, "ppUsed": plan["used"],
        "yourMove": yourMove, "yourDps": yourDps, "turnsToWin": toWin,
        "opener": plan["moves"], "freeTurns": free, "drain": plan["drain"],
        "foeStatus": statuses, "foeExtra": extra,
        "theirMove": theirMove, "theirDps": theirDps, "turnsToLose": toLose,
        "youFirst": youFirst, "wins": wins,
        "margin": (toLose - theirAttacks) if (toWin is not None and toLose is not None)
                  else (99 if toWin is not None else -99),
    }


def _useItem(items: list, maxHp: float, dps: float):
    """The item that heals most among those that heal more than one foe hit, as [name, HP, count], or None."""
    usable = [i for i in items if i[2] > 0 and _healed(i, maxHp) > dps]
    return max(usable, key=lambda i: _healed(i, maxHp), default=None)


def _healed(item: list, maxHp: float) -> float:
    return maxHp if item[1] >= 255 else item[1]


def sweep(data: GameData, you: Combatant, team: list, heals=(), book=None, cures=()) -> dict:
    """Send one Pokemon through the whole team and see if it comes out alive.

    Their HP resets between fights and yours doesn't - which is the whole reason
    a gym is harder than its hardest single Pokemon. `heals` is (name, HP healed,
    count), 255 HP meaning all of it: an item is used when the next hit would
    take the rest of your HP, and the foe hits that turn too. `cures` (name, status bits, count) are spent the same
    way on a status the foe lands. The result holds what is left, for a sweep that carries on.
    """
    hp = you.mon.current_hp
    maxHp = you.mon.max_hp
    left = dict(you.ppLeft) if you.ppLeft is not None else None
    items = [list(h) for h in heals]
    cureItems = [list(c) for c in cures]
    log = []
    for foe in team:
        working = Combatant(raw=you.raw, mon=_clone(you.mon, hp), ppLeft=left)
        result = duel(data, working, foe, book, cureItems)
        for name, n in result["ppUsed"].items():
            if left is not None:
                left[name] -= n
        if result["turnsToWin"] is None:
            log.append(f"can't damage {foe.label}")
            return {"survives": False, "hpLeft": hp, "failedOn": foe.label,
                    "log": log, "ppLeft": left, "heals": items, "cures": cureItems}

        for status in result["foeStatus"]:
            for cure in cureItems:
                if cure[0] == status["cure"]:
                    cure[2] -= status["chance"]
        # Moving first saves you exactly one turn of incoming damage.
        hits = (result["turnsToWin"] - result["freeTurns"] + result["foeExtra"]
                - (1 if result["youFirst"] else 0))
        hits, dps, taken = max(0, hits), result["theirDps"], 0.0
        perHit = result["drain"] / hits if hits else 0.0
        if not hits:
            hp = min(maxHp, hp + result["drain"])
        while hits > 0:
            step = min(1, hits)
            item = _useItem(items, maxHp, dps) if hp <= dps * step else None
            if item is not None:
                item[2] -= 1
                log.append(f"{foe.label}: you use {item[0]} (+{_healed(item, maxHp):.0f}) at "
                           f"{max(0, hp):.0f}/{maxHp} HP, {item[2]} left")
                hp = min(maxHp, hp + _healed(item, maxHp))
                step = 1
            else:
                hits -= step
            hp = min(maxHp, hp - dps * step + perHit * step)
            taken += dps * step
            if hp <= 0:
                log.append(f"{foe.label}: you take ~{taken:.0f} and faint")
                return {"survives": False, "hpLeft": 0, "failedOn": foe.label,
                        "log": log, "ppLeft": left, "heals": items, "cures": cureItems}
        opener = f" after {' and '.join(result['opener'])}" if result["opener"] else ""
        foeMoves = "".join(
            f", its {s['move']} {FOE_STATUS_WORDS[s['effect']]} (~{s['lost']:.1f} turn(s) lost"
            f"{', cured with ' + s['cure'] if s['cure'] else ''})" for s in result["foeStatus"])
        log.append(f"{foe.label}: {result['turnsToWin']} turn(s) with "
                   f"{result['yourMove']}{opener}{foeMoves}, you take ~{taken:.0f} -> "
                   f"{max(0, hp):.0f}/{maxHp} HP")
    return {"survives": True, "hpLeft": hp, "failedOn": None, "log": log,
            "ppLeft": left, "heals": items, "cures": cureItems}


def _clone(mon: Pokemon, hp: float) -> Pokemon:
    """Copy a Pokemon at a different current HP (Pokemon is a mutable dataclass)."""
    clone = Pokemon(
        species=mon.species, level=mon.level, types=mon.types,
        stats=dict(mon.stats), max_hp=mon.max_hp,
        current_hp=max(0, round(hp)), ability=mon.ability, item=mon.item,
        status=mon.status, stages=dict(mon.stages), friendship=mon.friendship)
    return clone


# --------------------------------------------------------------------------
# Whole-team assessment
# --------------------------------------------------------------------------


def _withFoeItems(team: list, foeItems) -> list:
    """The team, with the trainer's healing items added as HP to remove from its highest-level Pokemon.

    Which Pokemon gets them is a guess: the game's AI uses an item on whichever is out when its HP is low."""
    if not team:
        return team
    ace = max(team, key=lambda c: c.mon.level)
    for _name, hp, count in foeItems:
        ace.mon.current_hp += min(hp if hp < 255 else ace.mon.max_hp, FOE_ITEM_MAX_SHARE * ace.mon.max_hp) * count
        ace.itemTurns += count
    return team


def assess(data: GameData, party: list, team: list,
           healed: bool = True, heals=(), book=None, cures=(), foeItems=(), alone: bool = False) -> dict:
    """Verdict on a party against an enemy team.

    `party` and `team` are lists of state dict-shaped Pokemon dicts. `healed`
    assumes a Pokemon Center visit first, which is the right assumption for
    "should I go and fight this" - the answer shouldn't flip because you're
    two potions down right now. `heals` (name, HP healed, count) and `book` (a
    MoveBook) add the bag's healing items and sleep and Leech Seed to the sweep, and the foe's status and charge
    moves. `cures` (bagCures) and `foeItems` (trainerHeals) are the bag's status cures and the trainer's own heals.
    `alone` (Roster.alone) lets one sweeper count as ready: every other trainer asks for a team (_verdict).
    """
    yours = [Combatant.build(p, healed=healed) for p in party
             if p.get("hp", 0) > 0 or healed]
    theirs = _withFoeItems([Combatant.build(e, healed=True) for e in team], foeItems)

    if not yours:
        return {"verdict": "not_ready", "summary": "you have no Pokemon",
                "coverage": [], "sweepers": [], "levels": None}
    if not theirs:
        return {"verdict": "unknown", "summary": "no team recorded for that "
                "trainer", "coverage": [], "sweepers": [], "levels": None}

    # Coverage: their Pokemon, and your best answer to each.
    coverage = []
    for foe in theirs:
        duels = [duel(data, you, foe, book, cures) for you in yours]
        winners = [d for d in duels if d["wins"]]
        best = max(winners or duels, key=lambda d: d["margin"])
        coverage.append({"foe": foe.label, "covered": bool(winners),
                         "best": best,
                         "answers": [d["you"] for d in winners],
                         "members": [i for i, d in enumerate(duels) if d["wins"]]})

    # Sweep: can one Pokemon do the whole job?
    sweepers = []
    for i, you in enumerate(yours):
        run = sweep(data, you, theirs, heals, book, cures)
        run["who"], run["member"] = you.label, i
        run["hpFraction"] = run["hpLeft"] / max(1, you.mon.max_hp)
        sweepers.append(run)
    sweepers.sort(key=lambda r: (not r["survives"], -r["hpFraction"]))

    verdict, summary = _verdict(coverage, sweepers, yours, theirs, alone)
    return {"verdict": verdict, "summary": summary, "coverage": coverage,
            "sweepers": sweepers, "healed": healed,
            "yourBestLevel": max(y.mon.level for y in yours),
            "theirAceLevel": max(t.mon.level for t in theirs)}


def _verdict(coverage, sweepers, yours, theirs, alone=False):
    """The sweep rule, then the team rule on top: a model told "train until ready" ground one lead to Lv47 while the
    rest stayed near Lv11, since one sweeper was enough. So, against a team of two or more and unless the trainer is
    `alone`, a party of one is not ready, and ready also needs two different members among those that beat a foe."""
    verdict, summary = _sweepVerdict(coverage, sweepers, yours, theirs)
    if alone or len(theirs) < 2:
        return verdict, summary
    if len(yours) == 1:
        return "not_ready", (f"one Pokemon can't cover a team of {len(theirs)} alone, and {yours[0].label} is your "
                             f"only one")
    if verdict != "ready":
        return verdict, summary
    best = sweepers[0]
    # the sweep spends the bag's healing items and a one-on-one duel does not, so a sweep can win what no duel does
    if uncovered := [c["foe"] for c in coverage if not c["covered"]]:
        return "risky", (f"nothing in your party beats {', '.join(uncovered)} one-on-one, so the win rests on "
                         f"{best['who']} alone")
    if len({i for c in coverage for i in c["members"]}) >= 2:
        return verdict, summary
    only = [c["foe"] for c in coverage if c["members"] == [best["member"]]]
    return "risky", (f"{best['who']} beats the whole team, but nothing else in your party beats {', '.join(only)} "
                     f"one-on-one: one bad roll and no one is left to finish")


def _sweepVerdict(coverage, sweepers, yours, theirs):
    uncovered = [c["foe"] for c in coverage if not c["covered"]]
    best = sweepers[0] if sweepers else None
    aceLevel = max(t.mon.level for t in theirs)
    yourLevel = max(y.mon.level for y in yours)

    if uncovered and not (best and best["survives"]):
        return "not_ready", (
            f"nothing in your party beats {', '.join(uncovered)} one-on-one "
            f"(their ace is Lv{aceLevel}, your best is Lv{yourLevel})")

    if best and best["survives"] and best["hpFraction"] >= COMFORTABLE_HP:
        thin = [c["foe"] for c in coverage
                if c["covered"] and c["best"]["margin"] < COMFORTABLE_MARGIN]
        if thin:
            return "risky", (
                f"{best['who']} can win alone, but {', '.join(thin)} is close - "
                f"one miss or crit could flip it")
        return "ready", (f"{best['who']} beats the whole team and ends around "
                         f"{best['hpFraction']:.0%} HP")

    if best and best["survives"]:
        return "risky", (f"{best['who']} can just barely sweep, ending near "
                         f"{best['hpFraction']:.0%} HP - heal up and bring "
                         f"potions, or train a little more")

    if not uncovered:
        return "risky", ("no single Pokemon can sweep, but every one of theirs "
                         "loses to something of yours - you will have to switch "
                         "and you will take chip damage")

    return "not_ready", (f"{', '.join(uncovered)} beats everything you have "
                         f"(their ace is Lv{aceLevel}, your best is Lv{yourLevel})")


# --------------------------------------------------------------------------
# "How much more training?"
# --------------------------------------------------------------------------


def projectToLevel(raw: dict, level: int) -> dict:
    """Estimate what a Pokemon's stats look like at a different level.

    Gen 3 stats are (2*Base + IV + EV/4) * L / 100 + 5 (+ level and 10 for HP),
    so the level-dependent part scales linearly and everything unknown about the
    Pokemon - its base stats, IVs, EVs - cancels out of the ratio. Nature is the
    one thing this smears, since it multiplies the whole stat rather than the
    scaled part, so treat the result as an estimate and not a promise.
    """
    out = dict(raw)
    old = max(1, int(raw.get("level", 1)))
    if level == old:
        return out
    ratio = level / old

    for key in ("attack", "defense", "sp_attack", "sp_defense", "speed"):
        if key in raw:
            out[key] = max(1, round((raw[key] - 5) * ratio + 5))
    if "max_hp" in raw:
        base = raw["max_hp"] - old - 10
        out["max_hp"] = max(1, round(base * ratio + level + 10))
        out["hp"] = out["max_hp"]
    out["level"] = level
    return out


def _soonest(party: list, ready: Callable[[list], bool], limit: int):
    """(slot, levels) of the one member that, raised alone, makes `ready` true in the fewest levels, or None.

    One member at a time and no combinations: `check` runs this uncached, and `train <slot>` levels one member."""
    for extra in range(1, limit + 1):
        for i, member in enumerate(party):
            level = int(member.get("level") or 1) + extra
            if member.get("is_egg") or level > 100:
                continue
            if ready([*party[:i], projectToLevel(member, level), *party[i + 1:]]):
                return i + 1, extra
    return None


def levelsNeeded(data: GameData, party: list, team: list,
                 limit: int = MAX_LEVEL_SEARCH, heals=(), book=None, cures=(), foeItems=(), alone: bool = False):
    """(slot, levels): the party member, 1-based in the party's order, whose training turns the verdict 'ready'
    soonest and how many levels it takes, or None within `limit`."""
    return _soonest(party, lambda projected: assess(
        data, projected, team, heals=heals, book=book, cures=cures, foeItems=foeItems, alone=alone,
    )["verdict"] == "ready", limit)


def levelsWay(party: list, found) -> dict | None:
    """The "levels" way for levelsNeeded's or chainLevelsNeeded's (slot, levels, ...), with whom and to what Lv."""
    if not found:
        return None
    slot, extra = found[:2]
    member = party[slot - 1]
    return {"kind": "levels", "levels": extra, "slot": slot, "who": Combatant.build(member).name,
            "level": int(member.get("level") or 1) + extra}


def bagHeals(bag: dict | None, amounts: dict | None) -> list:
    """(name, HP healed, count) for each healing item in the bag's ITEMS pocket; `amounts` is readItemHeals."""
    amounts = amounts or {}
    return [(str(item.get("name") or "?"), amounts[item["id"]], int(item.get("quantity") or 0))
            for item in (bag or {}).get("items") or []
            if item.get("id") in amounts and int(item.get("quantity") or 0) > 0]


def bagCures(bag: dict | None, effects: dict | None) -> list:
    """(name, status bits, count) for each status cure in the bag's ITEMS pocket; `effects` is readItemEffects.

    An item that also heals HP is left to bagHeals, so one Full Restore is not counted twice."""
    effects = effects or {}
    return [(str(item.get("name") or "?"), effects[item["id"]][3], int(item.get("quantity") or 0))
            for item in (bag or {}).get("items") or []
            if item.get("id") in effects and int(item.get("quantity") or 0) > 0
            and effects[item["id"]][3] & sum(CURE_BITS.values()) and not effects[item["id"]][4]]


def trainerHeals(items: list, amounts: dict | None) -> list:
    """(name, HP healed, count) for each healing item a trainer carries (trainers.json "items"), 255 for all of it."""
    amounts = amounts or {}
    return [(item["name"], amounts[item["id"]], item["count"]) for item in items if item["id"] in amounts]


def waysToReady(data: GameData, party: list, team: list, heals=(), book=None, marts=(), money: int = 0,
                amounts: dict | None = None, label: Callable[[str], str] = str, cures=(), foeItems=(),
                alone: bool = False) -> list:
    """Every way to turn the verdict READY, each with its cost, never ranked.

    "levels": levelsNeeded's member (levelsWay). "item": for each healing item a mart in `marts`
    ([(map, rommaps.Mart)]) sells, the fewest of it (up to WAYS_ITEM_MAX) that does it, with the total price
    and the cheapest such mart. `label` turns a map name into the words shown.
    """
    amounts, ways = amounts or {}, []
    if way := levelsWay(party, levelsNeeded(data, party, team, heals=heals, book=book, cures=cures,
                                            foeItems=foeItems, alone=alone)):
        ways.append(way)
    offers = {}
    for mapName, mart in marts:
        for ware in mart.stock:
            if ware.item in amounts and (ware.name not in offers or ware.price < offers[ware.name][0].price):
                offers[ware.name] = (ware, mapName)

    def ready(ware, count: int) -> bool:
        more = [*heals, (ware.name, amounts[ware.item], count)]
        return assess(data, party, team, heals=more, book=book, cures=cures, foeItems=foeItems,
                      alone=alone)["verdict"] == "ready"

    for ware, mapName in offers.values():
        if not ready(ware, WAYS_ITEM_MAX):
            continue
        low, high = 1, WAYS_ITEM_MAX
        while low < high:
            mid = (low + high) // 2
            low, high = (low, mid) if ready(ware, mid) else (mid + 1, high)
        ways.append({"kind": "item", "item": ware.name, "count": low, "price": ware.price * low,
                     "map": label(mapName), "money": money})
    return sorted(ways, key=lambda w: (w["kind"] != "levels", w.get("price", 0)))


# The Elite Four and the Champion, in the order they are fought with no heal between (trainers.json ids).
ELITE_CHAIN = ("lorelei", "bruno", "agatha", "lance", "champion")


def _chainStart(raw: dict, healed: bool, book) -> Combatant:
    """A party member for the chain. A nurse refills PP too, from the move book's base PP (PP Ups are not counted)."""
    start = Combatant.build(raw, healed=healed)
    if healed:
        start.ppLeft = {m["name"]: int((book.move(m["name"]) or {}).get("pp") or m.get("pp") or 0)
                        for m in raw.get("moves", []) if m.get("name")}
    return start


def _chainTeams(roster: Roster, trainerIds: tuple, variant: str, amounts: dict | None) -> list:
    """Each fight's foes with the trainer's healing items on them, an empty list for a team not recorded."""
    return [_withFoeItems([Combatant.build(e, healed=True) for e in roster.team(t, variant=variant)],
                          trainerHeals(roster.items(t), amounts)) for t in trainerIds]


def _beaten(data: GameData, raw: dict, foes: list, book, cures) -> set:
    """The foes (indices into `foes`) a member beats one-on-one, healed: assess's coverage "members", per member."""
    if raw.get("is_egg"):
        return set()
    you = Combatant.build(raw, healed=True)
    return {j for j, foe in enumerate(foes) if duel(data, you, foe, book, cures)["wins"]}


def _backed(beaten: list) -> int:
    """How many foes two different members beat one-on-one: a second answer when the first one falls asleep."""
    return sum(1 for j in set().union(*beaten) if sum(j in b for b in beaten) >= 2)


def assessChain(data: GameData, party: list, trainerIds: tuple, roster: Roster, variant: str = "", healed: bool = True,
                heals=(), book=None, cures=(), amounts: dict | None = None) -> dict:
    """Fight the trainers in order with no heal between: the best Pokemon for each fight, its HP and PP carried on.

    Healing items and cures are spent across the whole chain. Each fight sends the member whose sweep survives with
    the most HP. The lead slept through Lorelei six times with no one left to finish, so a run READY on its own is
    READY only when every foe of the run is "backed": two different members beat it one-on-one, healed. Counting
    sweeps instead named no training, since no second member of the played party swept any fight even 15 levels up.
    Returns verdict, summary, one `log` line per fight, the per-fight `fights`, and `backed` of `foes`."""
    members = [_chainStart(p, healed, book) for p in party if p.get("hp", 0) > 0 or healed]
    if not members:
        return {"verdict": "not_ready", "summary": "you have no Pokemon", "log": [], "fights": []}
    teams = _chainTeams(roster, trainerIds, variant, amounts)
    foes = [foe for team in teams for foe in team]
    backed = {"backed": _backed([_beaten(data, p, foes, book, cures) for p in party]), "foes": len(foes)}
    hp = [m.mon.current_hp for m in members]
    left = [dict(m.ppLeft) if m.ppLeft is not None else None for m in members]
    items, cureItems = [list(h) for h in heals], [list(c) for c in cures]
    log, fights, lowest = [], [], 1.0
    for trainerId, theirs in zip(trainerIds, teams):
        if not theirs:
            return {"verdict": "unknown", "summary": f"no team recorded for {trainerId}", "log": log,
                    "fights": fights, **backed}
        name = (roster.get(trainerId) or {}).get("name") or trainerId
        runs = []
        for i, m in enumerate(members):
            run = sweep(data, Combatant(m.raw, _clone(m.mon, hp[i]), left[i]), theirs, items, book, cureItems)
            runs.append((i, run, run["hpLeft"] / max(1, m.mon.max_hp)))
        i, run, fraction = max(runs, key=lambda r: (r[1]["survives"], r[2]))
        who = members[i].label
        fights.append({"trainer": trainerId, "who": who, **run})
        if not run["survives"]:
            log.append(f"{name}: {who} faints to {run['failedOn']}")
            log += [f"{(roster.get(t) or {}).get('name') or t}: not reached" for t in trainerIds[len(log):]]
            return {"verdict": "not_ready", "log": log, "fights": fights, **backed,
                    "summary": (f"{who} faints to {run['failedOn']} in the fight with {name}, and {backed['backed']} "
                                f"of {backed['foes']} foes have a second answer (two members that beat it one-on-one)")}
        hp[i], left[i], items, cureItems = run["hpLeft"], run["ppLeft"], run["heals"], run["cures"]
        lowest = min(lowest, fraction)
        log.append(f"{name}: {who} wins and ends at {run['hpLeft']:.0f}/{members[i].mon.max_hp} HP ({fraction:.0%})")
    verdict = "ready" if lowest >= COMFORTABLE_HP else "risky"
    summary = (f"the party wins all {len(log)} fights in a row with no heal, its lowest HP after a fight "
               f"about {lowest:.0%}")
    if backed["backed"] < backed["foes"]:
        verdict = "risky"
        summary += (f", but only {backed['backed']} of {backed['foes']} foes have a second answer (two members that "
                    f"beat it one-on-one): one bad roll and no one may be left to finish")
    else:
        summary += f", and all {backed['foes']} foes have a second answer (two members that beat it one-on-one)"
    return {"verdict": verdict, "log": log, "fights": fights, "summary": summary, **backed}


def chainLevelsNeeded(data: GameData, party: list, trainerIds: tuple, roster: Roster, variant: str = "",
                      book=None, cures=(), amounts: dict | None = None, limit: int = MAX_LEVEL_SEARCH):
    """(slot, levels, backed): the member whose training backs the most foes of the run (assessChain), healed, the
    fewest levels on a tie, or None when no member alone backs more within `limit`.

    Not the soonest READY: one weak member backing one foe would not end the hunt, and a party far from READY still
    learns whom to train. Each member is raised alone, as in _soonest. No healing items: a duel spends none."""
    foes = [foe for team in _chainTeams(roster, trainerIds, variant, amounts) for foe in team]
    if not foes:
        return None
    beaten = [_beaten(data, p, foes, book, cures) for p in party]
    found, most = None, _backed(beaten)
    for i, member in enumerate(party):
        if member.get("is_egg"):
            continue
        for extra in range(1, limit + 1):
            level = int(member.get("level") or 1) + extra
            if level > 100:
                break
            count = _backed([*beaten[:i], _beaten(data, projectToLevel(member, level), foes, book, cures),
                             *beaten[i + 1:]])
            if count > most or (found and count == most and extra < found[1]):
                found, most = (i + 1, extra, count), count
    return found


def wayText(way: dict) -> str:
    if way["kind"] == "levels":
        return (f"{way['who']} in slot {way['slot']} to Lv{way['level']}, about {way['levels']} more level(s): "
                f"`train {way['slot']}` until then")
    short = way["price"] - way["money"]
    purse = f"you have ${way['money']:,}" if short <= 0 else f"you have ${way['money']:,}, ${short:,} short"
    return f"{way['count']} {way['item']} at the {way['map']} mart, ${way['price']:,} ({purse})"


# --------------------------------------------------------------------------
# The stored roster
# --------------------------------------------------------------------------


@dataclass
class Roster:
    """trainers.json: known enemy teams, in state dict shape."""

    path: Path = TRAINER_FILE
    data: dict = dc_field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = TRAINER_FILE) -> Roster:
        raw = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                print(f"matchup: {path.name} is not valid JSON ({exc}); "
                      f"treating the roster as empty.")
        return cls(path=path, data=raw)

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2) + "\n",
                             encoding="utf-8")

    def ids(self) -> list:
        return sorted(self.data)

    def get(self, trainerId: str):
        key = (trainerId or "").strip().lower()
        if key in self.data:
            return self.data[key]
        for known in self.data:
            if known.lower() == key or known.lower().replace("_", " ") == key:
                return self.data[known]
        return None

    def varies(self, trainerId: str) -> bool:
        """Does this trainer's team depend on a choice made earlier in the run?"""
        return bool((self.get(trainerId) or {}).get("parties"))

    def variants(self, trainerId: str) -> list:
        return sorted((self.get(trainerId) or {}).get("parties") or {})

    def team(self, trainerId: str, variant: str = "") -> list:
        """The stored party, resolving a per-variant entry if there is one.

        Your rival is the one trainer whose team is not a fixed fact about the
        game: every fight with him is built around the starter that counters
        yours. Those entries store `parties` keyed by your starter instead of a
        single `party`, and `varies_by` names what the key means.

        Handed no variant, or one that isn't recorded, this returns nothing
        rather than picking a party. An empty team already reads as "not
        recorded yet" everywhere upstream, and telling the player they are
        ready for a fight after weighing them against the wrong team is a much
        worse way to be wrong than admitting the gap.
        """
        entry = self.get(trainerId)
        if not entry:
            return []
        parties = entry.get("parties")
        if parties is not None:
            return list(parties.get(str(variant).strip().lower()) or [])
        return list(entry.get("party", []))

    def alone(self, trainerId: str) -> bool:
        """Whether one sweeper counts as ready (trainers.json "alone"): the Route 22 rival comes when the party may
        hold one Pokemon, and his objective finishes only on ready."""
        return bool((self.get(trainerId) or {}).get("alone"))

    def items(self, trainerId: str) -> list:
        """The healing items the trainer carries, [{"name", "id", "count"}], from the ROM's gTrainers."""
        return list((self.get(trainerId) or {}).get("items") or [])

    def record(self, trainerId: str, party: list, name: str = "",
               where: str = "", note: str = "", variant: str = "",
               variesBy: str = "starter"):
        entry = self.data.setdefault(trainerId.strip().lower(), {})
        entry.update({k: v for k, v in
                      (("name", name), ("where", where), ("note", note)) if v})
        if variant:
            entry.setdefault("varies_by", variesBy)
            entry.setdefault("parties", {})[str(variant).strip().lower()] = party
            entry.pop("party", None)   # one shape or the other, never both
        elif entry.get("parties"):
            raise ValueError(
                f"{trainerId!r} stores one party per "
                f"{entry.get('varies_by', 'variant')} "
                f"({', '.join(sorted(entry['parties'])) or 'none yet'}); say "
                f"which one this capture is.")
        else:
            entry["party"] = party
        self.save()
        return entry


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

VERDICT_LABEL = {"ready": "READY", "risky": "RISKY", "not_ready": "NOT READY",
                 "unknown": "UNKNOWN"}


def summarize(report: dict, trainerName: str = "", levels=None, ways=None) -> str:
    """One or two lines - what goes in the model's prompt every turn. `levels` is a levelsWay, and `ways`
    (waysToReady) replaces it."""
    label = VERDICT_LABEL.get(report["verdict"], report["verdict"])
    who = f" vs {trainerName}" if trainerName else ""
    line = f"READINESS{who}: {label} - {report['summary']}."
    if ways:
        line += " Ways to READY: " + "; ".join(wayText(w) for w in ways) + "."
    elif levels and ways is None:
        line += f" Estimate: {wayText(levels)}."
    elif not levels and report["verdict"] in ("not_ready", "risky"):
        # The projection scales stats, not movesets, and a level-up move is
        # exactly what turns a losing gym fight around (a Bulbasaur that can't
        # scratch ONIX at Lv7 learns VINE WHIP at Lv13 and 4x's it). Say so,
        # rather than claiming training is hopeless.
        line += (f" Training for {MAX_LEVEL_SEARCH} levels doesn't fix this on "
                 f"its own - though this estimate can't see moves you'd learn "
                 f"along the way, so a new move may change it. A Pokemon with a "
                 f"better type matchup would help.")
    return line


def describe(report: dict, trainerName: str = "", levels=None, ways=None) -> str:
    """The full breakdown, for a human or for an on-demand `check` command."""
    lines = [summarize(report, trainerName, levels, ways), ""]

    lines.append("THEIR TEAM, AND YOUR BEST ANSWER")
    for entry in report["coverage"]:
        best = entry["best"]
        mark = "ok  " if entry["covered"] else "LOSS"
        if best["turnsToWin"] is None:
            detail = "you have no move that damages it"
        else:
            detail = (f"{best['you']} needs {best['turnsToWin']} turn(s) with "
                      f"{best['yourMove']}; it needs "
                      f"{best['turnsToLose'] if best['turnsToLose'] else 'never'}"
                      f" with {best['theirMove'] or '-'}"
                      f" ({'you move' if best['youFirst'] else 'it moves'} first)"
                      + (f", after {' and '.join(best['opener'])}" if best["opener"] else ""))
        lines.append(f"  [{mark}] {entry['foe']}: {detail}")

    lines.append("")
    lines.append("RUNNING THE WHOLE TEAM WITH ONE POKEMON")
    for run in report["sweepers"][:3]:
        head = ("survives" if run["survives"]
                else f"faints to {run['failedOn']}")
        lines.append(f"  {run['who']}: {head} "
                     f"({run['hpFraction']:.0%} HP left)")
        for step in run["log"]:
            lines.append(f"      {step}")
    if report.get("healed"):
        lines.append("")
        lines.append("  (assumes you heal at a Pokemon Center first, and that "
                     "you pick the best move every turn, use the bag's healing items "
                     "when a hit would take the rest of your HP, and open with a sleep "
                     "move or LEECH SEED when it pays)")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _liveState(host: str, port: int):
    import game
    import rommaps
    from mgba_client import MGBAClient
    with MGBAClient(host=host, port=port) as client:
        maps = rommaps.load()
        return game.state(client, rom=maps.rom if maps is not None else b"")


def _starterOf(party: list) -> str:
    """Work out the starter for --starter's default, from the CLI only.

    Imported here rather than at the top so the library half of this module
    stays a resolver that is handed a variant and knows nothing about where it
    came from. objectives.py owns per-run facts about the player; it imports
    matchup lazily too, so neither module load can trip over the other.
    """
    if str(HERE.parent) not in sys.path:
        sys.path.insert(0, str(HERE.parent))
    try:
        from objectives import starterOf
    except ImportError:
        return ""
    return starterOf(party)


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("trainer", nargs="?", default="list",
                        help="trainer id to assess, or 'list', or 'capture'")
    parser.add_argument("capture_id", nargs="?", default=None,
                        help="with 'capture': the id to store the foe under")
    parser.add_argument("--name", default="", help="display name when capturing")
    parser.add_argument("--where", default="", help="location when capturing")
    parser.add_argument("--note", default="", help="free note when capturing")
    parser.add_argument("--starter", default="",
                        help="which starter this run took, for trainers whose "
                             "team depends on it (default: read your party)")
    parser.add_argument("--level", type=int, default=None,
                        help="what-if: project your strongest Pokemon to this level")
    parser.add_argument("--hurt", action="store_true",
                        help="assess at current HP instead of assuming a heal")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=54321)
    args = parser.parse_args()

    roster = Roster.load()

    if args.trainer == "list":
        if not roster.ids():
            print(f"No trainers recorded yet in {TRAINER_FILE.name}.")
            print("Start a fight and run: python battle/matchup.py capture <id>")
            return 0
        print(f"Known trainers in {TRAINER_FILE.name}:")
        for tid in roster.ids():
            entry = roster.data[tid]
            variants = roster.variants(tid)
            for variant in variants or [""]:
                party = roster.team(tid, variant=variant)
                team = ", ".join(f"Lv{p['level']} {p['species']}" for p in party)
                label = f"{tid} ({variant})" if variant else tid
                print(f"  {label:<26} {entry.get('name', ''):<16} "
                      f"{entry.get('where', ''):<32} {team}")
        return 0

    if args.trainer == "capture":
        if not args.capture_id:
            print("Usage: python battle/matchup.py capture <id> [--name ...]")
            return 1
        state = _liveState(args.host, args.port)
        enemy = state.get("enemy_party") or []
        if not enemy:
            print("No enemy party in the game state - are you in a battle?")
            return 1
        # Only a trainer already known to vary gets stored per-variant, so a
        # first capture of an ordinary trainer isn't split by a starter that
        # has nothing to do with their team.
        variant = ""
        if args.starter or roster.varies(args.capture_id):
            variant = (args.starter
                       or _starterOf(state.get("party") or [])).strip().lower()
            if not variant:
                print(f"'{args.capture_id.lower()}' stores one team per "
                      f"starter and your party doesn't say which you took. "
                      f"Pass --starter.")
                return 1
        try:
            roster.record(args.capture_id, enemy, name=args.name,
                          where=args.where, note=args.note, variant=variant)
        except ValueError as exc:
            print(f"matchup: {exc}")
            return 1
        stored = roster.team(args.capture_id, variant=variant)
        under = args.capture_id.lower() + (f" ({variant})" if variant else "")
        print(f"Recorded {len(stored)} Pokemon under '{under}':")
        for p in stored:
            print(f"  Lv{p['level']} {p['species']}  HP {p['max_hp']}  "
                  f"{', '.join(m['name'] for m in p.get('moves', []))}")
        return 0

    if roster.get(args.trainer) is None:
        print(f"No team recorded for {args.trainer!r}. "
              f"Known: {', '.join(roster.ids()) or '(none)'}")
        return 1

    state = _liveState(args.host, args.port)
    party = state.get("party") or []
    if not party:
        print("Your party is empty.")
        return 1

    variant = (args.starter or _starterOf(party)).strip().lower()
    team = roster.team(args.trainer, variant=variant)
    if not team:
        choices = roster.variants(args.trainer)
        print(f"No team recorded for {args.trainer!r}"
              + (f" with a {variant} start. Recorded: {', '.join(choices)}"
                 if choices else "."))
        return 1

    if args.level is not None:
        lead = max(party, key=lambda p: p.get("level", 0))
        party = [projectToLevel(lead, args.level)] + [p for p in party if p is not lead]

    data = GameData.load()
    try:
        book = MoveBook.load()
    except LearnError:
        book = None
    report = assess(data, party, team, healed=not args.hurt, book=book, alone=roster.alone(args.trainer))
    entry = roster.get(args.trainer) or {}
    levels = (levelsWay(party, levelsNeeded(data, party, team, book=book, alone=roster.alone(args.trainer)))
              if report["verdict"] != "ready" else None)
    print()
    print(describe(report, entry.get("name") or args.trainer, levels))
    return 0


if __name__ == "__main__":
    sys.exit(main())
