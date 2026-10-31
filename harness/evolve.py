"""Evolution stones (LeafGreen U v1.1): which party member a stone evolves, from the ROM's gEvolutionTable. The game's
party screen marks every other member NO USE, so naming the ones it fits tells the model nothing the screen hides."""

import functools
import struct

import tiles

EVOLUTIONS = 0x082597A4  # gEvolutionTable: 5 of {u16 method, u16 param, u16 targetSpecies, u16 pad} per species
EVO_ITEM, SLOTS, SIZE = 7, 5, 8
SPECIES_COUNT = 412
# Without the National Pokedex the game won't evolve into a species past the Kanto dex (MonCanEvolve,
# pokefirered src/party_menu.c), and it comes only after the Hall of Fame. Species ids 1-251 are dex numbers.
KANTO_DEX = 151


@functools.cache
def _rom() -> bytes:
    return tiles._rom()  # it reads the file on each call


def _itemEvolutions(speciesId: int) -> list:
    """[(item, target species)] for each EVO_ITEM line of a species."""
    if not 0 < speciesId < SPECIES_COUNT:
        return []
    at = EVOLUTIONS - tiles.ROM_BASE + SLOTS * SIZE * speciesId
    lines = (struct.unpack_from("<HHH", _rom(), at + SIZE * k) for k in range(SLOTS))
    return [(param, target) for method, param, target in lines if method == EVO_ITEM]


@functools.cache
def stones() -> frozenset:
    return frozenset(item for sid in range(SPECIES_COUNT) for item, _ in _itemEvolutions(sid))


def target(speciesId: int, item: int) -> int:
    """The species `item` evolves `speciesId` into, or 0."""
    return next((t for i, t in _itemEvolutions(speciesId) if i == item and t <= KANTO_DEX), 0)


def fits(party: list, item: int) -> list:
    """The party slots `item` would evolve, eggs left out as the game does."""
    return [slot for slot, mon in enumerate(party)
            if not mon.get("is_egg") and target(int(mon.get("species_id") or 0), item)]
