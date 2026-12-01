"""Actions._describeRun (a stuck goto or train names the tile it ran into; one that walked 0 steps says it was
already there),
and player_ai._boxToNote (the harness's own sentence in dialogText goes to NOTE, not the quoted box text),
and Observation._history (in battle it lists only the current battle's turns, never an earlier battle's, with the command
that started it, and a result that quotes the battle is never cut),
and player_ai._recordMove (a walk that failed from a map is kept per map, said once it fails there again, and cleared
by arriving from there, by age), with the UNFINISHED block dropping "run it again" for such a walk.

Pure logic on fake turns, no emulator: deploy/test-box.sh run tests/test_stuck.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
HARNESS = ROOT / "harness"
for p in (HARNESS, HARNESS / "locationTracking"):
    sys.path.insert(0, str(p))
from typing import Any, cast

import objectives
import observation
import player_ai


def test_wild_levels_too_low():
    assert observation.wildLevelsTooLow(50, [[20, 24], [30, 34]]) is True
    assert observation.wildLevelsTooLow(25, [[20, 24], [30, 34]]) is False
    assert observation.wildLevelsTooLow(50, []) is False
    assert observation.wildLevelsTooLow(50, [[None, None]]) is False


def test_setpursuit_all_caught_no_crash():
    fake = SimpleNamespace()
    fake.pursuit = "stale"
    fake.memory = SimpleNamespace(data={"objective_id": "catch-30", "pursuit": None})
    fake.memory.save = lambda: None
    fake.actions = SimpleNamespace(lastTarget="train", lastStatus="encountered",
                                   observation=SimpleNamespace(wildHere=([("PIDGEY", True, (2, 3)),
                                                                         ("RATTATA", True, (2, 4))], 0)))
    fake.cfg = SimpleNamespace(pursuitTimeout=60)
    fake.turn = 1
    fake._clearPursuit = lambda: setattr(fake, "pursuit", None)
    fake._savePursuit = lambda: None
    player_ai.PlayerAI._setPursuit(cast(Any, fake), "train", [], "", {})
    assert fake.pursuit is None


def test_owned_foe_safari_returns_empty():
    obs = SimpleNamespace(safariBattle=True, foeOwned=False, foeSpecies="Pidgey", trainerBattle=False, balls=0)
    assert observation.Observation._ownedFoe(cast(Any, obs)) == ""

STATE = {"player": {"map_bank": 3, "map_number": 19, "x": 14, "y": 32}}
STUCK = "go to Viridian City: stuck after 4 step(s) - blocked 4x heading {} from 3-19-Route1 (14, 32)"


@pytest.mark.parametrize("command, args", [("goto", ["viridian", "city"]), ("train", [])])
def test_stuck_run_names_the_ledge(command, args):
    """Route 1 under the ledge: a run stuck heading Up gains the ledge's words; the ROM path is ROM= in the box."""
    stuck = {"goal": "go to Viridian City", "status": "stuck", "steps": 3,
             "reason": "blocked 3x heading Up from 3-19-Route1 (14, 32)"}
    nav = SimpleNamespace(pf=SimpleNamespace(getAvailableLandmarks=lambda: ["Viridian City"], objectIndex={},
                                             connections={}),
                          goTo=lambda target, maxSteps: stuck, goTrain=lambda maxSteps: stuck,
                          _ramPos=lambda: (3, 19, 14, 32), client=SimpleNamespace(read_range=lambda _a, n: bytes(n)),
                          observe=lambda: (None, {}))
    actions = player_ai.Actions.__new__(player_ai.Actions)  # no emulator: only what the command reads
    vars(actions).update(nav=nav, observation=None, cfg=SimpleNamespace(moveBudget=40))
    said = getattr(actions, command)(args)
    assert said.startswith("go to Viridian City: stuck after 3 step(s) - blocked 3x heading Up")
    assert "one-way ledge: it can only be jumped going Down" in said


def test_a_goto_to_where_you_stand_says_so():
    """2026-10-23: 'arrived after 0 step(s) - reached target' three turns running read as progress."""
    actions = player_ai.Actions.__new__(player_ai.Actions)
    vars(actions).update(nav=SimpleNamespace(_ramPos=lambda: (3, 20, 8, 3)))
    here = {"goal": "go to Route 2 North", "status": "arrived", "steps": 0, "reason": "reached target"}
    said = actions._describeRun(here)
    assert "arrived" not in said and "already" in said, said
    talked = {**here, "reason": "reached target and pressed A"}
    assert "arrived after 0 step(s)" in actions._describeRun(talked)


@pytest.mark.parametrize("said", ["Your Pokemon have all fainted. The game is ending the battle."])
def test_harness_sentence_is_a_note_not_box_text(said):
    obs = player_ai.Observation(turn=1, state={}, fix=None, dialogOpen=True, dialogText=said, dialogTextLive=True,
                                note="Older warning.")
    player_ai._boxToNote(obs)
    block = obs._dialogBlock()
    assert "It says" not in block and "A TEXT BOX IS OPEN" in block
    assert obs.note.endswith(" Older warning.") and said.split(".")[0] in obs.note


def test_battle_history_is_this_battle_only():
    def turn(n, action, result, inBattle=True):
        return {"turn": n, "action": action, "result": result, "inBattle": inBattle}
    history = [turn(1, "use Vine Whip", 'the battle said: "Wild PIDGEY fainted!"'),
               turn(2, "press a", "the battle is over"),
               turn(3, "train", 'the battle said: "Wild RATTATA appeared!"', inBattle=False),
               turn(4, "press a", 'the battle moved on: "Go! BULBASAUR!"'),
               turn(5, "press b", 'the battle moved on: "What will BULBASAUR do?"')]
    obs = player_ai.Observation(turn=6, state={}, fix=None, inBattle=True)
    block = obs._history(history, 6)
    assert "turn 4:" in block and "turn 5:" in block, block
    assert "PIDGEY" not in block and "battle is over" not in block, block


def test_the_command_that_started_the_battle_is_in_its_history():
    """Its entry is logged out of battle (the state its command began in): a goto stopped by a trainer and pressed
    into the battle was listed only as what came before it, and the battle's first report had no battle history."""
    def turn(n, action, result, inBattle):
        return {"turn": n, "action": action, "result": result, "inBattle": inBattle}
    history = [turn(1, "heal", "healed", False),
               turn(2, "goto LEADER", 'stopped you - a battle started - then the battle said: "Go! NOODLE!"', False)]
    obs = player_ai.Observation(turn=3, state={}, fix=None, inBattle=True)
    block, recall = obs._history(history, 6), obs._recall(history, 6)
    assert block.startswith("WHAT YOU HAVE DONE IN THIS BATTLE") and "turn 2:" in block, block
    assert "turn 1:" in recall and "turn 2:" not in recall, recall


def test_a_battle_quote_is_never_cut():
    """A result over 300 characters of battle quotes keeps its last page: it is often the foe's move."""
    pages = ["NOODLE used RAZOR LEAF!", "It's super effective!", "Wild MANKEY fainted!",
             "NOODLE gained 169 EXP. Points!", "NOODLE grew to LV. 27!", "Wild ZUBAT appeared!",
             "Go! NOODLE!", "Wild ZUBAT used SUPERSONIC!", "NOODLE became confused!", "Wild ZUBAT used ASTONISH!"]
    result = "used RAZOR LEAF - then the battle said: " + " / ".join(f'"{p}"' for p in pages)
    assert len(result) > 300
    history = [{"turn": 1, "action": "use razor leaf", "result": result, "inBattle": True}]
    block = player_ai.Observation(turn=2, state={}, fix=None, inBattle=True)._history(history, 6)
    assert '"Wild ZUBAT used ASTONISH!"' in block, block
    walk = {"turn": 1, "action": "move up", "result": "x" * 300, "inBattle": False}
    assert len(player_ai.Observation._line(walk)) < 220


def test_a_failed_goto_is_kept_said_on_a_retry_and_cleared_by_arriving(tmp_path):
    """Memory.recordFail through _recordMove: the spelling the model typed does not split it, a battle does not count."""
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)
    ai.memory = objectives.Memory(path=tmp_path / "m.json")
    ai.turn, ai._failNote = 10, ""

    def turn(typed, status, state=STATE):
        ai.turn += 1
        ai.actions = player_ai.Actions.__new__(player_ai.Actions)
        ai.actions.lastTarget, ai.actions.lastStatus = "Viridian City", status
        ai._recordMove("goto", typed.split(), STUCK.format("Up"), state)
        return ai._failNote

    assert turn("ViridianCity", "stuck") == ""
    assert turn("viridian city", "interrupted") == ""
    assert "failed 2 times from this map" in turn("Viridian City", "gave_up")
    assert turn("Viridian City", "arrived", state={"player": {**STATE["player"], "map_number": 1}}) == ""
    kept = ai.memory.failedMove("3-19", "goto viridian city", ai.turn)
    assert kept is not None and kept["n"] == 2  # arriving from elsewhere
    assert turn("Viridian City", "arrived") == ""
    assert ai.memory.failedMove("3-19", "goto viridian city", ai.turn) is None

    turn("Viridian City", "stuck")
    assert ai.memory.failedMove("3-19", "goto viridian city", ai.turn + objectives.FAIL_TURNS) is None  # too old


def test_a_recorded_failure_drops_run_it_again():
    pursuit = player_ai.Pursuit(verb="goto", target="Viridian City", turn=5)
    obs, cfg = player_ai.Observation(turn=9, state=STATE, fix=None, pursuit=pursuit), player_ai.Config()
    assert "Run `goto Viridian City` again" in obs._pursuitBlock(cfg)
    obs.pursuitFailed = {"n": 2, "turn": 8, "why": "gave up after 60 steps"}
    block = obs._pursuitBlock(cfg)
    assert "failed 2 time(s) from this map" in block and "again" not in block
