# Location Tracking in Pokemon

Where the player is, and how to walk somewhere, in Pokemon Fire Red and Leaf Green.

Upstream located the player by template-matching screenshots against hand-painted map images and planned on hand-painted tile grids. Pokeplay removed both: the planner's grids, objects, items and connections come from the ROM (`harness/rommaps.py`), and the player's map and tile come from RAM. See `.agents/game.md` at the repo root.

## Pipeline

```mermaid
flowchart TD;
  locationTracker-->|map and position|navigator
  pathFinder-->|route|navigator
  navigator-->|route requests|pathFinder
  navigator-->|button taps|emulator
  emulator-->game_state
  game_state-->locationTracker
```

## Files

| File | What it does |
| --- | --- |
| `locationTracker.py` | Map and tile from `GAME_STATE`'s `map_bank`/`map_number` and RAM x, y. |
| `pathfinder.py` | Multi-map A* plus semantic routing: `planToLandmark`, `planToObjectCategory` (nearest Pokemon Center, ...), `planToItem`, `planToCatch` (nearest tile where a species can be met). Handles object *approach* (stand adjacent + face), HM/badge-gated obstacles, and `@return` exits via a warp stack. |
| `navigator.py` | The LLM-facing closed loop: `goTo` / `goHeal` / `goCatch` / `collect`. Takes one step, re-observes, and replans on drift; reports battles/dialog as interruptions. `goCatch` also paces the encounter terrain once it arrives. |
| `encounterExtractor.py` | Reads wild-encounter tables straight from the ROM into `encounterData/romEncounters.json`, keyed by `(bank,number)`. The pathfinder reads that file. |
| `trainerExtractor.py` | Reads every trainer NPC and its trainer id from the ROM. `harness/rommaps.py` uses its ROM reader and script decoder. |

## Wild encounters

The game keys its encounter tables by `map_bank`/`map_number`, so a table belongs
to a **map**, not to a patch of grass. Map names are `bank-number-Name`, so a
map's table is looked up in `encounterData/romEncounters.json` by its name.

Where on the map an encounter can fire is derived from the grid:

* **grass** — the map's `tall_grass` tiles if it has any, otherwise its plain
  `walkable` floor. That second branch is what makes caves work.
* **water** — the map's `water` tiles (needs `surf`).
* Tiles with no mutually reachable neighbour of the same kind are dropped. A
  reroll steps back and forth, so a lone tile is useless — and requiring the
  partner to be encounter terrain too keeps a reroll beside a ledge from hopping
  down it.

`fishing` and `rocksmash` are not routable yet (they need an item/interaction the
navigator doesn't model); species reachable only that way are still indexed so
`planToCatch` can say why it can't get them.

## Coordinates

The tile grid is `tiles[row][col]`; all coordinate *points* are `[col, row]`
(matching the pathfinder). The `items`/`objects` dict keys are `"row,col"`.
