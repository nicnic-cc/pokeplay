# Architecture

This page shows the box's processes, the path of one turn through the code, and what restarts what. How to start the box: [running.md](running.md). The modules one by one: [harness.md](harness.md).

## The box

One container runs everything but the model. `deploy/start.sh` starts each process in turn.

```mermaid
flowchart LR
  subgraph box["the box (one container)"]
    xvfb["Xvfb :99<br/>virtual display"]
    subgraph mgba["mGBA (mgba-qt)"]
      server["mgba_server.lua<br/>:54321 RAM, taps, frames"]
      saves["savestate.lua<br/>:54322 SAVE / LOAD"]
      speed["textspeed.lua<br/>text speed on Fast"]
    end
    runner["harness/run.py<br/>the runner<br/>control API :8091"]
    live["web/live.py<br/>dashboard and game screen :8090"]
    data[("/data<br/>run.jsonl, memories.json,<br/>milestones.jsonl, states/")]
  end
  host["model host<br/>Ollama or llama-server"]
  browser["your browser"]

  mgba -- draws on --> xvfb
  runner -- reads RAM, taps --> server
  runner -- saves, loads --> saves
  runner -- report and screenshot --> host
  runner -- writes --> data
  live -- grabs frames with ffmpeg --> xvfb
  live -- reads --> data
  live -- pause, request, notes, hold --> runner
  live -- presses --> server
  live -- save, load --> saves
  browser -- polls --> live
```

- **Xvfb** is the screen mGBA draws on. The box has no real display.
- **mGBA** runs the ROM and loads three Lua scripts. It is built from a development commit, for its `--script` flag. `mgba_server.lua` moves bytes and taps buttons. `savestate.lua` writes and loads states in `/data/states`. `textspeed.lua` keeps the game's text speed on Fast, so a text box has printed by the time the screenshot is taken.
- **The runner**, `harness/run.py`, plays the game on a thread. It serves the control API on 127.0.0.1:8091, inside the box only. It starts only when `MODEL` and `MODEL_HOST` are set.
- **The model host** runs outside the box. The runner sends it one request per turn, plus one per request typed on the page, which the same model judges as the referee.
- **The page**, `web/live.py`, is the box's main process. It serves the dashboard and the game screen on :8090. The dashboard polls it, since it has no WebSocket. ffmpeg grabs the screen only while someone watches, and stops 10 s after the last page leaves.

## A turn

`harness/player_ai.py` plays one turn. The runner then waits 1.5 s and plays the next.

1. The harness reads the game. It reads one snapshot of the game's memory through `game.py`, adds the ROM's map data from `rommaps.py`, and takes the screenshot.
2. The harness writes the report. `observation.py` turns the snapshot into the text the model reads. Its blocks: [harness.md](harness.md#the-report).
3. A safety net can fire here. Some nets act in place of the model, and then the model gets no call this turn: [harness.md](harness.md#the-safety-nets).
4. The harness asks the model. `brain.py` sends the system prompt, the report and the screenshot as a fresh request. `commands.py` parses the reply's `THINK:` and `ACTION:` lines. If the reply has no usable command, or one the report did not offer, `brain.py` asks again, up to 2 times.
5. The harness runs the command. `actions.py` turns the command into taps. How a walk goes: [maps.md](maps.md#how-a-walk-goes).
6. The harness records the turn. The walking goal is kept for the next turn (`pursuit.py`). The memory is saved to `memories.json`, and one line goes to `run.jsonl`.

The runner also autosaves every 25 turns and on a trainer battle's first turn. `milestones.py` writes a line to `milestones.jsonl` on each badge, Pokédex addition and blackout.

## What restarts what

| Change or event | What restarts | What the game does |
|---|---|---|
| The runner crashes or loses the model | `deploy/start.sh` restarts the runner after 5 s, longer if it keeps dying | keeps running |
| Code in `harness/` changed | the runner, by hand | keeps running |
| `web/live.py` or a Lua script changed | the whole box, by hand | boots the ROM fresh, then the runner loads the newest state |
| The image was rebuilt | the whole box, recreated | as above |
| `POST /stop` | nothing: the runner stays stopped until the box restarts | keeps running |
| A wrong ROM | nothing: the runner exits with code 3 and is not restarted | keeps running without a player |

The commands for each restart: [running.md](running.md#restart).

A runner restart keeps `memories.json`. It loses the recent moves and any request from the page. Only the runner's first start after a box boot loads the newest state, because a later load would roll the live game back.

## Why this shape

- **The game is read from RAM, never from the picture.** RAM says exactly what the screen shows, so the harness never guesses. The screenshot goes to the model only.
- **The model runs outside the box.** A model host needs a GPU and its own memory, and one host can serve several boxes.
- **The emulator and the runner are separate processes.** A crashed or restarted runner leaves the game running, so a code change costs a 30 s runner restart. The game does not reboot.
