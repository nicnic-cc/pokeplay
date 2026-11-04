"""PLACES exit lines say how often the player arrived in their part of the map during this objective.

Live, on tests/states (rocket_b2f_spins): B2F's two exits to B1F land in parts no walk joins. A round trip through
the south part counts on that line only, a Load keeps the count, and a new objective starts at zero.
deploy/test-box.sh run tests/test_exit_marks.py
"""

import player_ai
import pytest
from objectives import Memory
from observation import NOT_BEEN, takenMark
from one_turn import loadState, play

SOUTH, NORTH = "Rocket Hideout B 1F, south part", "Rocket Hideout B 1F, north part"


def _marks(obs) -> dict:
    """{name: what the line says after its map} for every exit line."""
    marks = {}
    for line in obs._places(100).splitlines():
        if f"[{player_ai.EXIT_CATEGORY}" in line:
            name = line.split("  [")[0].split("steps  ")[1]
            marks[name] = line.split("] on ")[1].partition(" ")[2].strip()
    return marks


def _roundTrip(ai):
    """B2F -> B1F's south part -> back to B2F by whichever exit is nearest."""
    assert "arrived" in play(ai, ["goto", *SOUTH.split()])
    back = min((e for e in ai.observe().destinations
                if e["category"] == player_ai.EXIT_CATEGORY and e["name"].startswith("Rocket Hideout B 2F")),
               key=lambda e: e["steps"])
    assert "arrived" in play(ai, ["goto", *back["name"].split()])


@pytest.fixture(scope="module")
def played(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("exit_marks")
    cfg = player_ai.Config()
    cfg.memoriesPath, cfg.logPath, cfg.screenshotPath = tmp / "m.json", tmp / "run.jsonl", tmp / "s.png"
    ai = player_ai.PlayerAI(cfg)
    loadState(ai, "rocket_b2f_spins")
    first = _marks(ai.observe())
    _roundTrip(ai)
    once = _marks(ai.observe())
    _roundTrip(ai)
    return ai, first, once


def test_each_part_counts_its_own_arrivals(played):
    ai, first, once = played
    assert first[SOUTH].strip() == NOT_BEEN.strip()  # a map not been to says that, not "not taken yet"
    assert once[SOUTH] == takenMark(1).strip()
    assert once[NORTH] == takenMark(0).strip()  # B1F has been stood on, and its north part never walked onto
    assert _marks(ai.observe())[SOUTH] == takenMark(2).strip()
    assert _marks(ai.observe())[NORTH] == takenMark(0).strip()


def test_the_count_is_kept_across_a_load_and_a_restart(played):
    ai, *_ = played
    loadState(ai, "rocket_b2f_spins")
    ai.nav.loaded()  # as Runner.loaded does
    assert _marks(ai.observe())[SOUTH] == takenMark(2).strip()  # the Load's own first fix is no arrival
    key = player_ai.mapKey("1-42-RocketHideout_B1F")
    assert sum(Memory.load(ai.cfg.memoriesPath).arrivals(key).values()) == 2


def test_a_new_objective_starts_at_zero(played):
    ai, *_ = played
    ai.memory.complete(ai.book.current(ai.memory), ai.turn)
    assert _marks(ai.observe())[SOUTH] == takenMark(0).strip()


@pytest.mark.noemu
def test_a_review_is_due_after_forty_turns_without_a_new_map_and_then_once_per_window(tmp_path):
    memory = Memory.load(tmp_path / "memories.json")
    memory.data |= {"objective_id": "beat-x", "objective_started_turn": 100}
    memory.arrive([("1-57-SilphCo_11F", (7, 2))], turn=110)
    assert memory.reviewDue(149, 40) == 0
    assert memory.reviewDue(150, 40) == 40
    assert memory.reviewDue(151, 40) == 0, "asked once, not every turn after"
    memory.arrive([("1-57-SilphCo_11F", (8, 2))], turn=160)  # a tile on a map already entered is no progress
    assert memory.reviewDue(190, 40) == 40
    memory.arrive([("1-56-SilphCo_10F", (6, 2))], turn=200)
    assert memory.reviewDue(239, 40) == 0 and memory.reviewDue(240, 40) == 40
    assert memory.reviewDue(999, 0) == 0
