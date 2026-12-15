# Reading the game

pokeplay never reads the game from the picture. The harness reads the emulator's memory and the ROM, and the screenshot goes only to the model. This page says what the harness reads and why the picture would mislead it.

## What it reads

From the game's memory, each turn:

- the party, the bag, money, badges, the map and the player's tile
- the battle: both sides, their moves and HP, and which menu or question is up
- the story flags and variables the game saves, which say how far the story has got
- whether a text box is up, what it says, and whether it waits for A or a YES/NO answer
- any list menu on screen, its lines and the line under the cursor
- the people on screen, where each stands and which way each faces
- whether the game shows the title, the intro or a blackout screen instead of a map

From the ROM: every map's layout, the wild Pokémon on each, the moves and learnsets, and the trainers' teams.

## Why not the picture

The picture runs behind the game's own state, and it hides much of it.

- A screen change shows only after its fade. A menu opened by a tap is not on the picture for a moment.
- Text prints letter by letter. A box that is still printing looks unfinished, so a picture of it would cut the message.
- A menu's words are pixels on screen. The harness reads them back by matching the game's own font, which it takes from the ROM.
- Some screens drop every button press until their text has printed. The harness waits for the game to be ready before it taps, so no press is lost.
- A battle message can run over several pages. The harness reads the whole message and knows which page is up.

Waits in the harness count the game's frames, not seconds. So a slow machine gives the same result as a fast one.

## One version of the game

pokeplay plays only LeafGreen (U) v1.1, and the runner checks the ROM before it starts: [running.md](running.md#the-rom-check). Another version keeps its data at other addresses.

To port pokeplay to another version, every address must be measured again. They sit in `harness/mGBA/addresses.json`, `harness/mGBA/screens.json` and the modules that read them.

## Names from the decomp

The story flags, variables, map names and sign words take their names from [pret/pokefirered](https://github.com/pret/pokefirered), the community's rebuilt source of FireRed and LeafGreen. An objective in `harness/objectives.json` can test any flag or variable by that name: [harness.md](harness.md#objectives).
