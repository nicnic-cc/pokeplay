"""press in battle: a direction on the action and move menus says where the cursor landed, or that it is already at that edge, without the menu wait; an A through a party wipe reads as the battle moving on and the A that ends it says so, one on the black screen after it reaches the nurse, and the harness presses through her words to the heal. A trainer's "sent out" message is quoted without its pause code. A move's result names the foe's move, which moves on by itself while the model thinks.
On the open map, a press nothing answers names the button pressed, in its result and the next report, and a direction that only turns the player says it turned.
A menu over a fainted foe is not told "press A", the send-out menu names who can fight and gives no pick, B on the last page ends the battle as A does, and `yes` to a trainer's "change POKéMON?" does not quote the question back.
A trainer battle counts the trainer's Pokemon still able to fight, and a trainer's foe fainting says another is coming.
The A that starts a trainer battle returns once its first page is up, and a move picked straight after is used, not refused.
The harness presses A through pages that only wait for A and quotes them: a KO's EXP and level-up (its stats window
too), a trainer's "about to use" but never its question, the pages a command starts on, and the last page with no A
landing on the map after it (taps counted). A trainer's challenge box on the map is pressed through to "What will",
from a press or a walk into its sight. The nurse's box is pressed through to its end, YES answered, after any
command and after a blackout. No other box is pressed. Her heal is remembered as the last nurse heal, and a hurt
party's HEALING names it and the town a blackout sends you to.

Live, on tests/states/battle_action_menu and battle_move_menu (Mt Moon, cursors on FIGHT and TACKLE), party_wiped, greg_intro_box, miguel_intro_box (a trainer's challenge box) and
route3 (nothing ahead), vermilion_city_gym (a trash can's box up, facing that can above, another can below), greg_what_will (its "What will NOODLE do?", the foe moves second; a TACKLE crit faints it first, so the test uses LEECH SEED),
grunt_route5_start, grunt_change_question and grunt_party_menu (the Route 5 Grunt's battle, its Machop fainted, the question, then the party menu YES opens),
grunt_before_ko (the Grunt's Machop one hit from fainting), battle_before_level_up and battle_struggle_ko (a Mt Moon Zubat
one Struggle from fainting, a level-up after; then on "NOODLE used STRUGGLE!"), wild_zubat_fainted, battle_use_next_yesno,
route3_south_ledge (below Route 3's ledges, Greg on the way to Mt Moon), vermilion_gym_cans, nurse_welcome, nurse_yesno,
pewter, greg_defeated (on "Player defeated BUG CATCHER GREG!"):
deploy/test-box.sh run tests/test_battle_press.py
"""

import re

import pytest
from one_turn import gametime, loadState, newPlayer, play, player_ai, report


def _frame(ai) -> int:
    frame = gametime.frame(ai.client)
    assert frame is not None, "no frame count from the emulator"
    return frame


@pytest.mark.parametrize("state, button, landed", [
    ("battle_action_menu", "right", "BAG"),
    ("battle_move_menu", "down", "LEECH SEED"),
])
def test_cursor_move_is_reported_at_once(state, button, landed):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    start = _frame(ai)
    result = ai._perform("press", [button], obs)
    took = _frame(ai) - start
    assert f"cursor is on {landed}" in result
    assert took < gametime.FPS, f"{took} frames: {result}"


@pytest.mark.parametrize("state, button, still", [
    ("battle_action_menu", "left", "FIGHT"),
    ("battle_move_menu", "up", "TACKLE"),
])
def test_press_at_menu_edge_says_so_at_once(state, button, still):
    ai = newPlayer()
    loadState(ai, state)
    obs = ai.observe()
    ai.actions.observation = obs
    start = _frame(ai)
    result = ai._perform("press", [button], obs)
    took = _frame(ai) - start
    assert f"still on {still}" in result
    assert took < gametime.FPS, f"{took} frames: {result}"


def test_a_on_fight_says_the_move_menu_opened():
    """The move menu's type pane draws through the battle text buffer: an A on FIGHT was quoted as the battle moving on."""
    ai = newPlayer()
    loadState(ai, "battle_action_menu")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("press", ["a"], obs)
    assert "TYPE/" not in result and "moved on" not in result, result
    assert "move menu is open" in result and "cursor is on TACKLE" in result, result


def test_blackout_presses_report_the_battle_moving_on():
    """A party wipe's messages land after the tap: each A must read as progress, not three alike (the repeat alert)."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    results = []
    for _ in range(8):
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", ["a"], obs))
        if not ai.client.game_state().get("in_battle"):
            break
    assert "battle moved on" in results[0], results
    assert "battle is over" in results[-1], results
    assert not any(results[i] == results[i - 1] == results[i - 2] for i in range(2, len(results))), results


def test_blackout_presses_quote_the_page_on_screen():
    """The last message's three pages sit in one buffer: each A quotes the page it turned to, not the whole buffer."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("press", ["a"], obs)
    quotes = re.findall(r'"([^"]*)"', result)
    assert any("panicked" in q and "whited" not in q for q in quotes), result
    assert any(q.startswith("..") and "panicked" not in q and "whited" not in q for q in quotes), result
    assert any(q.endswith("whited out!") for q in quotes), result


def _countTaps(ai) -> list:
    """Every button the client sends from now on."""
    taps, tap = [], ai.client.tap
    ai.client.tap = lambda button, *args, **kw: (taps.append(button), tap(button, *args, **kw))[1]
    return taps


def test_the_last_battle_page_is_pressed_but_no_a_lands_on_the_map():
    """The last page's A fades the battle out while every reader still says "same page, waits for A": one A more then
    lands on the map, where it can skip a trainer's words or talk to someone."""
    ai = newPlayer()
    loadState(ai, "wild_zubat_fainted")
    taps = _countTaps(ai)
    result = play(ai, ["a"])
    assert len(taps) == 2, (taps, result)
    assert '"NOODLE gained 77 EXP. Points!"' in result and "battle is over" in result, result

    loadState(ai, "party_wiped")
    taps = _countTaps(ai)
    result = play(ai, ["a"])
    assert len(taps) == 5, (taps, result)
    for said in ("is out of usable POKéMON!", "panicked and lost $", '"... ... ... ...', "whited out!"):
        assert said in result, result
    gametime.sleep(ai.client, 1.5)  # run.py --delay
    assert ai.client.peek(0x03000EB1, 1)[0] == 0, result  # dialog.FIELD_BOX: the nurse's box is not up
    assert player_ai.offmap.scurryState(ai.client) is not None or ai.client.screen().get("callback2") == player_ai.offmap.WHITEOUT_CB2


def test_a_level_up_is_pressed_through_its_stats_window():
    """The stats window keeps the "grew to" page on screen for two more As."""
    ai = newPlayer()
    loadState(ai, "battle_before_level_up")
    result = play(ai, ["use", "razor", "leaf"])
    for said in ("fainted!", '"NOODLE gained 84 EXP. Points!"', '"NOODLE grew to LV. 27!"'):
        assert said in result, result
    assert "battle is over" in result or report(ai).count("What will") > 0, result


def test_a_trainers_question_is_never_pressed():
    """The A on "is about to use" shows "Will X change POKéMON?" at once: one more A there answers YES."""
    ai = newPlayer()
    loadState(ai, "grunt_before_ko")
    for _ in range(3):  # Razor Leaf can miss
        result = play(ai, ["use", "razor", "leaf"])
        if "fainted" in result:
            break
    assert "EXP. Points!" in result and '"TEAM ROCKET GRUNT is about to use DROWZEE."' in result, result
    assert player_ai.battleChoice(ai.client)["open"], result
    assert player_ai.battleMenu(ai.client.screen().get("callback2")) == "", result  # no party menu
    assert "change POKéMON?" in report(ai)


def test_a_watch_leaves_use_next_open():
    ai = newPlayer()
    loadState(ai, "battle_use_next_yesno")
    obs = ai.observe()
    ai.actions.observation = obs
    taps = _countTaps(ai)
    ai.actions._watchBattle("", "", fought=True)
    assert not taps and player_ai.battleChoice(ai.client)["open"]


def test_a_command_mid_chain_presses_the_pages_first():
    """_requireActionMenu pressed at most 4 times, and a level-up's chain is longer: the command was refused."""
    ai = newPlayer()
    loadState(ai, "battle_struggle_ko")
    result = play(ai, ["use", "razor", "leaf"])
    assert "still showing a message" not in result, result
    assert "EXP. Points!" in result, result


def test_the_a_that_ends_the_battle_says_so():
    """The A on "whited out!" starts a fade with the battle flag still set for ~1.9 s: not one more page."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    results = []
    for _ in range(8):
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", ["a"], obs))
        gametime.sleep(ai.client, 2.5)
        if not ai.client.game_state().get("in_battle"):
            break
    assert "battle is over" in results[-1], results


def test_sent_out_is_quoted_without_its_pause():
    """"sent out WEEDLE!" ends in a PAUSE whose argument byte was quoted as a stray "?"."""
    ai = newPlayer()
    loadState(ai, "greg_intro_box")
    results = []
    for _ in range(5):  # the box's text, the battle intro, then sent out: how many As depends on the print
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", ["a"], obs))
        if "sent out" in results[-1]:
            break
    assert '"BUG CATCHER GREG sent out WEEDLE!"' in results[-1], results


def test_use_names_the_foes_move():
    """The foe's move prints and moves on by itself after the command returns: the next report is already "What will"."""
    ai = newPlayer()
    loadState(ai, "greg_what_will")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("use", ["leech", "seed"], obs)
    assert "Foe WEEDLE used" in result, result


@pytest.mark.parametrize("delay", [0.0, 2.0])  # still black before the warp; the text half printed
def test_a_on_the_scurried_screen_opens_the_nurse(delay):
    """The black "scurried to a POKéMON CENTER" text drops every A until it has printed; the press waits that out, and
    its A opens the nurse's first line."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    for _ in range(10):
        if not ai.client.game_state().get("in_battle"):
            break
        ai.client.tap("A")
        gametime.sleep(ai.client, 1.5)
    gametime.sleep(ai.client, delay)
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("press", ["a"], obs)
    assert "nothing responded" not in result, result
    assert "First, you should restore" in result, result


def test_the_nurse_after_a_blackout_heals_then_lets_go():
    """The A that reaches her after a blackout waits out the heal under her unchanged first line and closes her box."""
    ai = newPlayer()
    loadState(ai, "party_wiped")
    results = []
    for _ in range(12):
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", ["a"], obs))
        if "First, you should restore" in results[-1] or len(results) > 9:
            break
    assert "healed to perfect health" in results[-1] and "her box is gone" in results[-1], results[-3:]
    party = ai.client.game_state()["party"]
    assert all(p["hp"] == p["max_hp"] for p in party), party


def test_no_fight_or_catch_advice_after_the_foe_faints():
    """A fainted foe leaves only text: no calculator's pick, and a hunted one is reported lost, not to be caught."""
    ai = newPlayer()
    loadState(ai, "wild_zubat_fainted")
    report = ai.observe().render(ai.cfg, ai.history)
    assert "The foe has fainted" in report and "CALCULATOR'S PICK" not in report, report
    ai.pursuit = player_ai.Pursuit(verb="catch", target="zubat")
    report = ai.observe().render(ai.cfg, ai.history)
    assert "CATCH IT" not in report and "HAS FAINTED" in report, report


def test_a_live_foe_still_gets_the_pick():
    ai = newPlayer()
    loadState(ai, "battle_action_menu")
    report = ai.observe().render(ai.cfg, ai.history)
    assert "CALCULATOR'S PICK" in report and "The foe has fainted" not in report, report


@pytest.mark.parametrize("target, status, kept", [
    ("Route 17", "no_route", False),
    ("Route 9", "no_route", True),
    ("", "", True),
])
def test_a_refused_goto_drops_only_its_own_pursuit(target, status, kept):
    """A walk that can no longer go leaves no reminder to retry it, and a hunt survives a goto refused for elsewhere."""
    ai = newPlayer()
    ai.pursuit = player_ai.Pursuit(verb="goto", target="Route 17")
    ai.actions.lastTarget, ai.actions.lastStatus = target, status
    ai._setPursuit("goto", (target or "Rout 17").split(), "that didn't work: refused", {})
    assert (ai.pursuit is not None) == kept


@pytest.mark.parametrize("state, table, pick", [
    ("wild_zubat_fainted", False, False),
    ("battle_action_menu", True, True),
    ("battle_send_out", True, False),
])
def test_the_damage_table_is_only_shown_against_a_live_foe(state, table, pick):
    """The send-out menu names who can fight (NOODLE the Zubat fainted, IVYSAUR alive) and gives no pick."""
    ai = newPlayer()
    loadState(ai, state)
    report = ai.observe().render(ai.cfg, ai.history)
    assert "FOE " in report, report
    assert ("% OF HP" in report) is table, report
    assert ("CALCULATOR'S PICK" in report) is pick, report
    if state == "battle_send_out":
        assert re.search(r"Able to fight: \S+ \(IVYSAUR\) \d+/\d+\.", report), report


@pytest.mark.parametrize("button", ["a", "b"])
def test_nothing_responded_names_the_button_pressed(button):
    """On the open map with nothing ahead, the press result and the next report's "no text box" block name that button."""
    ai = newPlayer()
    loadState(ai, "route3")
    result = play(ai, [button])
    text = report(ai)
    other = "A" if button == "b" else "B"
    assert "nothing responded" in result, result
    assert f"Pressing {button.upper()} again" in result and f"Pressing {other} again" not in result, result
    assert f"You pressed {button.upper()} and" in text and f"Pressing {other} again" not in text, text
    assert ("talk to" in result) == (button == "a"), result


def test_a_direction_that_only_turns_says_it_turned():
    """Vermilion Gym between the cans: down turns to face the can below, and down again is the press nothing answers."""
    ai = newPlayer()
    loadState(ai, "vermilion_city_gym")
    play(ai, ["b"])
    turned, again = play(ai, ["down"]), play(ai, ["down"])
    assert player_ai.TURNED + "down" in turned and "nothing responded" not in turned, turned
    assert "nothing responded" in again, again
    assert "a text box is up" in play(ai, ["a"])


def test_a_menu_over_a_fainted_foe_is_not_told_to_press_a():
    """The party menu YES opens over "Will X change POKéMON?" keeps the fainted foe at 0 HP: "Press A" there looped the model."""
    ai = newPlayer()
    loadState(ai, "grunt_party_menu")
    text = report(ai)
    assert "party menu is open" in text, text
    assert "The foe has fainted" not in text, text


def test_yes_does_not_quote_the_question_it_answered():
    """The question stays in the battle text buffer under the party menu YES opens."""
    ai = newPlayer()
    loadState(ai, "grunt_change_question")
    obs = ai.observe()
    ai.actions.observation = obs
    result = ai._perform("yes", [], obs)
    assert "answered YES" in result and "change" not in result, result


def test_the_change_question_says_who_comes_next_and_what_each_answer_does():
    """The trainer's "Will X change POKéMON?" read as the foe-fainted text: the model pressed A into YES and the list."""
    ai = newPlayer()
    loadState(ai, "grunt_change_question")
    text = report(ai)
    assert "about to send out DROWZEE" in text, text
    assert "`no` keeps NOODLE (VENUSAUR) in" in text and "`switch <name>`" in text, text
    assert "The foe has fainted" not in text and "Press A to move it on" not in text, text
    assert "switch <pokemon>" in text, text  # offered in the command list


def test_the_list_yes_opens_says_who_it_is_choosing_for():
    ai = newPlayer()
    loadState(ai, "grunt_party_menu")
    text = report(ai)
    assert "choosing who faces DROWZEE" in text and "B keeps NOODLE (VENUSAUR) in" in text, text


def test_a_pokemons_menu_on_the_battle_party_list_is_named():
    """An A on the list opens that Pokemon's SHIFT / SUMMARY menu, and the report read it as the list: one B looked lost."""
    ai = newPlayer()
    loadState(ai, "grunt_party_menu")  # saved with the first Pokemon's menu open
    assert "[SHIFT] / SUMMARY / CANCEL" in report(ai)
    back = play(ai, ["b"])
    assert "party menu is open" in back and "SHIFT" not in back, back
    assert "SHIFT" not in report(ai)
    opened = play(ai, ["a"])
    assert "[SHIFT] / SUMMARY / CANCEL" in opened and "B goes back to the party list" in opened, opened
    text = report(ai)
    assert "[SHIFT] / SUMMARY / CANCEL" in text and "B goes back to the party list" in text, text


@pytest.mark.parametrize("button", ["a", "b"])
def test_either_button_on_the_last_page_ends_the_battle(button):
    """B moves battle text like A: on the EXP page it starts the fade, which read as the same page said again."""
    ai = newPlayer()
    loadState(ai, "wild_zubat_fainted")
    results = []
    for pressed in (button,):
        obs = ai.observe()
        ai.actions.observation = obs
        results.append(ai._perform("press", [pressed], obs))
    assert "battle is over" in results[-1] and "same thing" not in results[-1], results


def test_a_trainer_battle_says_how_many_foes_are_left():
    """The rival's first faint read as the battle's end: the report now counts the trainer's Pokemon, as the game's balls do."""
    ai = newPlayer()
    loadState(ai, "grunt_change_question")
    text = report(ai)
    assert "TRAINER BATTLE: the trainer has 2 Pokemon, 1 still able to fight" in text, text
    ai = newPlayer()
    loadState(ai, "wild_zubat_fainted")
    text = report(ai)
    assert "TRAINER BATTLE" not in text and "back on the map" in text, text


def test_a_trainer_foe_fainting_says_another_is_coming():
    ai = newPlayer()
    loadState(ai, "grunt_route5_start")
    for _ in range(12):
        obs = ai.observe()
        if obs.foeFainted or player_ai.battleChoice(ai.client)["open"]:
            break
        play(ai, ["press", "a"] if obs.battleMessage else ["use", "razor", "leaf"])
    text = report(ai)
    assert "about to send out DROWZEE" in text and "back on the map" not in text, text


@pytest.mark.parametrize("state", ["greg_intro_box", "miguel_intro_box"])
def test_a_trainer_battle_waits_for_its_intro_before_the_report(state):
    """The A that starts a trainer battle returned while the battle still faded in: the report was built with no page,
    the last battle's foe read as fainted, and a `use` straight after was refused as "still showing a message"."""
    ai = newPlayer()
    loadState(ai, state)
    for _ in range(4):  # Miguel's challenge has more pages than Greg's
        result = play(ai, ["a"])
        if "a battle started" in result:
            break
    assert "a battle started" in result and "would like to battle!" in result, result
    obs = ai.observe()
    assert not obs.foeFainted, obs.render(ai.cfg, ai.history)
    result = play(ai, ["use", "leech", "seed"])
    assert "didn't work" not in result and "used LEECH SEED" in result, result


@pytest.mark.parametrize("state, sentOut", [
    ("greg_intro_box", "BUG CATCHER GREG sent out WEEDLE!"),
    ("vermilion_gym_surge_reached", "LEADER LT. SURGE sent out VOLTORB!"),  # famechecker before trainerbattle
    ("bruno_intro_box", "ELITE FOUR BRUNO sent out ONIX!"),  # a msgbox, then trainerbattle_no_intro
])
def test_a_challenge_box_is_pressed_through_to_what_will(state, sentOut):
    """A trainer's challenge always ends in a battle: one A reads it and the battle's pages, and a move is next."""
    ai = newPlayer()
    loadState(ai, state)
    result = play(ai, ["a"])
    assert "a battle started" in result and f'"{sentOut}"' in result, result
    assert player_ai.battleText(ai.client).startswith("What will"), result
    if state == "greg_intro_box":
        result = play(ai, ["use", "leech", "seed"])
        assert "didn't work" not in result and "used LEECH SEED" in result, result


@pytest.mark.parametrize("state, command", [
    ("nurse_welcome", ["wait", "0.1"]),
    ("nurse_yesno", ["wait", "0.1"]),
    ("pewter", ["heal", "now"]),  # `heal` ran out of A presses before her last two pages
])
def test_the_nurses_box_is_pressed_through(state, command):
    """The model spent a turn of `press a` on each of her pages: after any command her box is gone, YES answered."""
    ai = newPlayer()
    loadState(ai, state)
    result = play(ai, command)
    assert not player_ai.dialog.Conversation.fieldByte(ai.client), result
    assert "restored your POKéMON" in result and '"We hope to see you again!"' in result, result


def test_healing_names_the_respawn_and_the_last_nurse_heal():
    """pewter: a hurt party's HEALING says where a blackout sends you. Her heal raises the game's count, so it is
    remembered as the last, and a party she has healed gets neither line."""
    ai = newPlayer()
    loadState(ai, "pewter")
    obs = ai.observe()
    obs.healReasons = ["BULBY has fainted"]  # the saved party is healthy: its HEALING would say nothing is needed
    assert "A blackout sends you to the Pokemon Center in Pewter City." in obs.render(ai.cfg, ai.history)
    play(ai, ["heal", "now"])
    ai.turn += 1  # the next turn's report, as step counts it
    obs = ai.observe()
    assert obs.lastHeal and obs.lastHeal["turn"] == ai.turn - 1, obs.lastHeal
    assert obs.lastHeal["map"].endswith("PewterCity_PokemonCenter_1F"), obs.lastHeal
    assert "Last nurse heal" not in obs.render(ai.cfg, ai.history)


def test_a_walk_into_a_trainers_sight_ends_in_the_battle():
    """route3_south_ledge: the way to Mt Moon passes Bug Catcher Greg, who sees two tiles below him."""
    ai = newPlayer()
    loadState(ai, "route3_south_ledge")
    result = play(ai, ["goto", "Mt", "Moon"])
    assert '"Are you a TRAINER? Let\'s get with it right away!"' in result and "a battle started" in result, result
    assert player_ai.battleText(ai.client).startswith("What will"), result


@pytest.mark.parametrize("state, command, model", [
    ("vermilion_gym_cans", ["a"], 1),  # the A opens the can's box
    ("miguel_intro_box", ["wait", "0.1"], 0),
])
def test_other_boxes_are_left_to_the_model(state, command, model):
    """A trash can (the last talked id is a beaten trainer's) and a story battle's challenge
    (Miguel's script is no trainerbattle): no A from the harness past the model's own."""
    ai = newPlayer()
    loadState(ai, state)
    taps = _countTaps(ai)
    result = play(ai, command)
    assert len(taps) == model, (taps, result)
    assert player_ai.dialog.Conversation.fieldByte(ai.client), result


def test_a_trainers_defeat_line_is_pressed_through():
    """The defeat line waits for A with a wait code and no page break: the watch read it as moving on by itself, sat
    out its 20 s, and left it to the model."""
    ai = newPlayer()
    loadState(ai, "greg_defeated")
    start = _frame(ai)
    result = play(ai, ["a"])
    assert '"If I had new POKéMON, I would\'ve won!"' in result and "got $108 for winning!" in result, result
    assert "battle is over" in result, result
    assert _frame(ai) - start < 15 * gametime.FPS, result

