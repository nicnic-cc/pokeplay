"""objectives.py reads a story flag by decomp name (FLAG_GOT_HM01, TRAINER_LEADER_BROCK) through flag_ids.json, and the short names still work.

The table checks need no emulator. The state checks load saved states and read the flags from the game: deploy/test-box.sh run tests/test_story_flags.py
"""

import contextlib
import io
import json
import re
import shutil
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "harness"), str(REPO / "harness/mGBA")]
import flag_ids
import gametime
from mgba_client import MGBAClient
from objectives import OBJECTIVES_FILE, Context, flagIds, isSatisfied, readSetFlags

STATES, BOX_STATES = Path(__file__).parent / "states", Path("/data/states")
SHORT_NAMES = ["rival_route22", "rival_cerulean", "nugget_bridge", "visited_mt_moon", "visited_cerulean_city",
               "helped_bill", "got_ss_ticket"]


def warnings_of(call):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = call()
    return result, out.getvalue()


@pytest.mark.noemu
def test_theTableMatchesTheDecompAndTheLuaNames():
    if not (flag_ids.CONSTANTS / "flags.h").exists():
        pytest.skip("pokefirered is not cloned in .research/repos")
    assert json.loads(flag_ids.OUT.read_text()) == flag_ids.build(), "run python3 harness/flag_ids.py"


@pytest.mark.noemu
@pytest.mark.parametrize("name, ids", [
    ("FLAG_GOT_SS_TICKET", [0x234]),
    ("FLAG_BADGE01_GET", [0x820]),
    ("FLAG_BADGE08_GET", [0x827]),
    ("FLAG_SYS_GAME_CLEAR", [0x82C]),
    ("TRAINER_BUG_CATCHER_RICK", [0x566]),  # the id the Lua comment checked against a live save
    ("got_ss_ticket", [0x234]),
    ("rival_route22", [0x649, 0x64A, 0x64B]),
])
def test_namesResolveToIds(name, ids):
    assert flagIds(name) == ids


@pytest.mark.noemu
def test_everyShortNameInTheLuaServerResolvesToItsIds():
    lua = (REPO / "harness/mGBA/mgba_server.lua").read_text()
    table = re.search(r"local NAMED_FLAGS = \{(.*?)\n\}", lua, re.DOTALL).group(1)
    for name, ids in re.findall(r"^\s*(\w+) = \{([^}]*)\}", table, re.MULTILINE):
        assert flagIds(name) == [int(i, 16) for i in re.findall(r"0x[0-9A-Fa-f]+", ids)], name


@pytest.mark.noemu
def test_aFlagIsReadAgainstTheSetFlagsAndAnyOfTheShortNameIdsCounts():
    ctx = Context({}, setFlags={0x234, 0x64A})
    assert ctx.flagSet("FLAG_GOT_SS_TICKET") and ctx.flagSet("got_ss_ticket")
    assert ctx.flagSet("rival_route22")  # the middle starter's fight is enough
    assert not ctx.flagSet("rival_cerulean") and not ctx.flagSet("FLAG_BADGE01_GET")
    assert isSatisfied({"all": [{"flag": "FLAG_GOT_SS_TICKET"}, {"not": {"flag": "FLAG_GOT_HM01"}}]}, ctx)


@pytest.mark.noemu
def test_aShortNameTheStateCarriesIsTheGamesOwnAnswer():
    state = {"flags": {"rival_route22": True, "helped_bill": False}}
    ctx = Context(state, setFlags=set())
    assert ctx.flagSet("rival_route22") and not ctx.flagSet("helped_bill")


@pytest.mark.noemu
def test_anUnknownNameReadsFalseAndSays():
    result, said = warnings_of(lambda: Context({}, setFlags=set()).flagSet("FLAG_NO_SUCH_THING"))
    assert result is False and "FLAG_NO_SUCH_THING" in said


@pytest.mark.noemu
def test_aGameThatCannotBeReadMakesADecompNameFalseAndSays():
    def down():
        raise ConnectionRefusedError("no game")
    result, said = warnings_of(lambda: Context({}, setFlags=down).flagSet("FLAG_GOT_HM01"))
    assert result is False and "could not read" in said


@pytest.mark.noemu
def test_everyFlagNameInObjectivesJsonResolves():
    """Short and decomp names alike: a name that fits neither would make its objective stall for good."""
    names = set(re.findall(r'"flag":\s*"(\w+)"', OBJECTIVES_FILE.read_text()))
    assert names
    assert not [n for n in names if flagIds(n) is None]


def stateCommand(line: str) -> str:
    with socket.create_connection(("127.0.0.1", 54322), timeout=5) as s:
        s.sendall(line.encode() + b"\n")
        return s.recv(200).decode().strip()


@pytest.fixture(scope="module")
def client():
    with MGBAClient() as c:
        yield c


def load(client, name: str):
    BOX_STATES.mkdir(parents=True, exist_ok=True)
    shutil.copy(STATES / f"{name}.ss0", BOX_STATES / f"test_{name}.ss0")
    assert stateCommand(f"LOAD test_{name}") == "OK"
    gametime.sleep(client, 0.5)


def test_decompNamesAndShortNamesReadTheSameSavedGame(client):
    """cerulean_two_badges: two badges and the SS Ticket are set, and nothing past them."""
    load(client, "cerulean_two_badges")
    state = client.game_state()
    assert state["player"]["badges"] == 2
    ctx = Context(state, setFlags=lambda: readSetFlags(client))
    got, said = warnings_of(lambda: {n: ctx.flagSet(n) for n in [
        "FLAG_GOT_SS_TICKET", "FLAG_BADGE01_GET", "FLAG_BADGE02_GET", "FLAG_BADGE03_GET", "FLAG_GOT_HM01",
        "FLAG_SYS_GAME_CLEAR", "TRAINER_LEADER_MISTY", "TRAINER_LEADER_LT_SURGE", *SHORT_NAMES]})
    assert not said
    assert [n for n, on in got.items() if on] == [
        "FLAG_GOT_SS_TICKET", "FLAG_BADGE01_GET", "FLAG_BADGE02_GET", "TRAINER_LEADER_MISTY", *SHORT_NAMES]


def test_aDecompNameAgreesWithTheShortNameForTheSameFlag(client):
    """The short name is the game's own answer and the decomp name comes from FLAGS: they must say the same."""
    load(client, "cerulean_two_badges")
    ctx = Context(client.game_state(), setFlags=lambda: readSetFlags(client))
    assert ctx.flagSet("FLAG_GOT_SS_TICKET") == ctx.flags["got_ss_ticket"] is True
    assert ctx.flagSet("FLAG_BEAT_RIVAL_IN_OAKS_LAB") == ctx.flags["rival_oaks_lab"] is True
    load(client, "vermilion_city_gym")
    ctx = Context(client.game_state(), setFlags=lambda: readSetFlags(client))
    assert ctx.flagSet("FLAG_GOT_HM01")  # the captain's gift, after the rival on the ship
    assert ctx.flagSet("TRAINER_RIVAL_SS_ANNE_SQUIRTLE") or ctx.flagSet("TRAINER_RIVAL_SS_ANNE_BULBASAUR") \
        or ctx.flagSet("TRAINER_RIVAL_SS_ANNE_CHARMANDER")
    assert ctx.flags["rival_ss_anne"]
