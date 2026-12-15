# The harness

The harness is the code in `harness/` that reads the game, writes the model's report and runs its commands. How a turn flows through it: [architecture.md](architecture.md#a-turn).

## The modules

`player_ai.py` holds the turn. The other modules each do one part of it.

| Module | What it does |
|---|---|
| `run.py` | The play runner and its control API |
| `brain.py` | The model client: the system prompt and the call to Ollama or llama-server |
| `observation.py` | The report the model reads each turn |
| `commands.py` | The command table and the reply parser |
| `actions.py` | Runs one parsed command against the game, with the tap and wait timings |
| `matching.py` | Matches the model's words against the names on offer |
| `pursuit.py` | The walking goal that outlives its turn |
| `stuck.py` | The repeat, oscillation, same-words and same-step facts, for `/status` and the report's NOTE |
| `heal.py` | Whether a nurse is worth the walk: the HEALING block |
| `battle_ram.py` | Battle and bag reads from RAM |
| `battle/` | The damage calculator, move learning and the ROM's battle data |
| `dialog.py` | Text boxes: what they say and what they wait on |
| `menus.py` | Any list menu up (PC, START, shop, YES/NO), its lines and the cursor's |
| `offmap.py` | The title, intro and blackout screens, which are not the map |
| `npcs.py` | People on screen, from the game's object table. `sprites.json` names each sprite id. |
| `follow.py` | Walks to where a person on screen stands, or beside a thing or sign |
| `evolve.py` | Which party member an evolution stone evolves |
| `teach.py` | `teach`: who can learn a TM or HM, and the taps through the bag |
| `notes.py` | The model's notes, each with when, where and under which goal it was written |
| `objectives.py` | The objectives, their conditions and the model's memory |
| `milestones.py` | Badge, catch and blackout events, written to `milestones.jsonl` |
| `locationTracking/` | The navigator and pathfinder that plan and walk |
| `tiles.py` | What stops a step (wall, ledge, water, barrier, sign), the screen as text, each map's warps, objects and signs |
| `rommaps.py` | The planner's grids, objects, items and connections for every map, from the ROM |
| `atlas.py`, `tileart.py` | The dashboard's world atlas and its tile art |
| `emulator_lock.py` | The one lock the page and the tests take, so a save or press never lands on a test's game |
| `savestate.py` | One SAVE or LOAD to the save-state script |
| `game.py`, `mGBA/mgba_client.py` | One snapshot of RAM, and the text table for Gen 3 text |

The data files come from [pokefirered](https://github.com/pret/pokefirered): `mapnames.json`, `sprites.json`, `sign_words.json` (built by `sign_words.py`) and `flag_ids.json` (built by `flag_ids.py`). Where the game's memory is read: [game-memory.md](game-memory.md). The map data: [maps.md](maps.md).

## The report

The system prompt says the model plays LeafGreen from a screenshot and a report. It should prefer the tools, work toward the objective and answer as `THINK:` then `ACTION:`.

The report's blocks, in order. A block shows only when it has something to say.

1. The turn number.
2. A request from the person watching, for 10 turns, once the referee finds it can be done.
3. The objective: what to do, a hint, when it counts as done, what comes after, recent finished goals, then the notes.
4. What covers the screen: the naming keyboard, a full-screen menu, a text box, a YES/NO question or a list menu. A text box is quoted word for word.
5. What the last closed text box said, for 5 turns.
6. Where you are: map, tile, money and badges, or the battle. On a warp, what it is, where it leads and the step that takes it. In the Safari Zone, its steps and balls left.
7. In battle: a damage table for each move, the calculator's pick, whether the foe is worth catching, the party and the bag. A new move to learn replaces the table. A Safari battle shows its own menu.
8. On the map: the screen as a text grid, the people and things near you, and the party. Then medicines and PP items, healing advice, the nearest places, and an unfinished walk.
9. NOTE: the harness's warnings, such as a repeated action or a loaded save.
10. The last 6 actions in this context with their results. In battle, also the last 3 from the map.
11. The commands that work in this context, and only those.

## The commands

- Anywhere: `press <button> [times]`, `note`, `unnote`, `check <trainer>`, `wait`.
- On the map: `move`, `goto <place>`, `talk [person]`, `examine [thing]`, `heal`, `train [member]`, `train team <level>`, `catch <species>`, `collect <item>`, `bag <item> [pokemon]`, `teach`.
- In battle: `use <move>`, `switch <pokemon>`, `bag [item] [move]`, `run`. In a Safari battle, only `bag` and `run`.
- On a prompt: `forget <move>` or `keep` for a new move, `name <text>` on the keyboard, `yes` or `no`, `pick <line>` in a list menu.

`train [member]` puts the lead back after the battle. `train team <level>` levels each member under that level in turn. Each command's grammar: `MANUAL_HELP` in `player_ai.py`.

## What the model is not told

The model should know only what a player could know.

- **Where the objective is.** The places list is the nearest by steps, so `goto` cannot walk the game for the model.
- **The way round a blocked step.**
- **Places the story has not opened.** An objective hides them, since each would be a dead end.
- **Harness words dressed as game text.** "It says:" quotes only the game. The harness's own sentences go to NOTE.
- **Commands outside the context.** A battle command on the keyboard would type into it, so it is not listed and is refused.
- **Whether an objective is done.** The harness reads that from RAM, so it never asks the model.

## The walking goal

`goto`, `catch`, `train`, `collect` and `heal` set a walking goal that outlives its turn (`pursuit.py`). An arrival or a heal ends it. An interruption, a battle or a block keeps it. The report shows an unfinished walk, so the model can go on with it or drop it. `catch` and `train` end only by their battle, since that is their point.

## The safety nets

The model has no chat history, so a stuck model repeats itself. These nets keep a run moving:

- If a full-screen menu stays up for more than 5 turns, the harness presses B itself, with no model call.
- If a reply holds no usable command, the harness asks again, up to 2 times. Then, off the map, it presses A on a text box. Elsewhere it waits. It never presses A on the naming keyboard, where the cursor may sit on OK.
- If the same command runs 3 times with no change, or two commands undo each other, a NOTE says so. It names the exits the model can walk to.
- If the model repeats the same words or gets the same refusal again and again, a NOTE says so (`stuck.py`).
- If 40 turns on one objective bring no new map, the report asks for a note on what the model tried.
- If the runner crashes, `deploy/start.sh` restarts it.

## Objectives

`harness/objectives.json` is a hand-written, ordered list of story goals. Each has an `id`, a `title`, a `detail`, a `hint`, a `completion` sentence and a `done` condition. Optional keys are `skip_if`, `places`, `route`, `foes`, `trainer` and `reopens`.

A condition is a small JSON fact about RAM, such as `{"has": "OAK'S PARCEL"}` or `{"flag": "FLAG_GOT_HM01"}`. Conditions combine with `all`, `any` and `not`. The whole language and each key: the docstring of `harness/objectives.py`.

Objectives use conditions because a model asked whether it is done declares victory. RAM says plainly whether you have the parcel.

To check objectives against a running game, run inside the box: `docker exec -w /app pp python3 objectives.py list`.

## The memory

`memories.json` holds what the model keeps across turns and runs. A Load puts the game back to an earlier moment, so each part of the memory follows one rule. The rules live in `harness/objectives.py`.

| Part of the memory | On a Load |
|---|---|
| Who the trainer is | Kept. A different trainer in the game wipes the whole memory. |
| How far the story has got: the objective and the goals finished | Rebuilt from the game's memory |
| What the model has seen: maps visited, people talked to | Kept |
| The walking goal, the fight start, the last heal | Cleared |
| The model's notes and lost battles | Those after the save's time are dropped. Notes a person wrote are kept. |
| The turn count | Set to the save's turn |

The recent moves live only in the runner's memory, so a runner restart loses them. The model's notes stay in the report until newer ones push them out, and the report shows the last 6. A person can add, edit and drop notes on the page or through [the control API](control-api.md).
