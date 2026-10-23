"""The Gen 3 text codec in vendor/aiPlaysPokemon/mGBA: letters encode to letter codes, and FINDTEXT finds ROM text.

Runs in the box against the live emulator: docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_codec.py
"""

import sys

sys.path.insert(0, "/app/mGBA")
from mgba_client import MGBAClient, gen3_encode

ROM = 0x08000000


def test_letters_encode_as_letters_not_symbols():
    """0xB5/0xB6/0xB9 are ♂, ♀ and ×, which decode to M, F, x; encoding those letters must not pick them."""
    assert gen3_encode("MFx") == bytes([0xC7, 0xC0, 0xEC])


def test_findtext_finds_rom_text_with_an_m():
    with MGBAClient() as client:
        assert client.find(ROM, 0x400000, bytes.fromhex("c7c9c7")), "no MOM in the ROM to search for"
        assert client.find_text("MOM", ROM, 0x400000)
