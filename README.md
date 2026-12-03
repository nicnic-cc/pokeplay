# pokeplay

A local model (30B or smaller, through Ollama) plays Pokémon LeafGreen from your own ROM. A web page shows the live game screen, the model's thinking, the command it chose and its result. You can pause it, ask it for something, save and load states, or play by hand. The model keeps what it learned across runs.

## How a turn works

1. The harness reads the game from the emulator's memory and from the ROM, and takes a screenshot.
2. It writes a text report of what the model needs this turn.
3. It sends the model a fresh request: the system prompt, the report and the screenshot.
4. The model answers with one `THINK:` line and one `ACTION:` line.
5. If the reply has no usable command, or one the report did not offer, the harness asks again, up to 2 times.
6. The harness runs the command. A walk goes one tile at a time, and each step is checked against the position in RAM.
7. The harness records the turn: the model's memory file, and one line in the run log that the page reads.
8. It waits 1.5 s and starts the next turn.

Safety nets keep a stuck run moving. When a full-screen menu such as the party, bag or Pokédex stays up for more than 5 turns, the harness presses B itself. A crashed runner is restarted by `deploy/start.sh`.

## The game is read from memory, not pixels

The model gets the screenshot as an image every turn. The harness never reads game state from it.

From RAM, each turn:

- the party, bag, money, badges, map, position and battle Pokémon
- the game's story flags and variables
- whether a text box is up, what it says, and whether it waits on a YES/NO question
- any list menu's lines and the cursor's line, matched against the game's font from the ROM
- the people and things on screen, with the tile each stands on and the way it faces
- whether the game is on the title, intro or blackout screen rather than a map

From the ROM:

- every map's walls, ledges, water, barriers, warps, signs, items, people and connections
- wild-encounter tables, moves and learnsets

Walks are planned on the ROM's map data, with no hand-made maps. The story flags from RAM decide which people and barriers are there. Battle advice comes from a damage calculator fed by RAM. An objective is marked done when RAM says so, never because the model says so.

## What the model keeps across turns and runs

The model has no chat history. Each turn is a fresh request, so everything it remembers reaches it as text in the report.

- `memories.json` (in `.data/`) is saved every turn. It holds who the trainer is, how far the objective has got, the notes, the maps walked and the harness's bookkeeping. Every key and what a Load does with it: `Memory.SCHEMA` in `harness/objectives.py`.
- The model writes notes with `note` and drops them with `unnote`. Each note has a stable id, its time, map and the objective it was written under, and stays in the report until newer ones push it out. The report shows the last 6.
- You can add, edit and drop notes in the MEMORY panel's NOTES tab, or through the control API: `GET /notes` and `POST /notes/add`, `/notes/edit`, `/notes/drop`.
- [`objectives.json`](harness/objectives.json) is a hand-written, ordered list of story goals. Each has a title, detail, hint, a done condition checked in RAM, and places to hide from the model.
- Savestates go to `.data/states/`: an autosave every 25 turns and on a trainer battle's first turn, plus Save on the page.
- The recent moves (actions and their results) live only in the runner's memory.

What survives what:

- `Memory.SCHEMA` is the one per-key rule for a Load.
- A runner restart keeps `memories.json`. It loses the recent moves and any request from the page.
- A box restart boots the ROM and loads the newest savestate.
- A Load on the page clears the recent moves and the fight start, cuts the log and lost battles back to the save's time, drops the model's later notes, and rebuilds progress from RAM. The model gets a one-time NOTE about it.
- A different trainer id in the game wipes the memory.
- `deploy/fresh-run.sh` loads the bedroom state and moves the old memory to `.data/old-<time>/`.

## What the model is shown each turn

The system prompt says it plays LeafGreen from a screenshot and a report. It should prefer the tools, work toward the objective and answer as `THINK:` then `ACTION:`.

The report's blocks, in order. A block shows only when it has something to say.

1. The turn number.
2. A request from the person watching, for 10 turns, after a referee model checks that it can be done.
3. The objective: what to do, a hint, when it counts as done, what comes after, recent finished goals, then the notes.
4. What covers the screen, if anything: the naming keyboard, a full-screen menu, a text box quoted word for word, a YES/NO question or a list menu.
5. What the last closed text box said, for 5 turns.
6. Where you are: map, tile, money and badges, or the battle. Standing on a warp, which the grid's `@` hides: what it is, where it leads and the step that takes it. In the Safari Zone, its steps and balls left.
7. In battle: a damage table for each move, the calculator's pick, whether the foe is one to catch or a species already caught, the party and the bag. When a new move is offered, a block for that replaces the table. A Safari battle shows its own menu instead.
8. On the map: the screen as a text grid of tiles, the people and things near you, and the party. Then the bag's medicines and PP items, healing advice, the nearest places to walk to, and an unfinished walk.
9. NOTE: the harness's warnings, such as a repeated action, a stuck model or a loaded save.
10. The last 6 actions of this context with their results. In battle, also the last 3 from the map.
11. The commands that work in this context, and only those.

The commands, by context:

- Anywhere: `press <button> [times]`, `note`, `unnote`, `check <trainer>`, `wait`.
- On the map: `move`, `goto <place>`, `talk [person]`, `examine [thing]`, `heal`, `train [member]` (the lead from before goes back after the battle), `train team <level>` (levels each member under it in turn), `catch <species>`, `collect <item>`, `bag <item> [pokemon]` (a medicine, a PP item or an evolution stone, `bag <item> [move]` for an ETHER).
- In battle: `use <move>`, `switch <pokemon>`, `bag [item] [move]` (the move for an ETHER), `run`. In a Safari battle only `bag` (`bag safari ball`, `bag bait`, `bag rock`) and `run`.
- On a prompt: `forget <move>` or `keep` for a new move, `name <text>` on the keyboard, `yes` or `no`, `pick <line>` in a list menu.

## What it is deliberately not told

- Where the objective is. The places list is the nearest by steps, so `goto` cannot walk the game for the model. The objective's trainer keeps a slot, untagged.
- The way round a blocked step.
- Places an objective hides, because a place the story has not opened would be a dead end.
- Harness words dressed as game text. "It says:" quotes only the game, and the harness's own sentences go to NOTE.
- Commands outside the context. A battle command on a keyboard screen would type into the keyboard, so it is not listed and is refused.
- Whether an objective is done. The model is never asked, because the harness reads it from RAM.

## Running it

1. Put your own LeafGreen (U) v1.1 ROM in `rom/`. It is git-ignored: never commit one. The runner refuses any other version, since the RAM addresses were measured on v1.1.
2. Build the box from the repo root: `docker build -t pokeplay-test deploy`.
3. Run it with your ROM and an Ollama host. Ollama runs outside the box.

   ```
   docker run -d --name pp -p 8090:8090 -v $PWD:/repo -v $PWD/.data:/data \
     -e ROM="/repo/rom/<file>.gba" -e MODEL=<model> \
     -e OLLAMA_HOST=http://<host>:11434 -e LP_NUM_THREADS=1 pokeplay-test
   ```

4. Open http://localhost:8090 for the dashboard.

Without `MODEL` and `OLLAMA_HOST` only the emulator runs.

## Credit

The harness began as a fork of [zeetwii/aiPlaysPokemon](https://github.com/zeetwii/aiPlaysPokemon), from the AI Village. Its license stays in [harness/LICENSE](harness/LICENSE). The page under `web/dashboard/` comes from [NousResearch/pokemon-agent](https://github.com/NousResearch/pokemon-agent), MIT, with its license in [web/dashboard/LICENSE](web/dashboard/LICENSE).
