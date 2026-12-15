# Running pokeplay

How the parts fit together: [architecture.md](architecture.md).

## What you need

- Docker. The box is one container with a virtual display, the emulator, the runner and the web page.
- Your own LeafGreen (U) v1.1 ROM. Put it in `rom/`.
- A model host outside the box: [Ollama](https://ollama.com), or llama.cpp's `llama-server`. The box only sends requests to it.

### The ROM check

Every RAM address and screen id the harness reads was measured on LeafGreen (U) v1.1. So `harness/run.py` reads the ROM's header before the first turn. The header must name LeafGreen (game code `BPGE`) at version 1.

If the header does not match, the runner exits with code 3. `deploy/start.sh` then prints `runner refused the ROM, not restarting`. Only the emulator and the page keep running.

### The model

The model reads a text report and a screenshot each turn. So it must take images, unless you set `NO_IMAGE=1`. The same model is also the referee for requests typed on the page.

- Ollama: set `MODEL` to a tag from `ollama list`, and `MODEL_HOST` to the server's URL.
- llama-server: set `MODEL_API=llama-server`, and point `MODEL_HOST` at the server's OpenAI API. Start the server with `--swa-full`. Each turn then reuses the unchanged prompt prefix the box sends again.

In my testing, `gemma4:12b-it-qat` did best on llama-server with these settings. Replace the two paths with the model's GGUF file and its vision projector:

```
llama-server --model <model>.gguf --mmproj <mmproj>.gguf \
  -c 8192 --swa-full -np 1 --cache-type-k q8_0 --cache-type-v q8_0 \
  --flash-attn on -b 1024 -ub 1024 --no-jinja --chat-template chatml \
  --host 0.0.0.0 --port 11434
```

Why llama-server: Ollama drops the cached prompt for Gemma 4's sliding-window layers, so every turn reads the whole prompt again.

## Start the box

Build the image from the repo root:

```
docker build -t pokeplay-test deploy
```

The build compiles mGBA from source, so the first one takes several minutes.

Then start the box. Replace `<file>` with your ROM's file name, `<model>` with the model tag, and `<host>` with the model host:

```
docker run -d --name pp -p 8090:8090 -v "$PWD":/repo -v "$PWD/.data":/data \
  -e ROM="/repo/rom/<file>.gba" -e MODEL=<model> \
  -e MODEL_HOST=http://<host>:11434 -e LP_NUM_THREADS=1 pokeplay-test
```

Open http://localhost:8090 for the dashboard. Without `MODEL` and `MODEL_HOST`, only the emulator and the page run. You can play by hand and save states, but not load them.

If the model host runs on the same Linux machine as Docker, add `--add-host=host.docker.internal:host-gateway` and use `http://host.docker.internal:11434`. Docker Desktop on macOS and Windows knows that name without the flag.

### The first run

With no saved state, the game starts from the title screen. The model then plays the intro, the naming screens included. When the runner autosaves: [architecture.md](architecture.md#a-turn).

## Settings

`deploy/start.sh` reads these. Only `ROM` is required.

| Variable | What it does |
|---|---|
| `ROM` | Path of the `.gba` file inside the box, such as `/repo/rom/<file>.gba`. Quote it if the name has spaces. |
| `MODEL` | The model's name on the host. With `MODEL_HOST`, it starts the runner. |
| `MODEL_HOST` | The model host's URL. |
| `MODEL_API` | `ollama` (the default) or `llama-server`. |
| `THINK` | `low`, `medium` or `high`. It lets a thinking model reason at that effort. Leave it out for a model without thinking. |
| `NUM_PREDICT` | The cap on reply tokens, thinking included. |
| `NO_IMAGE` | Any value sends the report without the screenshot. |
| `SCRIPT` | The emulator's main Lua script. The default is `/app/mGBA/mgba_server.lua`. |

The web page reads three more, each with a default under `/data`: `LOG` (`run.jsonl`), `MEMORIES` (`memories.json`) and `STATES` (`states/`). The save-state script reads `STATES` too.

`LP_NUM_THREADS=1` is not pokeplay's own. With no GPU, mGBA draws through llvmpipe, which runs 8 threads by default. One thread cuts mGBA's CPU by about a quarter.

Thinking models can run out of tokens. Qwen with `THINK=medium` and `NUM_PREDICT=4000` hit the cap on 73% of calls in a measured run on 2026-11-02.

## Ports

| Port | Who listens | Reachable from |
|---|---|---|
| 8090 | `web/live.py`: the dashboard and the game screen | outside, through `-p` |
| 8091 | `harness/run.py`: the control API | inside the box only |
| 54321 | `harness/mGBA/mgba_server.lua`: RAM reads, writes and button taps | inside the box only |
| 54322 | `harness/mGBA/savestate.lua`: save and load states | inside the box only |

Every route on 8090 and 8091: [control-api.md](control-api.md).

The page has no login, so keep port 8090 on your own network: [control-api.md](control-api.md).

## What `.data/` holds

The box mounts `.data/` as `/data`. The runner and the page write here.

| Path | What it is |
|---|---|
| `run.jsonl` | One line per turn: map, tile, the report, the reply, the action and its result, and each model call's token counts and durations |
| `memories.json` | The model's memory, saved every turn: [harness.md](harness.md#the-memory) |
| `milestones.jsonl` | One line per badge, Pokédex addition or blackout |
| `looked.json` | What the model has already examined |
| `states/` | Savestates: autosaves, plus Save on the page |
| `screenshot.png` | The last screenshot sent to the model |
| `*.sav` | The game's own save file |
| `run-abandoned-*.jsonl` | Turns cut from `run.jsonl` by a Load. Nothing reads them, so delete them when you like. |
| `old-<time>/` | The memory a fresh run moved aside |

Each model call's durations are in nanoseconds. llama-server's milliseconds are converted. A slowdown shows in `prompt_eval_duration` (reading the prompt), `eval_duration` (writing the reply) or `load_duration` (loading the model).

## Start over

To start the model over from the bedroom with an empty memory, run this from the repo root:

```
deploy/fresh-run.sh
```

It loads the bedroom state and moves the old memory to `.data/old-<time>/`. It needs `tests/states/bedroom.ss0`, which `tests/make_states.py` makes: [testing.md](testing.md).

## Restart

What to restart depends on what changed:

- If you change code in `harness/`, restart only the runner. The game keeps running. The runner is back in about 30 s.

  ```
  docker exec pp pkill -f /app/run.py
  ```

- If you change `web/live.py` or a Lua file in `harness/mGBA/`, save a state on the page first. Then restart the box.

  ```
  docker restart pp
  ```

  The emulator boots the ROM fresh. If a model is set, the runner then loads the newest state in `.data/states/`.

- If you rebuilt the image, recreate the box, because `docker restart pp` keeps the old image. `docker rm` deletes the box's settings, so print them first:

  ```
  docker inspect pp --format '{{range .Config.Env}}{{println .}}{{end}}'
  ```

  Then run `docker rm -f pp` and the `docker run` line above with the same settings.

After a restart with a model, check that a new turn comes in:

```
tail -n 1 .data/run.jsonl
```

Success is a line with a newer `time` within about a minute.

## Troubleshooting

- **The runner keeps restarting.** `deploy/start.sh` restarts a crashed runner after 5 s. If the runner keeps dying within a minute, the wait doubles, up to 60 s. Read why with `docker logs --tail 30 pp`. A model host that is down is the usual cause.
- **The runner stopped and stays stopped.** Either the ROM was refused (see [the ROM check](#the-rom-check)), or someone sent `/stop`. Restart the box to start it again.
- **A process started with `docker exec pp sh -c '... &'` dies when the exec returns.** Start long-running work with `docker exec -d`.
- **A Load cut nothing.** A Load cuts the run log by the save file's modification time. A save copied without its time cuts nothing.
- **The box's start and the page have traps.** Comments mark each one where it bites, in `deploy/start.sh`, `web/live.py` and `web/dashboard/app.js`. Read those comments before you change these files.
