"""The model's notes with what it needs to judge them: when, where and under which goal each was written.

A note stays in every report until newer ones push it out, so one that stopped being true keeps steering the
model. No code here decides that a note is stale: the facts go beside it and the model drops it with `unnote`.
"""

import re
import secrets
from datetime import datetime

HEADER = "  Notes you wrote earlier:"  # upstream's bare list, which block() replaced
PLACE_KEYS = {"map", "objective", "goal"}  # what where() can store
OURS = "  Notes you wrote earlier (when a note is no longer true, drop it with `unnote <words from it>`):"


def newId() -> str:
    """A short id that stays with a note through edits, refreshes and loads."""
    return secrets.token_hex(4)


def listing(entries: list, limit: int) -> list:
    """Notes for a person, with the report's current window marked; no authorship marker."""
    first = max(0, len(entries) - max(0, limit))
    return [{"id": n.get("id"), "text": n.get("text"), "turn": n.get("turn"), "time": n.get("time"),
             "place": {k: n[k] for k in PLACE_KEYS if k in n}, "visible": i >= first}
            for i, n in enumerate(entries)]


def squash(text: str) -> str:
    """Letters and digits only, lowercased: how notes and names are compared."""
    return re.sub(r"[^a-z0-9]+", "", str(text).lower())

def where(mapName: str, objective) -> dict:
    """What gets stored with a note written now: the map and the objective in force."""
    place = {"map": mapName} if mapName else {}
    if objective is not None:
        place |= {"objective": objective.id, "goal": objective.title}
    return place


def stamp(notes: list, text: str, place: dict) -> None:
    """Store place with the note Memory.note is writing or refreshing for text: all of it, so a refresh in a
    battle (no map) does not keep the old map beside the new time."""
    now = datetime.now().isoformat(timespec="seconds")  # a refresh keeps the first time: a Load would keep the new place
    for entry in notes:
        if squash(entry.get("text", "")) == squash(text):
            for key in PLACE_KEYS - place.keys():
                entry.pop(key, None)
            entry.update(place, time=now)


def line(entry: dict, turn: int, done: set) -> str:
    """One note and its facts; a note from before they were stored shows only its age."""
    facts = []
    if isinstance(entry.get("turn"), int):
        ago = max(turn - entry["turn"], 0)
        facts.append("written this turn" if ago == 0 else f"written {ago} turn{'s' * (ago != 1)} ago")
    if entry.get("map"):
        facts.append(f"on {entry['map']}")
    if entry.get("goal"):
        facts.append(f'while your goal was "{entry["goal"]}"' + (": that goal is done" if entry.get("objective") in done else ""))
    return f"    - {entry['text']}" + (f" ({', '.join(facts)})" if facts else "")


def block(memory, turn: int, limit: int) -> str:
    """The notes part of objectives.renderObjective's block, or "" with no notes."""
    notes = memory.notes(limit)
    if not notes:
        return ""
    done = {c.get("id") for c in memory.data.get("completed", [])}
    return "\n".join([OURS, *(line(n, turn, done) for n in notes)])


def drop(memory, words: str) -> str:
    """The unnote command: Memory.forget on the words; dropping nothing is an error the model sees."""
    words = " ".join(words.split())
    # forget matches on letters and digits only, and clears every note for "" (in every text), "all" or "everything"
    squashed = squash(words)
    if len(squashed) < 3 or squashed in ("all", "everything"):
        raise ValueError("name the note by a few of its words, e.g. `unnote the gym door`")
    if not (count := memory.forget(words)):
        raise ValueError(f'no note contains "{words}": copy words from one of your notes')
    return f'dropped {count} note{"s" * (count != 1)} containing "{words}"'
