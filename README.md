# pokeplay

A 12B model running on a home machine played Pokémon LeafGreen from the title screen to the Hall of Fame. Nobody fine-tuned it for the game. The run took 45,747 turns and about 28 days of game time, and the model only got stuck in the post-game.

pokeplay is the harness around the model. Each turn it reads the game from the emulator's memory, writes the model a short report and runs the one command the model sends back. A web page shows the game screen, the model's thinking, its command and the result as they happen.

![The dashboard during a battle](docs/images/dashboard.png)

## What it does

- **A live dashboard.** The page shows the game screen and the model's thinking, command and result for each turn. It also shows the party, badges, objectives, milestones and a stuck meter that fills when the model repeats itself.
- **Hands on the game.** You can pause the model, play by hand with the arrows and A and B, and save or load a state.
- **Requests.** Type a request such as "catch a Pidgey". The same model first checks that it can be done. Then the request goes into the model's report.
- **The model's notes.** The MEMORY panel lists the notes the model wrote to itself. You can add, edit and drop them there.
- **A world atlas.** The MAP button opens the outdoor world, drawn from the ROM, with the player on it.
- **Commands that do the taps.** The model walks with `goto`, fights with `use`, and has commands to heal, train, catch, buy, teach a move and use an item. Each is offered only where it works.
- **Memory across restarts.** The model's memory and the game's autosaves survive a restart of the runner or the whole box.
- **Two model servers.** It talks to Ollama or to llama.cpp's `llama-server`, with or without the screenshot, and with an optional thinking effort.
- **A control API.** Every button on the page is also an HTTP call: [docs/control-api.md](docs/control-api.md).

## One run, with a moving harness

This was one run, not a benchmark. Gemma 4 12B played it on Ollama from 2026-10-22 to 2026-11-27. The harness changed all the way through. Whenever the model started to loop, I found the cause and changed the harness: 545 commits in five weeks. Saves were sometimes loaded from the page, and 273 turns carried a request someone typed there.

## What the model did well, and what it did badly

It played the whole story in order and beat every gym leader, the Elite Four and the Champion. Its replies were almost always usable: the harness had to ask again on 1,339 of 56,059 turns.

Its weak spots were the ones a person would notice first:

- It loops. It examined Vermilion Gym's trash cans for 228 turns and got "Nope!" each time. It bumped into the same slot machine in the Game Corner 136 times.
- It forgets. With no chat history it sees only its last 6 moves. Until the harness started asking for notes, it had written 2 of them in thousands of turns.
- It retries a lost fight as it is. After losing to Erika it healed and walked straight back at the same levels.
- It reads its objective word for word. A hint that went out of date once kept it searching for 200 turns.
- It barely catches anything. At the Hall of Fame it had 19 kinds of Pokémon, and one level 100 Venusaur carried a team mostly under level 40. The Elite Four took 11 days and 93 lost battles.

## What the harness does well, and what it does badly

The harness is good at what a program can know for sure. It reads the game's memory exactly, plans walks over all 425 maps of the ROM, and rates each move with a damage calculator. It tells the model when it repeats itself, and it decides from memory when an objective is done.

Its weak spots:

- The objectives are hand-written: 80 story goals with hints, in `harness/objectives.json`. The model leans on them hard, and the post-game ones are thin, which is where it stalled.
- Many of its rules came from cases met in play. A new screen, map or kind of battle can still trip it.
- A turn takes about 30 s, so a run takes weeks.
- It plays only LeafGreen (U) v1.1.

## Problems I had to solve

- **The picture lies.** A small model misreads screenshots, and a harness that reads the same picture makes the same mistakes. A screen also changes only after its fade, text prints a letter at a time, and a press during some text is dropped. So the harness reads every fact from memory and the ROM, and only the model sees the screenshot: [docs/game-memory.md](docs/game-memory.md).
- **The maps.** Hand-made maps broke doors and counters, so walks are planned on the ROM's maps. Those maps change in play, with cut trees, boulders, lifts and people who move with the story: [docs/maps.md](docs/maps.md).
- **Loops.** The harness counts repeated commands, two commands that undo each other, the same answer from the game and the same blocked step. It states the fact and leaves the next move to the model.
- **Memory.** After 40 turns on one goal with no new map, the report asks the model to note what it has tried. A lost fight leaves a block that compares the levels then and now.

## What the model is not told

If the harness walked the game for the model, the run would measure the harness. So each hint had to pass one test: could a player know this? The report sticks to what a player could see or remember, and the commands only spare the model the button presses.

`goto` walks to any place the model names, but the places it offers never point at the objective. When a step is blocked, the report says so and leaves the way round to the model. Each turn is a fresh request, so the model remembers only what the report carries: the objective, its own notes and its last moves. [docs/harness.md](docs/harness.md#what-the-model-is-not-told) lists the rest of what it is not told.

## How it plays

Each turn the harness reads the game and writes a text report. The model gets the report and a screenshot, and answers with one `THINK:` line and one `ACTION:` line, such as `goto Viridian City` or `use Vine Whip`. The harness runs the command, logs the turn and starts the next one. On a home machine a turn took about 30 s.

[docs/architecture.md](docs/architecture.md#a-turn) walks through a turn step by step.

## Quickstart

You need Docker, a LeafGreen (U) v1.1 ROM you own, and an Ollama or llama-server host.

1. Put the ROM in `rom/`. The runner refuses any version but v1.1.
2. Make the `.env` file that [docs/running.md](docs/running.md#start-the-box) shows.
3. Run `docker compose up -d --build`.
4. Open http://localhost:8090.

## The docs

| Doc | What it covers |
|---|---|
| [docs/running.md](docs/running.md) | What you need, the settings, ports, `.data/`, restarts, troubleshooting |
| [docs/architecture.md](docs/architecture.md) | The box's processes, a turn's path through the code, what restarts what |
| [docs/harness.md](docs/harness.md) | The modules, the report, the commands, the safety nets, the objectives, the memory |
| [docs/control-api.md](docs/control-api.md) | Every route of the runner and the page, with a call each |
| [docs/game-memory.md](docs/game-memory.md) | What the harness reads from the game, and why not from the picture |
| [docs/maps.md](docs/maps.md) | How walks are planned and what the model hears when one stops |
| [docs/testing.md](docs/testing.md) | The test boxes, `one_turn.py` and `hold.py` |

Issues and questions: [github.com/nicnic-cc/pokeplay/issues](https://github.com/nicnic-cc/pokeplay/issues).

## Credit

The harness began as a fork of [zeetwii/aiPlaysPokemon](https://github.com/zeetwii/aiPlaysPokemon), from the AI Village. Its license stays in [harness/LICENSE](harness/LICENSE). The dashboard under `web/dashboard/` began as the page of [NousResearch/pokemon-agent](https://github.com/NousResearch/pokemon-agent), and pokeplay rebuilt most of it. The original is MIT, and its license is in [web/dashboard/LICENSE](web/dashboard/LICENSE). The map names, flag names and sign words come from [pret/pokefirered](https://github.com/pret/pokefirered).

pokeplay's own code is MIT: [LICENSE](LICENSE).

> [!NOTE]
> **Built with AI help.** Coding agents wrote most of pokeplay's code and docs. I reviewed each change, watched it in the live run, and kept it or threw it out. It's a personal experiment, not a polished product or a benchmark. The AI in the game is the point: a local model plays it, and this repo is the harness around that model.
