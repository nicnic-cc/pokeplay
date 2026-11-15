"""Pursuit: the walking goal that outlives the turn that set it.

`Pursuit`, the verbs and statuses that decide what is remembered, and the key `Memory.recordFail` files a failed
walk under.
"""

from __future__ import annotations

from dataclasses import dataclass

# The commands that mean "I am going somewhere to do something", as opposed to
# "I am dealing with what is in front of me right now". Only these are worth
# remembering past their own turn.
INTENT_VERBS = ("catch", "train", "goto", "collect", "heal")

# The two that are not finished by arriving anywhere: both walk to grass and
# then wait to be attacked, so the battle that interrupts them is the point of
# them. Everything else is done when it gets where it was going.
PACING_VERBS = ("catch", "train")

# Navigator statuses that mean the goal was reached, so there is nothing left to
# remember. Everything else - interrupted, stuck, gave_up, no_encounter, and
# above all `encountered` - means the goal is alive and unfinished.
DONE_STATUSES = ("arrived", "healed")

# Navigator statuses _recordMove keeps as a failure. `interrupted` is not one: a battle or a box stopped the walk.
FAILED_STATUSES = ("stuck", "no_route", "gave_up")

# Fights a `train team` gives one member before it moves on, so a member that cannot level on the grass it meets does
# not hold the walk for good (a guess: no run has measured how many fights a level takes).
TRAIN_FIGHTS = 20


def _moveKey(verb: str, target: str) -> str:
    """Memory.recordFail's key: the matched label, so "Route4" and "Route 4" are one command."""
    return f"{verb} {target}".lower()


@dataclass
class Pursuit:
    """A walking goal the model set, remembered until it is actually reached.

    The bug this exists for: the report is written from the present tense of the
    screen, and a battle replaces the whole screen. Six turns of `use ember`
    push the `catch pidgey` that started it all out of the history, so by the
    time the battle ends the only record that the player came out here for a
    reason is gone - and the model, reading a report that says nothing about
    catching, walks off to the next objective. Catching a Pokemon then only ever
    happens when a human asks for it in the same breath.

    `catch` is the sharp case, because it is the one command that *succeeds by
    being interrupted*: it paces the grass until something jumps out, so the
    battle is not an accident on the way to the goal, it is the goal. But the
    same forgetting happens to a `goto` cut short by a trainer halfway down a
    route, so everything in INTENT_VERBS gets remembered the same way. Small
    models especially do not infer "I was walking somewhere" from a map.

    It is stored in memories.json rather than in the process, because a hunt is
    exactly the sort of thing an operator restarts the harness in the middle of.
    """

    verb: str
    target: str = ""
    turn: int = 0

    @property
    def command(self) -> str:
        """The command that resumes it - which is the command that set it."""
        return f"{self.verb} {self.target}".strip()

    def asDict(self) -> dict:
        return {"verb": self.verb, "target": self.target, "turn": self.turn}

    @classmethod
    def fromDict(cls, raw) -> Pursuit | None:
        if not isinstance(raw, dict) or not raw.get("verb"):
            return None
        return cls(verb=str(raw["verb"]), target=str(raw.get("target") or ""),
                   turn=int(raw.get("turn") or 0))
