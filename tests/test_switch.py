"""switch in battle: two party members with the same nickname are told apart by the species the report prints beside it, and the Pokemon already out is refused by name. switch, use and bag back out of a move menu, bag or party menu left open over the battle, and press A through a message left up, but never through a question: a battle's YES/NO gives the model `yes` and `no`, and other commands are refused. A switch that missed quotes only a battle message, never the move menu's type pane.

switch also sends out from the party menu a faint opens, which B does not close, and takes a trainer's offer to change
Pokemon before its next one comes out, from the question (answering YES) or from the list YES opened; `no` keeps the one out in.

Live, on tests/states/battle_two_noodles (Mt Moon, NOODLE the Ivysaur out against a Paras, NOODLE the Zubat in slot 2),
and grunt_change_question and grunt_party_menu (Route 5 Grunt's Machop fainted, Drowzee next, NOODLE the Venusaur out; the
list with an A already pressed on it, so NOODLE's SHIFT / SUMMARY menu is open):
deploy/test-box.sh run tests/test_switch.py
"""

import game
import pytest
from one_turn import gametime, loadState, newPlayer, player_ai


def _active(ai) -> str:
    return ((ai.observe().state.get("battle") or {}).get("player_active") or {}).get("species", "")


@pytest.mark.parametrize("name", ["NOODLE (ZUBAT)", "noodle zubat", "zubat"])
def test_same_nickname_switches_to_the_named_species(name):
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", name.split(), obs)
    assert "party slot 2" in result, result
    assert "NOODLE (ZUBAT) (party slot 2) is out now" in result, result
    expired = gametime.deadline(ai.client, 20)  # the send-out animation
    while not expired():
        if _active(ai).upper() == "ZUBAT":
            break
        gametime.sleep(ai.client, 0.5)
    assert _active(ai).upper() == "ZUBAT"


def test_switching_back_finds_the_first_one_where_the_menu_moved_it():
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    for name, species in (("zubat", "ZUBAT"), ("ivysaur", "IVYSAUR")):
        result = ""
        expired = gametime.deadline(ai.client, 20)  # the previous switch's turn plays out first
        while not expired():
            obs = ai.observe()
            ai.actions.observation = obs
            result = ai._perform("switch", [name], obs)
            if "is out now" in result:
                break
            gametime.sleep(ai.client, 0.5)
        expired = gametime.deadline(ai.client, 20)
        while not expired():
            if _active(ai).upper() == species:
                break
            gametime.sleep(ai.client, 0.5)
        assert _active(ai).upper() == species, result
        assert f"({species}) (party slot" in result, result


def test_the_one_already_out_is_refused():
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "already out" in result, result


def test_a_switch_that_missed_never_quotes_the_move_menu():
    """The move menu's type pane draws through the battle text buffer: a missed switch quoted "TYPE/?????GRASS"."""
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    ai.actions._chooseAction(player_ai.ACTION_FIGHT)
    gametime.sleep(ai.client, player_ai.BAG_FADE)
    assert player_ai.battleText(ai.client).startswith("TYPE/")
    result = ai.actions._switchMissed("NOODLE")
    assert "TYPE/" not in result, result


def _balls(ai) -> int:
    bag = ai.observe().state.get("bag") or {}
    return sum(int(e.get("quantity") or 0) for pocket in bag.values() if isinstance(pocket, list)
               for e in pocket if "BALL" in str(e.get("name", "")).upper())


def _pp(ai, move: str) -> int:
    active = (ai.observe().state.get("battle") or {}).get("player_active") or {}
    return next(m["pp"] for m in active.get("moves") or [] if m["name"].upper() == move)


@pytest.mark.parametrize("menu", [player_ai.ACTION_FIGHT, player_ai.ACTION_BAG, player_ai.ACTION_POKEMON],
                         ids=["move menu", "bag", "party menu"])
@pytest.mark.parametrize("command, landed", [
    ("switch zubat", lambda ai, before: _active(ai).upper() == "ZUBAT"),
    ("use sleep powder", lambda ai, before: _pp(ai, "SLEEP POWDER") < before["pp"]),
    ("bag poke ball", lambda ai, before: _balls(ai) < before["balls"]),
], ids=["switch", "use", "bag"])
def test_a_command_backs_out_of_a_menu_left_open(menu, command, landed):
    ai = newPlayer()
    loadState(ai, "battle_two_noodles")
    ai.actions._chooseAction(menu)
    gametime.sleep(ai.client, player_ai.BAG_FADE)
    before = {"pp": _pp(ai, "SLEEP POWDER"), "balls": _balls(ai)}
    obs = ai.observe()
    ai.actions.observation = obs
    verb, *words = command.split()
    result = ai._perform(verb, words, obs)
    expired = gametime.deadline(ai.client, 20)  # the send-out, the move or the throw plays out
    while not expired():
        if landed(ai, before):
            break
        gametime.sleep(ai.client, 0.5)
    assert landed(ai, before), result


def test_switch_sends_out_from_the_menu_a_faint_opens():
    # tests/states/battle_send_out: NOODLE the Zubat fainted, YES to "Use next POKéMON?", the party menu up; B does nothing there
    ai = newPlayer()
    loadState(ai, "battle_send_out")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "NOODLE (IVYSAUR) (party slot 1) is out now" in result, result


def test_switch_sends_out_past_a_pokemons_own_menu():
    # tests/states/battle_send_out_shift_menu: battle_send_out with one A pressed, so a Pokemon's SEND OUT / SUMMARY menu is open
    ai = newPlayer()
    loadState(ai, "battle_send_out_shift_menu")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["ivysaur"], obs)
    assert "NOODLE (IVYSAUR) (party slot 1) is out now" in result, result


def test_a_command_presses_a_through_a_message_left_up():
    # tests/states/mtmoon_1f_2026: "Wild GEODUDE appeared!" waits for A; the model sent its command 3-4 times before pressing A
    ai = newPlayer()
    loadState(ai, "mtmoon_1f_2026")
    before = _pp(ai, "SLEEP POWDER")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("use", ["sleep", "powder"], obs)
    expired = gametime.deadline(ai.client, 20)  # the move plays out
    while not expired():
        if _pp(ai, "SLEEP POWDER") < before:
            break
        gametime.sleep(ai.client, 0.5)
    assert _pp(ai, "SLEEP POWDER") < before, result


def test_a_command_leaves_a_question_unanswered():
    # tests/states/battle_use_next_yesno: NOODLE the Zubat fainted, "Use next POKéMON?" waits on YES/NO; an A would answer YES
    ai = newPlayer()
    loadState(ai, "battle_use_next_yesno")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("use", ["supersonic"], obs)
    assert "yes/no question" in result, result
    assert player_ai.battleMenu(game.screen(ai.client).get("callback2")) == ""
    assert player_ai.battlePages(ai.client) == (["Use next POKéMON?"], 0)


def test_the_use_next_question_is_a_choice():
    # tests/states/battle_use_next_yesno: "Use next POKéMON?" waits on YES/NO, so the model gets `yes` and `no`
    ai = newPlayer()
    loadState(ai, "battle_use_next_yesno")
    obs = ai.observe()
    assert obs.choiceOpen and obs.choiceCursor == "yes", (obs.choiceOpen, obs.choiceCursor)


def _foe(ai) -> str:
    return ((ai.observe().state.get("battle") or {}).get("enemy_active") or {}).get("species", "")


@pytest.mark.parametrize("state", ["grunt_change_question", "grunt_party_menu"])
def test_switch_takes_the_trainers_change_offer(state):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("switch", ["zubat"], obs)
    assert "(ZUBAT) (party slot 2) is out now" in result, result


def test_no_to_the_change_offer_keeps_the_one_out():
    ai = newPlayer()
    loadState(ai, "grunt_change_question")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("no", [], obs)
    expired = gametime.deadline(ai.client, 20)  # the next foe's send-out
    while not expired():
        if _foe(ai).upper() == "DROWZEE":
            break
        gametime.sleep(ai.client, 0.5)
    assert _foe(ai).upper() == "DROWZEE", result
    assert _active(ai).upper() == "VENUSAUR", result
