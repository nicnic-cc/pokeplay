"""The calculator models what the foe does besides damage: its sleep move, its charge moves, and the Elite Four in a row.

Live, on tests/states/safari_center_koga (a Venusaur raised to Lv90): deploy/test-box.sh run tests/test_foe_moves.py
"""

import sys
from pathlib import Path

from battle_ram import foeSeeded
from one_turn import loadState, newPlayer, play

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "harness/battle"))
import game
from damage_calc import GameData
from matchup import ELITE_CHAIN, Combatant, Roster, assess, assessChain, bestAttack, openerNow, projectToLevel

AWAKENING = ("AWAKENING", 0x20, 5)


def _lorelei():
    ai = newPlayer()
    loadState(ai, "safari_center_koga")
    party = game.state(ai.client, rom=ai.maps.rom)["party"]
    lead = [projectToLevel(party[0], 90)] + party[1:]
    return ai, lead, Roster.load(), GameData.load()


def _sweep(data, lead, team, **extra):
    return assess(data, lead[:1], team, healed=False, **extra)["sweepers"][0]


def test_a_foe_sleep_move_costs_hp_and_a_cure_in_the_bag_gives_some_back():
    ai, lead, roster, data = _lorelei()
    team = roster.team("lorelei")
    book = ai.moveBook
    assert book is not None
    plain = [{**mon, "moves": [m for m in mon["moves"] if (book.move(m["name"]) or {}).get("effect") != 1]}
             for mon in team]
    with_sleep = _sweep(data, lead, team, book=book)
    assert with_sleep["hpLeft"] < _sweep(data, lead, plain, book=book)["hpLeft"], with_sleep["log"]
    assert any("puts you to sleep" in line for line in with_sleep["log"]), with_sleep["log"]
    cured = _sweep(data, lead, team, book=book, cures=[AWAKENING])
    assert cured["hpLeft"] > with_sleep["hpLeft"], (cured["log"], with_sleep["log"])


def test_a_charge_move_deals_half_per_turn():
    ai, lead, roster, data = _lorelei()
    solar = {**lead[0], "moves": [{"name": "SOLARBEAM", "pp": 10}]}
    foe = Combatant.build(roster.team("lorelei")[0], healed=True)
    _, charged = bestAttack(data, Combatant.build(solar), foe, ai.moveBook)
    _, plain = bestAttack(data, Combatant.build(solar), foe)
    assert plain > 0 and charged == plain / 2


def test_the_elite_four_chain_gives_a_verdict_and_a_line_per_fight():
    ai, lead, roster, data = _lorelei()
    report = assessChain(data, lead, ELITE_CHAIN, roster, "bulbasaur", book=ai.moveBook, cures=[AWAKENING])
    assert report["verdict"] in ("ready", "risky", "not_ready") and len(report["log"]) == 5, report


def test_the_run_line_reads_only_members_the_player_has_met():
    """The 2026-11-15 line named Agatha's Gengar before she was met: the run stops before the first unmet member."""
    ai, lead, roster, _ = _lorelei()
    state = {**game.state(ai.client, rom=ai.maps.rom), "party": lead}
    met = set()
    ai.actions._metTrainers = lambda: met

    def species(trainers):
        return {str(mon["species"]).upper() for t in trainers for mon in roster.team(t, variant="bulbasaur")}

    for trainer, meet, names, rest in [
        ("lorelei", set(), [], 0),
        ("lorelei", {"bruno", "lance"}, ["LORELEI", "BRUNO"], 3),
        ("lorelei", {"bruno", "agatha"}, ["LORELEI", "BRUNO", "AGATHA"], 2),
        ("bruno", {"agatha"}, ["BRUNO", "AGATHA"], 2),
    ]:
        met.clear()
        met.update(meet)
        line = ai._chainLine(state, trainer)
        if not names:
            assert line == "", line
            continue
        assert " then ".join(f"Elite Four {n}" for n in names) in line and f"the {rest} fight(s)" in line, line
        assert ("as they are now" in line) == (trainer != "lorelei"), line
        unmet = species(ELITE_CHAIN[ELITE_CHAIN.index(trainer) + len(names):]) - species(n.lower() for n in names)
        assert not [s for s in unmet if s in line.upper()], line


def test_the_pick_plays_the_opener_plan_and_drops_an_opener_tried_twice():
    """Agatha's Gengar resists RAZOR LEAF, the old pick, while READINESS won the fight with sleep and seed first.

    Live, on tests/states/agatha_battle (the played run's Agatha fight, Gengar out). Whether a move lands is the game's
    roll, so each step checks the pick against what the game says happened."""
    ai = newPlayer()
    loadState(ai, "agatha_battle")
    battle = game.state(ai.client, rom=ai.maps.rom)["battle"]
    for youHp, foeHp, first in [(None, None, "SLEEP POWDER"), (10, None, None), (None, 1, None)]:
        # live: a Venusaur on 10 HP was told to sleep a foe one RAZOR LEAF from fainting, and fainted
        you, foe = dict(battle["player_active"]), dict(battle["enemy_active"])
        you["hp"], foe["hp"] = youHp or you["hp"], foeHp or foe["hp"]
        plan = openerNow(GameData.load(), Combatant.build(you), Combatant.build(foe), ai.moveBook)
        assert (plan[0] if plan else None) == first, (youHp, foeHp, plan)

    def pick() -> str:
        return ai.observe().recommendation.removeprefix("CALCULATOR'S PICK: ").split(" - ")[0].upper()

    assert pick() == "SLEEP POWDER"
    for _ in range(2):
        play(ai, ["use", "sleep", "powder"])
        if game.state(ai.client, rom=ai.maps.rom)["battle"]["enemy_active"].get("status") == "SLP":
            break
    assert pick() == "LEECH SEED"  # asleep, or two tries spent
    for _ in range(2):
        play(ai, ["use", "leech", "seed"])
        if foeSeeded(ai.client):
            break
    assert pick() != "LEECH SEED"  # seeded, or two tries spent
