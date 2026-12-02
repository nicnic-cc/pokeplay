"""The walkthrough past Lt. Surge: a party move as a condition (`knows`), and a load mid-game landing on the right
objective once the save holds the S.S. Ticket and HM01. Past the Hall of Fame, a load lands on each post-game step
once the save holds the one before it, set by POKE: no state has been to the Sevii Islands.

The load tests run against a test box's emulator: deploy/test-box.sh run tests/test_story_objectives.py
"""

import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).parent.parent / "harness"))
import game
import player_ai
from battle_ram import DEX_OWNED, KANTO_DEX
from objectives import VARS_AT, VARS_START, Context, describeCondition, flagIds, isSatisfied, varId
from run import Runner
from test_screens import SAVE_BLOCK1, load, setFlag, teach

SAVE_BLOCK2, SECURITY_KEY = 0x0300500C, 0x0F20  # gSaveBlock2Ptr, SaveBlock2.encryptionKey
TMS_HMS, TMS_HMS_SLOTS = 0x0464, 58  # SaveBlock1.bagPocket_TMHM: item id and quantity ^ key, two bytes each
HM01 = 339  # ITEM_HM01
HM07 = 345  # ITEM_HM07
ROCK_SMASH, WATERFALL = 249, 127  # MOVE_ROCK_SMASH, MOVE_WATERFALL


def party(*moves):
    return {"party": [{"species": "ODDISH", "moves": [{"name": m} for m in moves]}]}


@pytest.mark.noemu
def test_knows_holds_when_a_party_member_knows_the_move():
    assert isSatisfied({"knows": "CUT"}, Context(party("TACKLE", "CUT")))
    assert isSatisfied({"knows": "cut"}, Context(party("CUT")))
    assert not isSatisfied({"knows": "CUT"}, Context(party("TACKLE")))
    assert not isSatisfied({"knows": ["CUT", "SURF"]}, Context(party("CUT")))
    assert not isSatisfied({"knows": "CUT"}, Context({}))
    assert describeCondition({"knows": "SURF"}) == "a Pokemon in your party knows SURF"


@pytest.mark.noemu
def test_a_misspelled_move_says_so(capsys):
    """A typo in a `knows` would leave its objective undone forever without a word."""
    assert not isSatisfied({"knows": "CUTT"}, Context(party("CUT")))
    assert "CUTT" in capsys.readouterr().out
    assert isSatisfied({"knows": "CUT"}, Context(party("CUT")))
    assert not capsys.readouterr().out


def giveItem(client, item: int):
    """Put one of item in the first free TM case slot (RAM only): the quantity is stored XORed with the save's key."""
    sb1 = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + TMS_HMS
    key = struct.unpack("<I", client.peek(struct.unpack("<I", client.peek(SAVE_BLOCK2, 4))[0] + SECURITY_KEY, 4))[0]
    slots = client.read_range(sb1, 4 * TMS_HMS_SLOTS)
    free = next(i for i in range(TMS_HMS_SLOTS) if struct.unpack_from("<H", slots, 4 * i)[0] == 0)
    client.send(f"POKE|{sb1 + 4 * free:08X}|{struct.pack('<HH', item, 1 ^ key & 0xFFFF).hex()}")


@pytest.fixture
def ai(tmp_path):
    cfg = player_ai.Config()
    cfg.memoriesPath = tmp_path / "memories.json"
    cfg.screenshotPath = tmp_path / "screenshot.png"
    cfg.logPath = tmp_path / "run.jsonl"
    return player_ai.PlayerAI(cfg)


def landsOn(ai) -> str | None:
    """The objective a load of the game as it is now catches up to, from a fresh memory."""
    mem = ai.memory
    mem.data.update(trainer_id=game.state(ai.client, rom=ai.maps.rom)["player"]["trainer_id"], objective_index=0)
    mem.save()
    Runner(ai).loaded("test_cerulean_two_badges")
    return getattr(ai.book.at(mem.data["objective_index"]), "id", None)


def test_a_load_with_the_ticket_lands_on_the_way_to_vermilion(ai):
    load("cerulean_two_badges")
    assert landsOn(ai) == "reach-vermilion"


def test_a_load_with_the_ticket_and_hm01_lands_on_teaching_cut(ai):
    """HM01 in the bag puts the walk south and the S.S. Anne behind the save, and nobody knows Cut yet: Lt. Surge's
    gym is behind a tree, so teaching Cut comes first."""
    load("cerulean_two_badges")
    ticket = flagIds("FLAG_GOT_SS_TICKET")
    assert ticket
    setFlag(ai.client, ticket[0])
    giveItem(ai.client, HM01)
    assert game.state(ai.client, rom=ai.maps.rom)["player"]["badges"] == 2
    assert landsOn(ai) == "teach-cut"


def setStory(client, name: str, value: int = 1):
    """Set a var to value, or a flag, by its decomp name (flag_ids.json)."""
    if name.startswith("VAR_"):
        var = varId(name)
        assert var is not None, name
        at = struct.unpack("<I", client.peek(SAVE_BLOCK1, 4))[0] + VARS_AT + 2 * (var - VARS_START)
        client.send(f"POKE|{at:08X}|{struct.pack('<H', value).hex()}")
    else:
        flags = flagIds(name)
        assert flags, name
        setFlag(client, flags[0])


def setDexCaught(client, count: int):
    """Mark exactly the first count Kanto kinds caught, so a state's own catches cannot push the count past a step."""
    at = struct.unpack("<I", client.peek(SAVE_BLOCK2, 4))[0] + DEX_OWNED
    kanto = sum(1 << n for n in range(count)) | int.from_bytes(client.peek(at, 19), "little") & ~((1 << KANTO_DEX) - 1)
    client.send(f"POKE|{at:08X}|{kanto.to_bytes(19, 'little').hex()}")


# Each step's done condition, set on top of the ones before it, and the objective a load lands on after it.
POSTGAME = [
    (("dex", 29), "sail-to-one-island"),
    (("VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F", 1), "hear-lostelle-is-lost"),
    (("VAR_MAP_SCENE_TWO_ISLAND_JOYFUL_GAME_CORNER", 1), "beat-three-island-bikers"),
    (("VAR_MAP_SCENE_THREE_ISLAND", 4), "find-lostelle"),
    (("FLAG_RESCUED_LOSTELLE", 1), "deliver-meteorite"),
    (("VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F", 2), "return-to-cinnabar"),
    (("VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F", 3), "catch-30"),
    (("dex", 30), "catch-40"),
    (("dex", 40), "catch-50"),
    (("dex", 50), "catch-60"),
    (("dex", 60), "get-national-dex"),
    (("FLAG_SYS_NATIONAL_DEX", 1), "hear-celios-request"),
    (("VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F", 4), "get-hm06"),
    (("FLAG_GOT_HM06", 1), "teach-rock-smash"),
    (("move", ROCK_SMASH), "beat-mt-ember-grunts"),
    (("TRAINER_TEAM_ROCKET_GRUNT_43", 1), "beat-mt-ember-grunts"),
    (("TRAINER_TEAM_ROCKET_GRUNT_44", 1), "get-ruby"),
    (("FLAG_GOT_RUBY", 1), "give-celio-ruby"),
    (("VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F", 5), "get-hm07"),
    (("item", HM07), "teach-waterfall"),
    (("move", WATERFALL), "help-lorelei"),
    (("VAR_MAP_SCENE_ICEFALL_CAVE_BACK", 1), "open-dotted-hole-door"),
    (("FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE", 1), "get-sapphire"),
    (("FLAG_LEARNED_YES_NAH_CHANSEY", 1), "open-rocket-warehouse"),
    (("FLAG_UNLOCKED_ROCKET_WAREHOUSE", 1), "beat-gideon"),
    (("FLAG_RECOVERED_SAPPHIRE", 1), "give-celio-sapphire"),
    (("FLAG_SYS_CAN_LINK_WITH_RS", 1), None),
]


def test_a_load_past_the_hall_of_fame_lands_on_each_postgame_step(ai):
    """Every done condition is lasting proof, so a save that did a step before the Hall of Fame lands past it too."""
    load("bruno_room")
    setStory(ai.client, "FLAG_SYS_GAME_CLEAR")
    free = iter((3, 2))  # a move slot each, so a later move leaves the earlier one known
    for (name, value), objective in POSTGAME:
        if name == "dex":
            setDexCaught(ai.client, value)
        elif name == "move":
            teach(ai.client, value, slot=next(free))
        elif name == "item":
            giveItem(ai.client, value)
        else:
            setStory(ai.client, name, value)
        assert landsOn(ai) == objective, f"after {name} {value}"
