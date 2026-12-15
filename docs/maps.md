# Maps and walking

Every walk is planned on the ROM's own map data. No map in pokeplay is drawn by hand. This page says what the planner knows, what changes in play, and what the model is told when a walk stops.

Why the ROM: hand-made maps mixed with the ROM's coordinates broke doors and counters.

## What the planner knows

The planner builds a grid for each of the ROM's 425 maps. For each tile it knows whether a step can enter it, and from which side.

- walls, ledges, water and one-way barriers
- warps: doors, stairs, cave mouths and the pads that teleport
- the connections where one outdoor map runs into the next
- signs, item balls and the people who stand in the way
- the tiles that move the player on their own: currents, spin arrows and ice
- the grass, water and caves where wild Pokémon appear

The player's tile comes straight from the game's memory. The planner never works out a position from the screenshot.

## What changes in play

A map is not the same all game. The planner reads the save each turn and changes its grids to match.

- People come and go with the story. A guard who blocks a road is gone once the game says so.
- A cut tree, a smashed rock or a pushed boulder changes the way through. A cut tree grows back when the player leaves the map.
- A lift goes to the floor its panel last chose.
- A sailor's ferry goes to each harbor his menu offers.
- An item ball blocks its tile until the player takes it.

## How a walk goes

`goto <place>` walks to a place on the places list. The list holds the nearest places by steps, so it never points at the objective.

A walk goes one tile at a time. After each step the harness checks the player's tile in memory. If a step does not land, the walk stops. The report then says what is in the way, such as a closed gate or a person. It never says how to get round. The model finds that out as a player would.

A walk never makes a detour to pick up an item. Picking one up is the model's choice, with `collect`. A walk crosses an item ball only when no other way is open.

## The atlas

The dashboard's MAP button opens an atlas of the outdoor world, drawn from the same ROM data. Each map sits where it joins its neighbours, with its own tile art.
