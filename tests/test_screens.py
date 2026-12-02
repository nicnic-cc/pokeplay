"""The real harness on real save states: what the model may do on each kind of screen, save/load itself, and the Pokedex.

Runs against a test box's emulator: deploy/test-box.sh run tests
"""

import dataclasses
import shutil
import socket
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
import game
import gametime
import menus
import naming_screen
import numpy as np
import offmap
import player_ai
import rommaps
from live_calc import to_pokemon
from mgba_client import GEN3_DECODE, MGBAClient
from objectives import Context, isSatisfied

STATES = Path(__file__).parent / "states"
BOX_STATES = Path("/data/states")
WALKING = {"move", "goto", "heal", "train", "catch", "collect"}


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


def load(name: str):
    """Copy a test state where savestate.lua looks, load it, and let a few frames draw."""
    if not (STATES / f"{name}.ss0").exists():
        pytest.skip(f"no tests/states/{name}.ss0: tests/make_states.py remakes only the intro states, restore the rest from backup")
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    with MGBAClient() as client:
        gametime.sleep(client, 0.5)


@pytest.fixture(scope="module")
def ai(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("harness")
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp / "memories.json"
    cfg.screenshotPath = tmp / "screenshot.png"
    return player_ai.PlayerAI(cfg)


@pytest.fixture(autouse=True)
def loaded(ai):
    """Each test loads its own state into the one PlayerAI: the walk before it was in another game."""
    ai.nav.loaded()


def test_intro_offers_no_walking(ai):
    load("intro_oak")
    obs = ai.observe()
    assert not WALKING & obs.legalVerbs()
    assert obs.fix is None and not obs.destinations
    assert obs.objectiveText == ""


def test_intro_keyboard_names_a_person_and_name_types_it(ai):
    load("intro_naming")
    obs = ai.observe()
    assert obs.context == "naming"
    assert offmap.namingBlock(obs.state, obs.namingSoFar), "intro keyboard should get the person-name block"
    ai.actions.observation = obs
    result = ai.actions.execute("name", ["red"])
    assert "confirmed" in result, result
    assert not naming_screen.isOpen(game.screen(ai.client))


def test_rival_keyboard_refuses_the_name_the_player_took(ai):
    """The model once named the player and the rival both TOAST: the second keyboard takes a new name."""
    load("intro_naming")
    ai.actions.observation = ai.observe()
    assert "confirmed" in ai.actions.execute("name", ["toast"])
    load("intro_naming")
    ai.actions.observation = ai.observe()
    with pytest.raises(player_ai.ActionError, match="TOAST"):
        ai.actions.execute("name", ["Toast"])


def test_nickname_keyboard_refuses_a_name_the_party_holds(ai):
    """The model once named a ZUBAT NOODLE beside its IVYSAUR NOODLE: the keyboard hides the party."""
    load("route3")
    obs = ai.observe()
    given = [p["nickname"] for p in obs.state["party"] if p["nickname"] != p["species"]]
    assert given, obs.state["party"]
    obs.namingOpen = True  # no saved state has the nickname keyboard up; the refusal comes before any typing
    ai.actions.observation = obs
    with pytest.raises(player_ai.ActionError, match=given[0]):
        ai.actions.execute("name", [given[0].lower()])


@pytest.mark.parametrize("state, held", [("pc_boxed", "NOODLE"),  # a ZUBAT named NOODLE in box 1
                                         ("route3", "AAAAAAA"),  # the player's name, and the rival's
                                         ("intro_rival_naming", "TOAST")])  # the player's, after a load
def test_nickname_keyboard_refuses_a_name_the_game_holds(ai, state, held):
    """In use is more than the party and names given since the last load: the boxes, the player and the rival."""
    load(state)
    obs = ai.observe()
    obs.state["party"] = []  # only the game's RAM can know the name
    obs.namingOpen = True
    ai.actions.observation = obs
    ai.actions.names.given.clear()
    with pytest.raises(player_ai.ActionError, match=held):
        ai.actions.execute("name", [held.lower()])


def test_intro_keyboard_does_not_hold_its_own_preset(ai):
    """The player's keyboard opens on a preset name (KAZ): it is the one being replaced, not one in use."""
    load("intro_naming")
    assert "KAZ" not in offmap.heldNames(ai.client)


def test_bedroom_is_on_the_map(ai):
    load("bedroom")
    obs = ai.observe()
    assert obs.context == "overworld"
    assert "move" in obs.legalVerbs()
    assert obs.fix is not None


def test_text_speed_is_kept_on_fast(ai):
    load("bedroom")  # saved at the default, Mid
    gametime.sleep(ai.client, 0.2)
    sb2 = int.from_bytes(ai.client.peek(0x0300500C, 4), "little")
    assert ai.client.peek(sb2 + 0x14, 1)[0] & 7 == 2


def test_save_then_load_returns_to_same_position(ai):
    load("bedroom")
    before = game.state(ai.client, rom=ai.maps.rom)["player"]
    assert stateCommand("SAVE test_roundtrip") == "OK"
    for _ in range(3):
        ai.client.tap("DOWN")
        gametime.sleep(ai.client, 0.4)
    assert game.state(ai.client, rom=ai.maps.rom)["player"] != before, "the walk should have moved the player"
    assert stateCommand("LOAD test_roundtrip") == "OK"
    gametime.sleep(ai.client, 0.3)
    assert game.state(ai.client, rom=ai.maps.rom)["player"] == before


@pytest.mark.parametrize(("state", "count", "names"), [
    ("cerulean_two_badges", 2, ["Boulder", "Cascade"]),
    ("fuchsia_after_koga", 5, ["Boulder", "Cascade", "Thunder", "Rainbow", "Soul"]),
])
def test_game_state_names_the_badges_earned(ai, state, count, names):
    """The state dict keeps the count for objectives and names the flags for the dashboard."""
    load(state)
    player = game.state(ai.client, rom=ai.maps.rom)["player"]
    assert player["badges"] == count
    assert player["badge_names"] == names


def test_dash_state_carries_badge_names(ai):
    sys.path.insert(0, "/repo/web")
    import live
    live.stateCache = (0, {})
    load("cerulean_two_badges")
    player = live.dashState()["player"]
    assert player["badge_count"] == 2
    assert player["badges"] == ["Boulder", "Cascade"]


def test_box_text_decodes_e_acute(ai):
    """Box text read POK?MON: 0x1B (é) was missing from the text table."""
    word = bytes.fromhex("cac9c51bc7c9c8")  # POKéMON as the ROM stores it
    hit = ai.client.find(0x08000000, 0x400000, word)[0]
    assert game._dialog(ai.client.peek(hit, len(word))).text.startswith("POKéMON")


@pytest.mark.parametrize("state, exits", [
    ("route3", {"Route 4", "Pewter City"}),  # the 2026-10-23 run never saw the way on: trainers filled the list
    ("pewter", {"Route 2", "Route 3"}),       # a town with more than 4 exits keeps its edges
])
def test_places_keep_this_maps_exits(ai, state, exits):
    load(state)
    listed = ai.observe()._places(ai.cfg.destinationLimit)
    assert all(f"  {name}  [exit]" in listed for name in exits), listed


def test_places_count_the_step_onto_the_next_map(ai):
    """At Pewter's east edge the list said '0 steps Route 3', which reads as being there; goto walks 1 step."""
    load("pewter")
    listed = ai.observe()._places(ai.cfg.destinationLimit)
    assert "     1 steps  Route 3  [exit]" in listed, listed


def test_a_door_walk_that_goes_in_is_not_stuck(ai):
    """The player steps onto the door tile and the map changes ~1 s later; the walk gave up in between."""
    load("pallet_out")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("goto", ["Pallet", "Town", "Players", "House", "1F"])
    assert "stuck" not in result, result
    assert ai.nav._ramPos()[:2] == (4, 0)


def test_people_the_game_hides_are_not_in_places(ai):
    """In the pewter save Oak's Pallet Town object is hidden (flag 0x2c) and he waits in his lab."""
    load("pewter")
    oaks = {e["map"] for e in ai.observe().destinations if e["name"] == "Professor Oak"}
    assert "3-0-PalletTown" not in oaks and "4-3-PalletTown_ProfessorOaksLab" in oaks, oaks


def test_an_item_picked_up_leaves_places_and_comes_back_after_a_load(ai, monkeypatch):
    """No saved state has a ball picked up yet, so the game's flag reply gets the forest potion's flag added."""
    potion = ("1-0-ViridianForest", (21, 34))
    maps = rommaps.load()
    assert maps, "no ROM in $ROM"
    flag = next(f for f, m, tile, *_ in maps.flagged if (m, tile) == potion)
    load("pewter")
    listed = lambda: {(e["map"], tuple(e["tile"])) for e in ai.observe().destinations if e["kind"] == "item"}
    assert potion in listed()
    real = game.read

    def read_with_flag(*a, **kw):
        snap = real(*a, **kw)
        return dataclasses.replace(snap, flags=snap.flags | {flag})

    monkeypatch.setattr(game, "read", read_with_flag)
    assert potion not in listed()
    monkeypatch.undo()  # a Load to a save before the pickup
    assert potion in listed()


def test_bag_potion_is_used_when_the_bag_reopens_on_another_pocket(ai):
    """The battle bag reopens on the pocket and line it was left at (here KEY ITEMS, on CANCEL), so taps counted
    from ITEMS closed it and the Potion stayed in the bag."""
    load("battle_bag_on_key_items")
    ai.actions.observation = ai.observe()
    before = game.state(ai.client, rom=ai.maps.rom)
    hp = before["party"][0]["hp"]
    ai.actions.execute("bag", ["potion"])
    gametime.sleep(ai.client, 3)
    after = game.state(ai.client, rom=ai.maps.rom)
    potions = [i["quantity"] for i in after["bag"]["items"] if i["name"] == "POTION"]
    assert not potions and after["party"][0]["hp"] > hp, (potions, after["party"][0]["hp"])


@pytest.mark.parametrize("status, types, seeded, confused, failing", [
    ("SLP", ("Normal",), True, False, ["SLEEP POWDER", "TOXIC", "WILL-O-WISP", "THUNDER WAVE", "LEECH SEED"]),
    ("OK", ("Grass", "Poison"), False, True, ["TOXIC", "LEECH SEED", "CONFUSE RAY"]),
    ("OK", ("Fire",), False, False, ["WILL-O-WISP"]),
    ("OK", ("Normal",), False, False, []),
])
def test_a_status_move_the_game_would_refuse_on_the_foe_is_called_a_fail(ai, monkeypatch, status, types, seeded,
                                                                         confused, failing):
    """Any of sleep, poison, toxic, paralysis and burn on the foe stops the other four, a type stops some, and
    Leech Seed and confusion stop themselves: the game says so only after the turn is spent."""
    monkeypatch.setattr(player_ai, "foeSeeded", lambda client, battler=1: seeded)
    monkeypatch.setattr(player_ai, "foeConfused", lambda client, battler=1: confused)
    foe = to_pokemon({"species": "RATTATA", "status": status, "type1": types[0],
                                "type2": types[-1], "max_hp": 20, "hp": 20})
    names = ["SLEEP POWDER", "TOXIC", "WILL-O-WISP", "THUNDER WAVE", "LEECH SEED", "CONFUSE RAY", "TACKLE"]
    assert [w.split(" will")[0] for w in ai._statusWarnings(foe, names)] == failing


def test_the_pokedex_counts_and_names_only_wild_kinds_seen(ai):
    """route3: the game's POKéDEX screen reads 12 seen, 2 owned (2026-10-30). Of Route 3's 6 wild kinds 2 are seen,
    one of them a NIDORAN: the two share a decoded name, so only ids tell them apart. JIGGLYPUFF, not seen, goes
    unnamed, by `catch` too. bedroom: before Oak gives the Pokedex there is no block."""
    load("route3")
    obs = ai.observe()
    assert "POKEDEX: 2 caught, 12 seen" in obs.render(ai.cfg, []), obs.wildHere
    assert len(obs.wildHere[0]) == 2 and obs.wildHere[1] == 4, obs.wildHere
    assert isSatisfied({"dex_caught": 2}, Context({}, dexCaught=ai.dexCaught))
    assert not isSatisfied({"dex_caught": 3}, Context({}, dexCaught=ai.dexCaught))
    ai.actions.observation = obs
    with pytest.raises(player_ai.ActionError) as refused:
        ai.actions.catch(["qqqq"])
    assert "PIDGEY" in str(refused.value).upper() and "JIGGLYPUFF" not in str(refused.value).upper(), refused.value
    assert "JIGGLYPUFF" not in obs.render(ai.cfg, [])
    load("bedroom")
    assert ai.observe().dexCounts is None


# DOWN taps from where the START menu opens in pewter.ss0 to each full screen, measured 2026-10-25
START_SCREENS = {"option": 1, "pokedex": 3, "party menu": 4, "bag": 5, "trainer card": 6}


@pytest.mark.parametrize("screen, downs", START_SCREENS.items())
def test_start_screens_are_menus_and_b_closes_them(ai, screen, downs):
    """A full screen over the map offers no walking, and the safety net's B brings the map back."""
    load("pewter")
    for button in ["START"] + ["DOWN"] * downs + ["A"]:
        ai.client.tap(button, player_ai.MENU_TAP_FRAMES)
        gametime.sleep(ai.client, 0.5)
    gametime.sleep(ai.client, 1.0)
    obs = ai.observe()
    assert obs.context == "menu" and obs.menuScreen in player_ai.FIELD_MENUS, obs.screen
    assert not WALKING & obs.legalVerbs()
    ai.actions.observation = obs
    assert "on the map again" in ai.actions.leaveMenu(obs.menuScreen, 6)
    assert ai.observe().context == "overworld"


# state, taps to the line, the full screen its A opens: every one of FIELD_MENUS
OPENS = [("pewter", ["START"] + ["DOWN"] * downs, name) for downs, name in
         [(1, "the OPTION screen"), (3, "the POKéDEX"), (4, "the party menu"), (5, "the bag"),
          (6, "the TRAINER CARD")]] + [
    ("pewter", ["START"] + ["DOWN"] * 4 + ["A", "A"], "a Pokemon's summary"),
    ("pc_storage_box", ["B", "B", "DOWN"], "the PC's POKéMON Storage box"),
    ("mart_shop_menu", [], "the mart's BUY list")]


@pytest.mark.parametrize("state, taps, screen", OPENS, ids=[o[2] for o in OPENS])
def test_an_a_that_opens_a_full_screen_names_it(ai, state, taps, screen):
    """The A read its result before the fade and said "the box is still up": it names the screen it opened."""
    assert {o[2] for o in OPENS} == {v[0] for v in player_ai.FIELD_MENUS.values()}
    load(state)
    tapAll(ai, taps, 1.5)
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["a"])
    assert f"{screen} is open" in result, result


def test_a_pokemons_menu_on_the_field_party_list_is_named(ai):
    """An A on the party list opens that Pokemon's own menu, still on the party menu's callback2: name it, and its B."""
    load("pewter")
    tapAll(ai, ["START"] + ["DOWN"] * 4 + ["A"], 0.5)
    gametime.sleep(ai.client, 1.0)
    ai.actions.observation = ai.observe()
    opened = ai.actions.execute("press", ["a"])
    assert "[SUMMARY] / ITEM / CANCEL" in opened and "B goes back to the party list" in opened, opened
    obs = ai.observe()
    text = obs.render(ai.cfg, [])
    assert "[SUMMARY] / ITEM / CANCEL" in text and "B goes back to the party list" in text, text
    ai.actions.observation = obs
    back = ai.actions.execute("press", ["b"])
    assert "the party menu" in back and "SUMMARY" not in back, back
    assert "SUMMARY" not in ai.observe().render(ai.cfg, [])


def test_an_a_that_fades_to_a_screen_not_in_field_menus_says_a_full_screen_is_open(ai):
    """The A on the item PC's WITHDRAW ITEM fades to its item list, an id FIELD_MENUS does not name: the
    press said the box was gone and the player could walk. Any id outside FIELD_SCREENS is a full screen."""
    load("pc_item_storage_menu")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["a"])
    assert "a full screen over the map is open" in result, result
    assert game.screen(ai.client)["callback2"] not in player_ai.FIELD_MENUS


def test_storage_box_is_a_menu_until_the_harness_closes_it(ai):
    """The model sat ~700 turns in the PC's box, told it was on the map: now it is told, and the harness closes it."""
    load("pc_storage_box")
    obs = ai.observe()
    ai.actions.observation = obs
    assert obs.context == "menu"
    assert "Storage box" in obs.render(ai.cfg, [])
    with pytest.raises(player_ai.ActionError):
        ai.actions.execute("goto", ["pc"])
    assert "still on" in ai.actions.execute("press", ["b"])  # it asks "Continue BOX operations?"
    ai._menuTurns = player_ai.MENU_ESCAPE_TURNS
    entry = ai.step()
    assert entry["action"] == "(harness) press b" and "on the map again" in entry["result"], entry
    assert not ai.nav.controlsLocked()  # out of the PC's own menu too, not only the box


def test_pc_menu_holds_the_player_though_the_picture_shows_no_box(ai):
    """Out of the box, the PC's WITHDRAW/DEPOSIT menu still holds the player: walking is not offered, and a
    step refused there is not learned as a wall (it once shut every way out of a Pokemon Center)."""
    load("pewter")
    assert not ai.nav.controlsLocked()
    load("pc_storage_box")
    for _ in range(2):
        ai.client.tap("B", player_ai.MENU_TAP_FRAMES)
        gametime.sleep(ai.client, 1.5)
    obs = ai.observe()
    assert obs.context == "dialog" and obs.menu, obs.screen
    assert not WALKING & obs.legalVerbs()
    assert "HOLDING YOU" in obs.render(ai.cfg, [])
    assert ai.nav._boxUp()  # what goto checks before it learns a refused step



def tapAll(ai, buttons: list, wait: float):
    for button in buttons:
        ai.client.tap(button, player_ai.MENU_TAP_FRAMES)
        gametime.sleep(ai.client, wait)


# state, taps to its menu, the menu's lines, the line the cursor opens on
MENUS = [("pc_storage_box", ["B", "B"], ["WITHDRAW POKéMON", "DEPOSIT POKéMON", "MOVE POKéMON", "MOVE ITEMS",
                                         "SEE YA!"], 0),
         ("pewter", ["START"], ["POKéDEX", "POKéMON", "BAG", "AAAAAAA", "SAVE", "OPTION", "EXIT"], 4),
         ("nurse_yesno", [], ["YES", "NO"], 0)]


@pytest.mark.parametrize("state, taps, lines, cursor", MENUS, ids=[m[0] for m in MENUS])
def test_a_menu_is_read_from_ram_with_its_lines_and_cursor(ai, state, taps, lines, cursor):
    """The model looped in the PC's menu, A always picking WITHDRAW: the report names each line and the
    cursor's, and a DOWN press says where the cursor landed."""
    load(state)
    tapAll(ai, taps, 1.5)
    obs = ai.observe()
    ai.actions.observation = obs
    assert obs.menu == {"lines": lines, "cursor": cursor}, obs.menu
    assert lines[cursor] in obs.render(ai.cfg, [])
    result = ai.actions.execute("press", ["down"])
    assert lines[cursor + 1] in result, result
    assert ai.observe().menu["cursor"] == cursor + 1


def test_a_press_result_names_a_menu_the_game_draws_after_its_box(ai):
    """The PC draws its menu ~0.3 s after the box's text: the result read before it and named only the box."""
    load("pc_storage_box")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["b", "2"])
    assert "[WITHDRAW POKéMON] / DEPOSIT POKéMON" in result, result


def test_bs_chained_in_one_command_each_land_on_the_screen_they_bring_back(ai):
    """The PC drops a tap while its menu fades back in or prints: press b 3 ended where press b 2 did, and the
    safety net spent all 8 of its B's on 4 menus."""
    load("pc_storage_box")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["b", "3"])  # the box's B, its NO, then WITHDRAW's B
    assert "[SOMEONE'S PC]" in result, result
    load("pc_storage_box")
    ai.actions.observation = ai.observe()
    assert "pressed B x4 and closed it" in ai.actions.leaveMenu("0808CDAD", 6)


def test_the_b_that_closes_the_pc_quotes_no_menu_line(ai):
    """Drawing the PC's menu puts "<player>'s PC" in gStringVar4: the B that closed the box quoted it as box text."""
    load("pc_storage_box")
    tapAll(ai, ["B", "B"], 1.5)
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["b", "2"])
    assert "text box is gone" in result and "'s PC\"" not in result, result


def test_a_menus_help_in_the_box_is_what_the_box_says(ai):
    """The PC prints its cursor line's help into the box from the ROM: gStringVar4 kept "Storage System opened"."""
    load("pc_storage_box")
    ai.actions.observation = ai.observe()
    result = ai.actions.execute("press", ["b", "2"])
    assert "You can withdraw a POKéMON if you have any in a BOX." in result, result
    assert "opened" not in result, result
    gametime.sleep(ai.client, 1.0)  # a model's turn: the menu drops taps just after it redraws
    ai.actions.observation = ai.observe()
    down = ai.actions.execute("press", ["down"])
    report = ai.observe().render(ai.cfg, [])
    assert "You can deposit your party POKéMON in any BOX." in report, (down, report[:1500])


@pytest.mark.parametrize("state", ["intro_oak", "nurse_welcome", "nurse_yesno"])
def test_the_box_read_off_its_window_is_a_page_of_gstringvar4(ai, state):
    """menus.boxText reads the box's pixels: on a box from gStringVar4 it must read that box's page back."""
    load(state)
    drawn = menus.boxText(ai.client)
    stored = " ".join(game.screen(ai.client)["dialog_text"].split())
    assert drawn and drawn in stored, (drawn, stored)


# What each state's frame shows in the message box: on the map, in Oak's speech and on a full
# screen RAM says; None in a battle, whose report reads its own text
BOXES = [("bedroom", ""), ("lab_starters", ""), ("pallet_out", ""), ("pallet_south", ""), ("pewter", ""),
         ("route3", ""), ("route3_edge", ""), ("pc_boxed", ""), ("moon_b2f_fossils", ""), ("nurse_welcome", "waiting"),
         ("miguel_intro_box", "waiting"), ("greg_intro_box", "shown"), ("miguel_after_battle", "shown"),
         ("mtmoon_1f_before_miguel", "shown"), ("nurse_yesno", "question"), ("pc_item_storage_menu", "question"),
         ("intro_oak", "waiting"), ("intro_naming", ""), ("pc_storage_box", ""), ("bag_town_map_use", ""),
         ("battle_action_menu", None), ("battle_use_next_yesno", None)]


@pytest.mark.parametrize("state, box", BOXES, ids=[b[0] for b in BOXES])
def test_the_box_is_read_from_ram_as_its_frame_shows_it(ai, state, box):
    """The picture missed some boxes and took scenery for others: RAM says, and the report follows it."""
    load(state)
    gametime.sleep(ai.client, 2.0)  # a page that loads mid-print (Oak's) has printed
    screen, inBattle = game.screen(ai.client), bool(game.state(ai.client, rom=ai.maps.rom).get("in_battle"))
    assert player_ai.ramBox(ai.client, screen.get("callback2"), inBattle) == box
    if box is not None and screen.get("callback2") in player_ai.FIELD_SCREENS:  # the intro is a box turn (offmap)
        obs = ai.observe()
        assert (obs.dialogOpen, obs.choiceOpen) == (bool(box), state == "nurse_yesno"), obs.screen


@pytest.mark.parametrize("state, up", [("pewter", False), ("nurse_welcome", True), ("nurse_yesno", True)])
def test_a_walk_waits_on_a_box_read_from_ram(ai, state, up):
    """goto asks the navigator whether a box holds the player before it learns a refused step as a wall."""
    load(state)
    assert ai.nav._boxUp() == up


def test_a_walk_cuts_a_tree_on_its_path(ai):
    """With CUT known and the Cascade Badge, a walk plans through a cut tree and cuts it: A through its two pages,
    then YES. Route 2's tree south of Pewter, grown back by the map load. Counted as a person in the way, it once
    ended the walk "people are in the way"."""
    load("route2_above_cut_tree")
    ai.observe()
    assert ai.nav.inferCapabilities(game.state(ai.client, rom=ai.maps.rom)) == {"cut"}
    result = ai.nav.goToTile("3-20-Route2", (13, 15), maxSteps=40)
    assert result["status"] == "arrived", result
    assert 0x15 in game.flags(ai.client)  # the tree's hide flag: removeobject ran


def test_teach_reaches_the_tm_case_and_the_party_member_named(ai):
    """teach goes START, BAG, KEY ITEMS, TM CASE, the item, the party member, and back to the map: into a free slot,
    and over a named move. A pocket tap once dropped left the bag on ITEMS, and an ESCAPE ROPE was used."""
    load("moon_b2f_hm01")  # two NOODLEs (IVYSAUR, ZUBAT); HM01 and TM06 in the bag, the Cascade Badge
    obs = ai.observe()
    assert "PICK: `teach cut 1 forget vine whip`" in obs.teachBlock, obs.teachBlock
    ai.actions.observation = obs
    with pytest.raises(player_ai.ActionError, match="more than one party member"):
        ai.actions.execute("teach", ["cut", "noodle"])
    items = [i["name"] for i in game.state(ai.client, rom=ai.maps.rom)["bag"]["items"]]
    assert "taught TOXIC" in ai.actions.execute("teach", ["toxic", "2"])
    assert "taught CUT" in ai.actions.execute("teach", ["cut", "1", "forget", "vine", "whip"])
    state = game.state(ai.client, rom=ai.maps.rom)
    moves = [[m["name"] for m in mon["moves"]] for mon in state["party"]]
    assert moves == [["RAZOR LEAF", "SLEEP POWDER", "LEECH SEED", "CUT"], ["LEECH LIFE", "ASTONISH", "TOXIC"]]
    assert [i["name"] for i in state["bag"]["items"]] == items
    obs = ai.observe()
    assert obs.context == "overworld" and obs.menu is None and not obs.teachBlock


PARTY, SAVE_BLOCK1, FLAGS_AT = 0x02024284, 0x03005008, 0x0EE0  # gPlayerParty, gSaveBlock1Ptr, SaveBlock1.flags
ATTACKS = {i: "GAEMGAMEGEAMGEMAGMAEGMEAAGEMAGMEAEGMAEMGAMGEAMEGEGAMEGMAEAGMEAMGEMGAEMAGMGAEMGEAMAGEMAEGMEGAMEAG"[4 * i:4 * i + 4].index("A")
           for i in range(24)}  # the Attacks substruct's place in the 48 secure bytes, by personality % 24


def teach(client, move: int, slot: int = 3):
    """Write move into the first party member's moves (RAM only): the secure data is XORed with personality ^ OT id
    and checksummed over its 24 halfwords, so both are redone."""
    personality, ot = struct.unpack("<II", client.peek(PARTY, 8))
    key = personality ^ ot
    words = [w ^ key for w in struct.unpack("<12I", client.read_range(PARTY + 32, 48))]
    plain = bytearray(struct.pack("<12I", *words))
    at = 12 * ATTACKS[personality % 24]
    struct.pack_into("<H", plain, at + 2 * slot, move)
    plain[at + 8 + slot] = 15
    checksum = sum(struct.unpack("<24H", plain)) & 0xFFFF
    secure = struct.pack("<12I", *(w ^ key for w in struct.unpack("<12I", plain)))
    client.send(f"POKE|{PARTY + 28:08X}|{struct.pack('<H', checksum).hex()}{client.peek(PARTY + 30, 2).hex()}{secure.hex()}")


def setFlag(client, flag: int):
    at = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + FLAGS_AT + flag // 8
    client.send(f"POKE|{at:08X}|{client.peek(at, 1)[0] | 1 << flag % 8:02x}")


def test_a_walk_surfs_across_water(ai):
    """With SURF known and the Soul Badge, a walk gets on the water at the shore (A, YES), crosses it and steps
    off: onto Vermilion's pond, then to its east bank. Set by POKE: no state has Surf."""
    load("vermilion_city_gym")
    teach(ai.client, 57)  # MOVE_SURF
    setFlag(ai.client, 0x824)  # FLAG_BADGE05_GET
    ai.observe()
    assert "surf" in ai.nav.inferCapabilities(game.state(ai.client, rom=ai.maps.rom))
    for tile in ((21, 26), (24, 25)):
        result = {}
        for _ in range(6):  # wild TENTACOOL swim here: flee and walk on
            result = ai.nav.goToTile("3-5-VermilionCity", tile, maxSteps=80)
            if result.get("reason") != "in battle":
                break
            while ai.client.in_battle():
                ai.actions.observation = ai.observe()
                if "run" in ai.actions.observation.legalVerbs():
                    ai.actions.execute("run", [])
                else:
                    ai.client.tap("A")
                    gametime.sleep(ai.client, 0.5)
        assert result["status"] == "arrived", result
        pos = vars(game.position(ai.client))
        assert (pos["map_bank"], pos["map_number"], pos["x"], pos["y"]) == (3, 5, *tile), pos


def test_a_walk_smashes_a_rock_on_its_path(ai):
    """With ROCK SMASH known and the Marsh Badge, a walk goes through a rock in Rock Tunnel B1F: A, YES, and the
    object goes. Set by POKE: no state has Rock Smash. A wild fight can follow the smash, so flee and walk on."""
    load("surf_no_learner")
    teach(ai.client, 249)  # MOVE_ROCK_SMASH
    setFlag(ai.client, 0x825)  # FLAG_BADGE06_GET
    ai.observe()
    assert "rocksmash" in ai.nav.inferCapabilities(game.state(ai.client, rom=ai.maps.rom))
    result = {}
    for _ in range(6):
        result = ai.nav.goToTile("1-82-RockTunnel_B1F", (40, 26), maxSteps=40)
        if result.get("reason") != "in battle":
            break
        while ai.client.in_battle():
            ai.actions.observation = ai.observe()
            if "run" in ai.actions.observation.legalVerbs():
                ai.actions.execute("run", [])
            else:
                ai.client.tap("A")
                gametime.sleep(ai.client, 0.5)
    assert result["status"] == "arrived", result
    assert 0x16 in game.flags(ai.client)  # the rock at (39, 26): removeobject ran


def test_a_field_move_climbs_a_waterfall(ai):
    """Facing up on the water below Icefall Cave's falls, A, YES and the game carries the surfer above the run.
    Water encounters cut a goto short before the climb, so this checks the walk's handler on the saved spot."""
    load("waterfall_facing")
    ai.observe()
    assert "waterfall" in ai.nav.inferCapabilities(game.state(ai.client, rom=ai.maps.rom))
    assert ai.nav._waterfallAhead("Up")
    pos = vars(game.position(ai.client))
    assert (pos["map_bank"], pos["map_number"], pos["x"], pos["y"]) == (1, 110, 16, 13), pos


def test_apply_uses_a_field_move_on_the_spot(ai):
    """With CUT known and the scientist gone, apply cut here at Ruin Valley opens the braille door. The local state
    is made by POKEing the save's location and the scientist's hide flag; load skips when it is absent."""
    load("ruin_valley_cut")
    obs = ai.observe()
    assert "apply" in obs.legalVerbs()
    assert ai.actions.execute("apply", ["cut", "here"]) == "used CUT here"
    assert 0x2E3 in game.flags(ai.client)  # FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE


def test_a_battles_yes_no_is_read_from_ram(ai):
    """"Use next POKéMON?" waits on YES/NO: its cursor is gBattleCommunication's, not sMenu's."""
    load("battle_use_next_yesno")
    assert ai.actions._readChoice() == {"open": True, "choice": "yes"}
    tapAll(ai, ["DOWN"], 0.5)
    assert ai.actions._readChoice() == {"open": True, "choice": "no"}
    load("battle_action_menu")
    assert not ai.actions._readChoice()["open"]


def test_a_closed_menu_is_not_reported(ai):
    """sMenu keeps a closed menu's cursor: the menu counts only while its window and arrow are still drawn."""
    load("pewter")
    tapAll(ai, ["START", "B"], 0.8)
    assert ai.observe().menu is None


# state, taps to its menu, what pick is given, the full screen it opens or a line of the menu that comes up next
PICKS = [("pewter", ["START"], ["bag"], "the bag", None),
         ("pc_storage_box", ["B", "B"], ["deposit"], "the PC's POKéMON Storage box", None),
         ("pc_storage_box", ["B", "B"], ["5"], None, "LOG OFF")]


@pytest.mark.parametrize("state, taps, args, screen, line", PICKS, ids=["start bag", "pc deposit", "pc 5"])
def test_pick_puts_the_cursor_on_a_line_by_words_or_number_and_picks_it(ai, state, taps, args, screen, line):
    """The model looped in the PC's menu, A always picking the first line: pick steers to the line named."""
    load(state)
    tapAll(ai, taps, 1.5)
    obs = ai.observe()
    assert "pick" in obs.legalVerbs()
    ai.actions.observation = obs
    ai.actions.execute("pick", args)
    gametime.sleep(ai.client, 1.5)
    after = ai.observe()
    if screen:
        assert player_ai.FIELD_MENUS.get(after.menuScreen, ("",))[0] == screen, after.screen
    else:
        assert after.menu and line in after.menu["lines"], after.menu


def test_pick_presses_nothing_without_a_menu_or_a_match(ai):
    load("pewter")
    obs = ai.observe()
    ai.actions.observation = obs
    assert "pick" not in obs.legalVerbs()
    with pytest.raises(player_ai.ActionError):
        ai.actions.execute("pick", ["bag"])
    assert ai.observe().menu is None
    tapAll(ai, ["START"], 1.5)
    before = ai.observe()
    ai.actions.observation = before
    for args in (["nothing-like-this"], ["pok"], ["9"]):  # no line, two lines (POKéDEX, POKéMON), no such number
        with pytest.raises(player_ai.ActionError):
            ai.actions.execute("pick", args)
    assert ai.observe().menu == before.menu


@pytest.mark.parametrize("fontId", sorted(menus.FONTS))
@pytest.mark.parametrize("spacing", [0, 1])
def test_every_named_letter_reads_back_in_every_font(fontId, spacing):
    """Every character the codec names, drawn the way the game draws it from the ROM's glyphs, reads back."""
    glyphs = {code: cell for code, cell, _, _ in menus._font(fontId, 0)}
    named = [c for c in GEN3_DECODE if c in glyphs]
    words = [named[i:i + 8] for i in range(0, len(named), 8)]
    for word in words:
        cells = [glyphs[c] for c in word]
        band = np.zeros((cells[0].shape[0] + 2, sum(c.shape[1] + spacing for c in cells)), bool)
        x = 0
        for cell in cells:
            band[:cell.shape[0], x:x + cell.shape[1]] = cell
            x += cell.shape[1] + spacing
        want = "".join(GEN3_DECODE[c] for c in word)
        assert menus.text(menus.readLine(band, list(menus._font(fontId, 0)))) == want, [hex(c) for c in word]


@pytest.mark.parametrize("state", ["battle_action_menu", "battle_move_menu", "battle_send_out",
                                   "battle_zubat_fainted", "battle_two_noodles", "greg_battle_end"])
def test_a_battle_turn_keeps_the_map_and_tile_ram_gives(ai, state):
    """RAM holds the map and tile through a battle: the log, the page and notes name the place."""
    load(state)
    pos = vars(game.position(ai.client))
    obs = ai.observe()
    assert obs.inBattle
    assert (obs.fix["mapName"], tuple(obs.fix["tile"])) == (ai.nav.tracker._mapFromState(pos), (pos["x"], pos["y"]))
    assert obs.destinations == []
