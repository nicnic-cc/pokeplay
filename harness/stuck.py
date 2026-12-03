"""The stuck facts one function computes, so the /status meters and the report's NOTE cannot drift apart."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import dialog


@dataclass(frozen=True)
class Oscillation:
    """Two commands undoing each other: the action each way, the window's turns, and how often it switched."""

    first: str
    second: str
    turns: int
    swings: int


@dataclass(frozen=True)
class StuckFacts:
    """What the loop nets know this turn; kind names the first fact in the nets' firing order."""

    repeat: int
    oscillation: Oscillation | None
    answer: str
    refusal: str
    kind: str
    threshold: int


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


def facts(history: list, cfg, inBattle: bool = False) -> StuckFacts:
    """Repeat, oscillation, answer and refusal in the nets' firing order; a battle zeroes the loop facts.

    cfg may be a partial test double: without the answer window its answer and refusal stay empty."""
    threshold = getattr(cfg, "repeatAlert", 3)
    if inBattle:
        return StuckFacts(0, None, "", "", "", threshold)
    repeat = 0
    if history:
        last = (history[-1].get("action"), history[-1].get("result"))
        for entry in reversed(history):
            if (entry.get("action"), entry.get("result")) != last:
                break
            repeat += 1
    oscillation = _oscillation(history, threshold)
    window, repeats = getattr(cfg, "answerWindow", None), getattr(cfg, "answerRepeats", None)
    answer = sameAnswer(history, window, repeats) if window is not None and repeats is not None else ""
    refusal = sameRefusal(history, window, repeats) if window is not None and repeats is not None else ""
    kind = ("repeat" if repeat >= threshold else "oscillation" if oscillation
            else "answer" if answer else "refusal" if refusal else "")
    return StuckFacts(repeat, oscillation, answer, refusal, kind, threshold)


def _oscillation(history: list, threshold: int) -> Oscillation | None:
    """Two actions switching back and forth in the window, battle turns left out.

    A wild fight between every two walks hid the loop, and a repeat of one command inside it
    (heal, heal, collect) is still the same two goals pulling apart."""
    recent = [e for e in history if not e.get("inBattle")][-(2 * threshold):]
    if len(recent) < 4:
        return None
    steps = [(e.get("action"), e.get("result")) for e in recent]
    if len({action for action, _r in steps}) != 2:
        return None
    swings = sum(steps[i][0] != steps[i - 1][0] for i in range(1, len(steps)))
    if swings < threshold:
        return None
    two, one = dict.fromkeys(action for action, _r in reversed(steps))
    return Oscillation(first=one, second=two, turns=len(steps), swings=swings)
