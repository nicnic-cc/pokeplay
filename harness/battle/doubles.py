"""Double battles in the report: both of ours against both foes, who each move hits, and the calculator's pick.

Game facts (pokefirered): our battlers are 0 (left) and 2 (right), the foe's 1 and 3, and the foe side is drawn
mirrored, so battler 3 shows on the screen's left (include/constants/battle.h). A move that hits both foes does half
damage while both stand (pokemon.c), and Earthquake-type moves hit our own partner too, at full damage. Each foe's AI
picks one of ours at random, then its move (battle_ai_script_commands.c).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from damage_calc import Pokemon
from live_calc import Row, Session, build_rows, describe, effective_speed, hp_line, ko_text, move_names, to_pokemon

HERE = Path(__file__).resolve().parent
# gBattleMoves' target byte (moveData.json, from the ROM): pokefirered include/battle.h MOVE_TARGET_*.
TARGET_SELECTED, TARGET_BOTH, TARGET_FOES_AND_ALLY = 0x00, 0x08, 0x20
_TARGETS = {m["name"]: m["target"] for m in json.loads((HERE / "moveData.json").read_text(encoding="utf-8"))}


def moveTarget(name: str) -> int:
    return _TARGETS.get(name.upper(), TARGET_SELECTED)


@dataclass
class Battler:
    battler: int
    raw: dict
    mon: Pokemon | None

    @property
    def ours(self) -> bool:
        return self.battler % 2 == 0

    @property
    def alive(self) -> bool:
        return self.mon is not None and self.mon.current_hp > 0 and not self.raw.get("absent")

    @property
    def name(self) -> str:
        return self.raw.get("nickname") or self.raw.get("species") or "?"

    @property
    def side(self) -> str:
        """Left or right as the screen draws it."""
        return "left" if self.battler in (0, 3) else "right"

    @property
    def label(self) -> str:
        return f"{self.name} ({'your ' + self.side if self.ours else 'on the ' + self.side})"


def battlers(battle: dict) -> list[Battler]:
    """The four on the field, absent ones left out."""
    out = []
    for raw in battle.get("battlers") or ():
        if raw.get("absent") or not raw.get("species"):
            continue
        out.append(Battler(int(raw["battler"]), raw, to_pokemon(raw)))
    return out


def hits(name: str, attacker: Battler, target: Battler | None, field: list[Battler]) -> list[Battler]:
    """Who a move lands on: its one target, both foes, or everyone else standing (Earthquake). [] for self moves."""
    bits = moveTarget(name)
    if bits == TARGET_SELECTED:
        return [target] if target is not None else []
    standing = [b for b in field if b.alive and b.battler != attacker.battler]
    if bits & TARGET_BOTH:
        return [b for b in standing if b.ours != attacker.ours]
    if bits & TARGET_FOES_AND_ALLY:
        return standing
    return []


def _spread(names, attacker: Battler, field: list[Battler]) -> frozenset:
    foes = [b for b in field if b.alive and b.ours != attacker.ours]
    return frozenset(n for n in names if moveTarget(n) & TARGET_BOTH and len(foes) == 2)


def _rows(session: Session, attacker: Battler, defender: Battler, field: list[Battler]) -> list[Row]:
    names = move_names(attacker.raw)
    assert attacker.mon is not None and defender.mon is not None
    return build_rows(session, attacker.mon, defender.mon, names, attacker.raw, double=True,
                      spread=_spread(names, attacker, field))


def _rowsByName(session: Session, attacker: Battler, defender: Battler, field: list[Battler]) -> dict:
    """{the game's move name: its row}. The calculator spells some apart (SOLARBEAM is its Solar Beam)."""
    rows = {r.move.name: r for r in _rows(session, attacker, defender, field)}
    out = {}
    for name in move_names(attacker.raw):
        move = session.resolve(name)
        if move is not None and move.name in rows:
            out[name] = rows[move.name]
    return out


@dataclass
class Pick:
    move: str
    target: Battler | None  # None: the move needs no choice
    value: float            # expected damage that lands on foes still standing, less what it does to the partner
    kos: int


def picks(session: Session, me: Battler, field: list[Battler], partner: Battler | None) -> list[Pick]:
    """Every usable damaging move of `me` on every target it can be aimed at, best first.

    The partner's chosen move is taken off the foes' HP first, so the pick does not pile onto a foe it already
    finishes. Damage past a foe's HP counts for nothing, and a hit on the partner counts against."""
    foes = [b for b in field if b.alive and not b.ours]
    left = {b.battler: float(b.mon.current_hp) for b in foes if b.mon is not None}
    chosen = (partner.raw.get("chosen_move") or "") if partner is not None else ""
    if partner is not None and chosen and partner.alive:
        aimed = next((b for b in field if b.battler == partner.raw.get("chosen_target")), None)
        for foe in hits(chosen, partner, aimed, field):
            if foe.battler in left and (row := _rowsByName(session, partner, foe, field).get(chosen)) is not None:
                left[foe.battler] = max(0.0, left[foe.battler] - row.expected)
    out = []
    for name in move_names(me.raw):
        aims: list = list(foes) if moveTarget(name) == TARGET_SELECTED else [None]
        for aim in aims:
            value, kos, usable = 0.0, 0, False
            for hit in hits(name, me, aim, field):
                row = _rowsByName(session, me, hit, field).get(name)
                if row is None or not row.is_damaging or not row.is_usable:
                    continue
                usable = True
                if hit.ours:
                    value -= row.expected
                elif hit.battler in left:
                    value += min(row.expected, left[hit.battler])
                    kos += row.expected >= left[hit.battler] > 0
            if usable:
                out.append(Pick(name, aim, value, kos))
    out.sort(key=lambda p: (p.value, p.kos), reverse=True)
    return out


def bestTargets(found: list[Pick]) -> dict:
    """{move: the battler id the pick would aim it at} for moves with a target: `use` without `on` aims there."""
    best: dict = {}
    for p in found:
        if p.target is not None and p.move.upper() not in best:
            best[p.move.upper()] = p.target.battler
    return best


def _cell(row: Row | None, defender: Battler) -> str:
    if row is None or defender.mon is None:
        return "-"
    res = row.result
    if not row.is_damaging:
        return "-"
    pct = f"{100.0 * res.min_damage / defender.mon.max_hp:.0f}-{100.0 * res.max_damage / defender.mon.max_hp:.0f}%"
    return f"{res.min_damage}-{res.max_damage} ({pct}) {ko_text(row, defender.mon)}"


def _moveLines(session: Session, attacker: Battler, field: list[Battler]) -> list[str]:
    foes = [b for b in field if b.alive and b.ours != attacker.ours]
    partner = next((b for b in field if b.alive and b.ours == attacker.ours and b.battler != attacker.battler), None)
    tables = {b.battler: _rowsByName(session, attacker, b, field) for b in foes + ([partner] if partner else [])}
    lines = []
    for name in move_names(attacker.raw):
        rows = [tables[b.battler].get(name) for b in foes]
        row = next((r for r in rows if r is not None), None)
        if row is None:
            continue
        pp = row.pp if row.pp is not None else "-"
        head = f"  {name:<13} {row.move.type:<9}{pp!s:>3}pp {int(row.accuracy * 100):>3}%  "
        if row.move.is_status:
            effect = (row.move.effect or "status move").split(".")[0].strip()
            lines.append(head + effect[:60])
        else:
            bits = moveTarget(name)
            cells = [f"{b.name}: {_cell(tables[b.battler].get(name), b)}" for b in foes]
            if bits & (TARGET_BOTH | TARGET_FOES_AND_ALLY):
                how = "hits both foes" + (", halved while both stand" if len(foes) == 2 else "")
            else:
                how = "one target"
            lines.append(head + how + " | " + " | ".join(cells))
            if bits & TARGET_FOES_AND_ALLY and partner is not None:
                lines.append(f"  {'':<13} ! also hits your {partner.name}: "
                             f"{_cell(tables[partner.battler].get(name), partner)}")
        if not row.is_usable:
            lines.append(f"  {'':<13} ! out of PP - the game will not let you pick this move")
    return lines


def printDouble(session: Session, battle: dict):
    field = battlers(battle)
    asking = int(battle.get("asking") or 0)
    me = next((b for b in field if b.battler == asking), None)
    print()
    print("=" * 78)
    print("DOUBLE BATTLE - two of yours against two of theirs. The game asks what each of yours does, one at a time.")
    for ours, title in ((True, "YOURS"), (False, "FOES ")):
        for b in sorted((b for b in field if b.ours == ours), key=lambda b: b.side):
            assert b.mon is not None
            note = ""
            if b.ours and b.battler == asking:
                note = "   <- the game asks about this one now"
            elif b.ours and b.raw.get("chosen_move"):
                aim = next((t for t in field if t.battler == b.raw.get("chosen_target")), None)
                aimed = f" on {aim.name}" if aim is not None and moveTarget(b.raw["chosen_move"]) == TARGET_SELECTED else ""
                note = f"   chose {b.raw['chosen_move']}{aimed}"
            elif not b.alive:
                note = "   fainted"
            print(f"{title} {b.side:<6}{describe(b.mon, b.raw)}{note}")
            print(f"             {hp_line(b.mon)}")
            title = "     "
    speeds = sorted(((effective_speed(b.mon), b.name) for b in field if b.alive and b.mon is not None), reverse=True)
    print("      Speed, fastest first: " + ", ".join(f"{name} {speed}" for speed, name in speeds)
          + " (a move with priority goes first)")
    if me is None or not me.alive:
        print("=" * 78)
        return
    print("-" * 78)
    print(f"{me.name}'s MOVES   (`use <move> on <foe>` aims a one-target move; left and right as on screen)")
    for line in _moveLines(session, me, field):
        print(line)
    print("-" * 78)
    print("INCOMING - each foe picks one of yours at random, then its move")
    for foe in (b for b in field if b.alive and not b.ours):
        print(f" {foe.label}:")
        ours = [b for b in field if b.alive and b.ours]
        tables = {b.battler: _rowsByName(session, foe, b, field) for b in ours}
        for name in move_names(foe.raw):
            rows = [(b, tables[b.battler].get(name)) for b in ours]
            row = next((r for _b, r in rows if r is not None), None)
            if row is None:
                continue
            if row.move.is_status:
                print(f"  {name:<13} {row.move.type:<9}status")
                continue
            spread = " (hits both of yours)" if moveTarget(name) & (TARGET_BOTH | TARGET_FOES_AND_ALLY) else ""
            print(f"  {name:<13} {row.move.type:<9}" + " | ".join(f"{b.name}: {_cell(r, b)}" for b, r in rows)
                  + spread)
    print("=" * 78)
