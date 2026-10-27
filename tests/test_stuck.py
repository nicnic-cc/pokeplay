"""player_ai's _stuckOnDialog (a wall bumped twice is not a hidden text box; only being frozen in two directions
is, and an A that found nothing or a turn in place clears it, and a talk, examine or goto that arrived without a step tried no way) and its _describeRun (a stuck goto or train names the tile it ran into; one that walked 0 steps says it was already there),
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
import objectives
import player_ai

STATE = {"player": {"map_bank": 3, "map_number": 19, "x": 14, "y": 32}}
BLOCKED = "walked 0 of 1 tile(s) {}, then hit something solid. Now on 3-19-Route1 at tile (14, 32)."
STUCK = "go to Viridian City: stuck after 4 step(s) - blocked 4x heading {} from 3-19-Route1 (14, 32)"
NOTHING = ("pressed A - nothing responded. There is no text box on screen and nothing in front of "
           "you to talk to. Pressing A again will do the same nothing; walk somewhere else instead")


def run(turns):
    """What _stuckOnDialog says after each (action, result[, in_battle]) turn, standing still the whole time."""
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)  # no emulator: only what the check reads
    ai.history, ai._lastRam, ai._immobileStreak = [], None, 0
    said = []
    for action, result, *battle in turns:
        ai.history.append({"action": action, "result": result})
        said.append(player_ai.PlayerAI._stuckOnDialog(ai, {**STATE, "in_battle": bool(battle and battle[0])}))
    return said


def test_same_wall_twice_is_not_a_text_box():
    """Route 1 under the ledge, turns 278-280 of a real run: up, up, up into the same wall."""
    assert run([("move up", BLOCKED.format("Up"))] * 4) == [False] * 4


def test_frozen_in_two_directions_still_is():
    assert run([("move up", BLOCKED.format("Up")), ("move up", BLOCKED.format("Up")),
                ("move left", BLOCKED.format("Left"))])[-1] is True


def test_a_that_found_nothing_clears_it():
    frozen = [("move up", BLOCKED.format("Up")), ("move up", BLOCKED.format("Up")),
              ("move left", BLOCKED.format("Left"))]
    assert run(frozen + [("press a", NOTHING), ("move up", BLOCKED.format("Up"))])[-1] is False


def test_a_turn_in_place_clears_it():
    """The controls answered a press that turned the player, so no hidden box holds them."""
    frozen = [("move up", BLOCKED.format("Up")), ("move up", BLOCKED.format("Up")),
              ("move left", BLOCKED.format("Left"))]
    turned = ("press up", f"pressed UP{player_ai.TURNED}up without a step")
    assert run(frozen + [turned, ("move up", BLOCKED.format("Up"))])[-1] is False


def test_battle_turns_and_a_round_trip_are_not_a_text_box():
    """Route 1, turns 427-433 of a real run: train ends where it began, a battle in between."""
    train = ("train", "train: encountered after 9 step(s) - wild encounter after 9 step(s) in grass")
    battle = [("use tackle", "attacking with TACKLE (move slot 1)")] * 5
    note = ("note grass here", 'wrote it down: "grass here"')  # sets the last position, as turn 426 did
    assert run([note, train, *battle, train]) == [False] * 8


def test_a_walk_into_a_battle_is_not_a_text_box():
    """Route 1, turns 434-446 of a real run: the warning stood in as the battle's text box all fight long."""
    into = ("move left", ("walked 0 of 1 tile(s) Left, then hit something solid. "
                          "Location unknown now (battle, dialog or a fade)."), True)
    battle = [("use tackle", "attacking with TACKLE (move slot 1)", True)] * 3
    after = ("move up", BLOCKED.format("Up"))
    assert run([("move up", BLOCKED.format("Up")), into, *battle, after]) == [False] * 6



@pytest.mark.parametrize("first", [
    ("talk", "walked 0 step(s) to a hiker and pressed A - there is a text box on screen now; keep pressing A"),
    ("goto Mart", ("go to Mart: you were already there, so nothing happened. Running it again does the same "
                   "nothing: pick another place"))])
def test_arriving_without_a_step_tries_no_way(first):
    """A talk, examine or goto that started where it was going pressed A or did nothing: no direction refused it."""
    note = ("note here", 'wrote it down: "here"')
    look = ("examine", "walked 0 step(s) to a sign, faced it and pressed A: no text box opened")
    assert run([note, first, look, ("move up", BLOCKED.format("Up"))]) == [False] * 4

def test_stuck_gotos_in_two_directions_are_a_hidden_box():
    """Same verdict as frozen moves, through goto's wording: a stuck run counts its bumps as steps."""
    assert run([("goto viridian city", STUCK.format(way)) for way in ("Up", "Up", "Left")])[-1] is True


@pytest.mark.parametrize("command, args", [("goto", ["viridian", "city"]), ("train", [])])
def test_stuck_run_names_the_ledge(command, args):
    """Route 1 under the ledge: a run stuck heading Up gains the ledge's words; the ROM path is ROM= in the box."""
    stuck = {"goal": "go to Viridian City", "status": "stuck", "steps": 3,
             "reason": "blocked 3x heading Up from 3-19-Route1 (14, 32)"}
    nav = SimpleNamespace(pf=SimpleNamespace(getAvailableLandmarks=lambda: ["Viridian City"], objectIndex={},
                                             connections={}),
                          goTo=lambda target, maxSteps: stuck, goTrain=lambda maxSteps: stuck,
                          _ramPos=lambda: (3, 19, 14, 32), client=SimpleNamespace(read_range=lambda _a, n: bytes(n)))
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


@pytest.mark.parametrize("said", ["Your Pokemon have all fainted. The game is ending the battle.",
                                  "Several turns of trying to walk in different directions have not moved you."])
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


def test_a_dialog_turn_forgets_the_ways_tried():
    """Up before a box and Left twice after it are one wall: observe's reset for a known box clears the ways tried too."""
    ai = player_ai.PlayerAI.__new__(player_ai.PlayerAI)
    ai.history, ai._lastRam, ai._immobileStreak = [], None, 0
    said = []
    for action, result in [("note here", 'wrote it down: "here"'), ("move up", BLOCKED.format("Up")), ("press a", None),
                           ("move left", BLOCKED.format("Left")), ("move left", BLOCKED.format("Left"))]:
        ai.history.append({"action": action, "result": result})
        if result is None:
            ai._standDownStuck(STATE)
            continue
        said.append(player_ai.PlayerAI._stuckOnDialog(ai, {**STATE, "in_battle": False}))
    assert said[-1] is False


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
