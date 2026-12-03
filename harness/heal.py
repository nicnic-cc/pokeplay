"""Heal advice: whether a trip to the nurse is worth the walk.

The thresholds, `PPWatcher` (the highest PP seen for each move) and `healReasons`, the two lists the report's HEALING
block prints: what only a nurse fixes, and what an item in the bag or one more fight fixes. `shopFixes`: what a mart
sells that would fix a nurse reason. Nothing here reads the game.
"""

from __future__ import annotations

import json

from battle_ram import fullPP, medicineTargets, ppTargets

# A Pokemon Center trip costs nothing but turns, and turns are the only thing
# this harness is short of. So the advice is tied to the party as it actually
# is: a nurse fixes a status, missing HP and spent PP, and so does an item in
# the bag. Half is the threshold because below half you are one bad fight from
# a whiteout, and above it a detour costs more than it buys.
HEAL_HP_FRACTION = 0.5
HEAL_PP_FRACTION = 0.5
# A member that is not the lead fights only when switched in, so it can sink lower. A guess, not measured.
HEAL_BENCH_HP_FRACTION = 0.25


class PPWatcher:
    """The highest PP ever seen for each move, which is the only maximum we get.

    state dict reports a move's current PP and its PP Up bonus, but never its
    maximum - that lives in a ROM table the emulator script doesn't read. The
    high-water mark is a lower bound on the real maximum, and an exact one from
    the first Pokemon Center visit onward, since a nurse fills every move.

    A lower bound is the right way to be wrong here. It can only make the
    harness quieter about PP than it should be; it can never invent a shortage
    and send the player across a route for a move that was already full.
    """

    def __init__(self):
        self._seen: dict[tuple, int] = {}

    @staticmethod
    def _key(mon: dict, move: dict) -> tuple:
        # PP Ups are part of the identity, not a correction to it: using one
        # raises the maximum, so the old mark is stale and deserves to be
        # rebuilt rather than trusted.
        return (mon.get("species_id"), mon.get("nickname"),
                move.get("name"), move.get("pp_up", 0))

    def observe(self, party: list):
        """Fold one turn's party into the marks. Safe to call every turn."""
        for mon in party or []:
            for move in mon.get("moves") or []:
                key = self._key(mon, move)
                pp = int(move.get("pp") or 0)
                if pp > self._seen.get(key, -1):
                    self._seen[key] = pp

    def maxFor(self, mon: dict, move: dict):
        """Best known maximum for this move, or None if it has never been seen
        at anything we can call full."""
        return self._seen.get(self._key(mon, move)) or None

    # ---- persistence ------------------------------------------------------
    # The marks are learned by watching, so a restart used to throw away every
    # maximum this run had earned - and a harness restarted in front of a spent
    # move would then read that move's shortage as its maximum and say nothing.
    # Saving them alongside the turn counter and the pursuit is the same bargain
    # those make: the things that took a run to learn survive one.

    def asDict(self) -> dict:
        """JSON-safe marks. The tuple key is stored as its own JSON text so a
        nickname can contain anything the naming screen allows."""
        return {json.dumps(list(key)): pp for key, pp in self._seen.items()}

    @classmethod
    def fromDict(cls, data) -> PPWatcher:
        """Rebuild from asDict(). Anything unreadable is dropped rather than
        raised on: a lost mark costs one silent turn, and observe() earns it
        back the moment the move is seen full again."""
        watcher = cls()
        for key, pp in (data or {}).items():
            try:
                watcher._seen[tuple(json.loads(key))] = int(pp)
            except (TypeError, ValueError):
                continue
        return watcher


def _bagItems(bag: dict | None, effects: dict | None) -> list:
    """[(name, effect bytes)] for each item in the bag's ITEMS pocket that `bag` can use."""
    out = []
    for item in (bag or {}).get("items") or []:
        effect = (effects or {}).get(item.get("id"))
        if effect and item.get("battle_usage") != 0 and int(item.get("quantity") or 0) > 0:
            out.append((str(item.get("name") or "?"), effect))
    return out


def _medicines(items: list, mon: dict, **only) -> list:
    """The keys of the (key, effect) items that would fix `mon` if `only` were its one problem, by medicineTargets
    on that Pokemon alone."""
    alone = {**mon, **only}
    return [name for name, effect in items if medicineTargets(effect, [alone]) == [0]]


def _lead(party: list) -> dict | None:
    alive = [mon for mon in party or [] if not mon.get("is_egg") and int(mon.get("hp") or 0) > 0]
    return alive[0] if alive else None


def _needs(mon: dict, isLead: bool) -> list:
    """(what, only) for its status and for HP below its line: what in words ("is POISON"), only the fields that
    leave it the one problem, for _medicines."""
    out = []
    status = (mon.get("status") or "OK").upper()
    if status not in ("OK", ""):
        out.append((f"is {status}", {"hp": mon.get("max_hp")}))
    if lowHp(mon, isLead):
        hp, maxHp = int(mon.get("hp") or 0), int(mon.get("max_hp") or 0)
        out.append(("has fainted" if hp <= 0 else f"is on {hp}/{maxHp} HP ({100 * hp / maxHp:.0f}%)",
                    {"status": "OK"}))
    return out


def lowHp(mon: dict, isLead: bool) -> bool:
    maxHp = int(mon.get("max_hp") or 0)
    return maxHp > 0 and int(mon.get("hp") or 0) < maxHp * (HEAL_HP_FRACTION if isLead else HEAL_BENCH_HP_FRACTION)


def hpHurt(party: list) -> bool:
    """Whether healReasons would flag any member's HP: the lead below its line, or a fainted or low bench member.

    Takes anything with hp and max_hp, so a LOST BATTLES start record works as well as the party."""
    lead = _lead(party)
    return any(lowHp(mon, mon is lead) for mon in party or [] if not mon.get("is_egg"))


def _fixLine(names: list, what: str) -> str:
    return " or ".join(f"`bag {name}`" for name in names) + f" would fix {what}"


def healReasons(party: list, watcher: PPWatcher | None = None, bag: dict | None = None,
                effects: dict | None = None, book=None) -> tuple[list, list]:
    """(what only a nurse fixes, what the bag or a fight fixes), one short phrase each.

    `effects` is readItemEffects and `book` a MoveBook. Without the book a move's maximum is the watcher's mark.
    """
    nurse, notes = [], []
    items = _bagItems(bag, effects)
    ppItems = [name for name, effect in items if ppTargets(effect, [], lambda _name: 0) is not None]

    def basePP(name: str) -> int:
        return int((book.move(name) or {}).get("pp") or 0) if book is not None else 0

    def damaging(name: str) -> bool:
        return book is None or int((book.move(name) or {}).get("power", 1) or 0) > 0

    lead = _lead(party)
    for mon in party or []:
        if mon.get("is_egg"):
            continue           # an egg has no HP, no status and no moves
        label = mon.get("nickname") or mon.get("species") or "?"
        for what, only in _needs(mon, mon is lead):
            if fixes := _medicines(items, mon, **only):
                notes.append(_fixLine(fixes, f"{label}, who {what}"))
            else:
                nurse.append(f"{label} {what}")

        for move in mon.get("moves") or []:
            if not move.get("name"):
                continue           # an empty slot is not a move with no PP
            base = basePP(move["name"])
            full = fullPP(base, int(move.get("pp_up") or 0)) if base else (
                watcher.maxFor(mon, move) if watcher else None)
            pp = int(move.get("pp") or 0)
            # Zero needs no maximum to recognise: a move spent before the harness started has no mark at all.
            if pp <= 0:
                what, said = f"{label}'s {move['name']}, out of PP", "is out of PP"
            elif full and pp < full * HEAL_PP_FRACTION:
                what, said = f"{label}'s {move['name']} at {pp}/{full} PP", f"is on {pp}/{full} PP"
            else:
                continue
            notes.append(_fixLine(ppItems, what) if ppItems else f"{label}'s {move['name']} {said}")

    # A move short of PP is a nurse's job only once the lead cannot hit at all; a lead with no damaging move
    # (a SPLASH alone) is left out, since a nurse would not change that.
    if lead is not None and not ppItems:
        hits = [m for m in lead.get("moves") or [] if m.get("name") and damaging(m["name"])]
        if hits and all(int(m.get("pp") or 0) <= 0 for m in hits):
            label = lead.get("nickname") or lead.get("species") or "?"
            nurse.append(f"{label}, your lead, has no damaging move with PP left")
    return nurse, notes


def shopFixes(party: list, wares: list, bag: dict | None, effects: dict | None) -> list:
    """[(ware, label)]: for each nurse reason healReasons gives for a status or HP, the cheapest of `wares`
    (rommaps.Ware) that would fix it, by the test the bag's items get. A reason no ware fixes is left out."""
    items = _bagItems(bag, effects)
    stock = [(ware, effect) for ware in wares if (effect := (effects or {}).get(ware.item))]
    lead, out = _lead(party), []
    for mon in party or []:
        if mon.get("is_egg"):
            continue
        for _, only in _needs(mon, mon is lead):
            if not _medicines(items, mon, **only) and (fixes := _medicines(stock, mon, **only)):
                out.append((min(fixes, key=lambda w: w.price), mon.get("nickname") or mon.get("species") or "?"))
    return out
