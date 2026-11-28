"""The Gen 3 text codec in harness/mGBA: letters encode to letter codes, a control code's arguments print
nothing, and FINDTEXT finds ROM text.

Runs against a test box's emulator: deploy/test-box.sh run tests/test_codec.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, "/app/mGBA")
from mgba_client import MGBAClient, gen3_decode, gen3_decode_text, gen3_encode

ROM = 0x08000000


def test_letters_encode_as_letters_not_symbols():
    """0xB5/0xB6/0xB9 are ♂, ♀ and ×, which decode to M, F, x; encoding those letters must not pick them."""
    assert gen3_encode("MFx") == bytes([0xC7, 0xC0, 0xEC])


def test_an_ampersand_in_a_trainer_name_is_not_a_question_mark():
    """A name like LIL & IAN: 0x2D decoded as "?", so it read as a question."""
    assert gen3_decode(bytes([0xC6, 0x00, 0x2D, 0x00, 0xC8, 0xFF])) == "L & N"


def test_control_code_arguments_print_nothing():
    """A battle message ends in PAUSE 60 (FC 08 3C), and the healthbox opens with HIGHLIGHT 2: the argument read as "?"."""
    sent = bytes.fromhex("bccfc100bdbbcebdc2bfcc00c1ccbfc100e7d9e2e8fee3e9e800d1bfbfbec6bfabfc083cff")
    assert gen3_decode_text(sent) == "BUG CATCHER GREG sent\nout WEEDLE!"
    assert gen3_decode_text(bytes.fromhex("fc0202c8c9c9bec6bffc010bb5ff")) == "NOODLEM"


def test_findtext_finds_rom_text_with_an_m():
    with MGBAClient() as client:
        assert client.find(ROM, 0x400000, bytes.fromhex("c7c9c7")), "no MOM in the ROM to search for"
        assert client.find_text("MOM", ROM, 0x400000)


def test_the_server_and_the_client_decode_every_code_alike():
    """The text table lives in mgba_server.lua and mgba_client.py: the accented letters decoded as "?" in both."""
    addr = int(json.loads(Path("/app/mGBA/addresses.json").read_text())["gStringVar4"], 16)
    every = bytes(range(0xFA)) + b"\xff"  # 0xFA-0xFE are layout codes, the readers' own branches
    assert "?" not in gen3_decode_text(bytes([0x01, 0x09, 0x0B, 0x17, 0x19, 0x1E, 0x20, 0x2B, 0xFF]))
    with MGBAClient() as client:
        client.set_addr("gStringVar4", addr)
        saved = client.peek(addr, len(every))
        client.send(f"POKE|{addr:08X}|{every.hex()}")
        try:
            assert client.dialog()["text"] == gen3_decode_text(every)
        finally:
            client.send(f"POKE|{addr:08X}|{saved.hex()}")
