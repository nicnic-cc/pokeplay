"""Heal advice: whether a trip to the nurse is worth the walk.

The thresholds, `PPWatcher` (the highest PP seen for each move) and `healReasons`, the list the report's HEALING
block prints. Nothing here reads the game.
"""

from __future__ import annotations

import json

# A Pokemon Center trip costs nothing but turns, and turns are the only thing
# this harness is short of. So the advice is tied to the party as it actually
# is, and there are exactly three things a nurse fixes that the player cannot:
# a status condition, missing HP, and spent PP. Half is the threshold for the
# latter two because below half you are one bad fight from a whiteout, and
# above it a detour costs more than it buys.
HEAL_HP_FRACTION = 0.5
HEAL_PP_FRACTION = 0.5


class PPWatcher:
    """The highest PP ever seen for each move, which is the only maximum we get.

    GAME_STATE reports a move's current PP and its PP Up bonus, but never its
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


def healReasons(party: list, watcher: PPWatcher | None = None) -> list:
    """Everything a nurse would fix right now, one short phrase each.

    An empty list is a real answer - the party is fine - and is reported as
    plainly as a full one, because "no reason to heal" is what stops the model
    walking back to the Center between every patch of grass.
    """
    reasons = []
    for mon in party or []:
        if mon.get("is_egg"):
            continue           # an egg has no HP, no status and no moves
        label = mon.get("nickname") or mon.get("species") or "?"

        status = (mon.get("status") or "OK").upper()
        if status not in ("OK", ""):
            reasons.append(f"{label} is {status}")

        maxHp = int(mon.get("max_hp") or 0)
        hp = int(mon.get("hp") or 0)
        if maxHp > 0 and hp < maxHp * HEAL_HP_FRACTION:
            where = "has fainted" if hp <= 0 else (
                f"is on {hp}/{maxHp} HP ({100 * hp / maxHp:.0f}%)")
            reasons.append(f"{label} {where}")

        for move in mon.get("moves") or []:
            if not move.get("name"):
                continue           # an empty slot is not a move with no PP
            full = watcher.maxFor(mon, move) if watcher else None
            pp = int(move.get("pp") or 0)
            # Zero is the one shortage that needs no maximum to recognise, and
            # it is the worst one: the move cannot be used at all. Reporting it
            # only when the high-water mark happens to be known is how a move
            # already spent when the harness started stayed invisible - the
            # mark was zero, so `full` was falsy, so the block below skipped it
            # and HEALING went on claiming every move was above half its PP.
            if pp <= 0:
                reasons.append(f"{label}'s {move.get('name')} is out of PP "
                               f"and cannot be used")
            elif full and pp < full * HEAL_PP_FRACTION:
                reasons.append(f"{label}'s {move.get('name')} is on "
                               f"{pp}/{full} PP")
    return reasons
