"""Milestone events the runner writes from RAM: badge gains, new Pokedex species and blackouts.

One event per edge, no browser counters, and a load cuts events newer than its save.
"""

import functools
import json
import struct
from datetime import UTC, datetime
from pathlib import Path

import player_ai
import tiles
from battle_ram import ownedSpecies
from evolve import EVOLUTIONS, SIZE, SLOTS, SPECIES_COUNT


@functools.cache
def evolutionTargets() -> dict:
    """Species an evolution can produce, from the ROM's evolution table, to keep evolutions out of catches."""
    try:
        rom = tiles._rom()
    except (KeyError, OSError):
        return {}
    found = {}
    for sid in range(1, SPECIES_COUNT):
        at = EVOLUTIONS - tiles.ROM_BASE + SLOTS * SIZE * sid
        targets = frozenset(t for method, _, t, _ in (
            struct.unpack_from("<HHHH", rom, at + SIZE * k) for k in range(SLOTS))
            if method and 0 < t < SPECIES_COUNT)
        if targets:
            found[sid] = targets
    return found


def facts(obs, client) -> dict:
    """The RAM facts one observation holds, with an empty Pokedex when its read fails."""
    try:
        owned = ownedSpecies(client)
    except Exception:  # noqa: BLE001 - a failed RAM read must never fail the turn
        owned = {}
    party = {int(m.get("species_id") or 0) for m in obs.state.get("party") or [] if not m.get("is_egg")}
    return {"turn": obs.turn, "badges": int(obs.state.get("player", {}).get("badges") or 0),
            "wiped": player_ai._partyWiped(obs.state), "owned": dict(owned), "party": party,
            "map": obs.fix["mapName"] if obs.fix else obs.respawn}


def detect(before: dict | None, now: dict) -> list:
    """Events for the edges between two observations. A first observation is a baseline, not an event."""
    if before is None:
        return []
    events = []

    def event(kind, text):
        events.append({"time": datetime.now(UTC).isoformat(), "turn": now["turn"], "kind": kind,
                       "text": text, "map": now["map"]})

    if now["badges"] > before["badges"]:
        event("badge", f"Earned badge {now['badges']}.")
    evolved = {target for sid in before["party"] for target in evolutionTargets().get(sid, ())}
    for sid in sorted(set(now["owned"]) - set(before["owned"]) - evolved):
        event("catch", f"A {now['owned'][sid]} was added to your Pokedex.")
    if now["wiped"] and not before["wiped"]:
        event("blackout", f"Blacked out in {now['map']}." if now["map"] else "Blacked out.")
    return events


class MilestoneLog:
    """The file and the previous observation's facts; Runner owns one for the whole run."""

    def __init__(self, path: Path | None):
        self.path, self.baseline = path, None

    def observe(self, obs, client) -> list:
        """Write the edges from the last observation to this one, or just set the baseline on the first."""
        now = facts(obs, client)
        events = detect(self.baseline, now)
        self.baseline = now
        if events:
            self.write(events)
        return events

    def write(self, events: list):
        if self.path is None:
            return
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                for entry in events:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            print(f"milestone log not written ({exc})")

    def cut(self, savedAt: datetime) -> str:
        """Drop events after a save, and forget the baseline: the next turn starts a new run."""
        self.baseline = None
        if self.path is None or not self.path.exists():
            return "no milestone log to cut"
        try:
            keep, moved = [], 0
            for line in self.path.read_text(encoding="utf-8").splitlines(keepends=True):
                try:
                    later = datetime.fromisoformat(json.loads(line)["time"]) > savedAt
                except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                    later = False  # a torn line stays: the file is a record, not a database
                if later:
                    moved += 1
                else:
                    keep.append(line)
            if moved:
                temp = self.path.with_suffix(".jsonl.tmp")
                temp.write_text("".join(keep), encoding="utf-8")
                temp.replace(self.path)
        except (OSError, UnicodeDecodeError) as exc:
            return f"milestone log not cut ({exc})"
        return f"{moved} event{'s' if moved != 1 else ''} dropped"
