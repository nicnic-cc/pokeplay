# The control API

Two servers take calls: the page, `web/live.py`, and the runner, `harness/run.py`. Only the page is reachable from outside the box, and it forwards some calls to the runner. [running.md](running.md#ports) lists their ports.

The box is meant for your own network. Anyone who can reach port 8090 can pause the game, load a state and write the model's notes. Never expose that port to the internet.

## Calling the runner

The box has no `curl`. To call the runner from outside, use the box's Python. Put the path last. `/status` and `/notes` are GETs, and every other path is a POST:

```
docker exec pp python3 -c "import sys, urllib.request as u; p = sys.argv[1]; print(u.urlopen(u.Request('http://127.0.0.1:8091' + p, None if p in ('/status', '/notes') else b''), timeout=5).read().decode())" /status
```

Success prints the runner's status as JSON. For a call with a body, use the page's copy of that call, below.

## The runner, on :8091

Each POST answers with the runner's status, like `GET /status`.

| Route | What it does |
|---|---|
| `GET /status` | Whether it is paused, held or busy, the turn, the request and its verdict, and the stuck counts |
| `POST /pause` | Pauses after the turn in flight. A pause during a hold outlasts the hold. |
| `POST /resume` | Plays on. While held, it answers 409. |
| `POST /stop` | Stops the runner for good. `deploy/start.sh` does not restart it. |
| `POST /clear` | Drops the request from the person watching |
| `POST /request` | Takes `{"text": ...}`: a request the referee judges, then shows in the report for 10 turns |
| `POST /loaded` | Takes `{"name": ...}` after a state load. Between turns only, else 409. |
| `POST /hold` | Pauses the runner for a save, a load or a test |
| `POST /release` | Ends a hold. It resumes only if the runner was playing at `/hold` and no `/pause` came since. |
| `GET /notes` | The model's notes |
| `POST /notes/add`, `/notes/edit`, `/notes/drop` | Change a note, see [Notes](#notes) |

A Load sends `/loaded`. Then the model is told about the load. Its recent moves and unfinished walk are dropped, and its progress is rebuilt from the game. The run log and the model's later notes are cut back to the save's time. The cut log lines move to `run-abandoned-*.jsonl`.

Each test run holds the runner too: pytest, `tests/one_turn.py` and `tests/hold.py`. If a hold is already up, the page joins it and takes no hold of its own. While held, `/status` says `"held": true`.

## The page, on :8090

Every call below runs from the machine that runs Docker. Success is a JSON reply with no `error` key.

### Reading

| Route | What it gives | Call |
|---|---|---|
| `GET /` | The dashboard | open http://localhost:8090 |
| `GET /frame.png` | The game screen's next frame | `curl -so frame.png localhost:8090/frame.png` |
| `GET /state` | The game state from RAM, as the dashboard shows it | `curl -s localhost:8090/state` |
| `GET /turns` | The last turns of the run log. `?since=<time>` gives only newer ones. | `curl -s localhost:8090/turns` |
| `GET /report` | The report the model read on one turn. It takes the turn and time a `/turns` entry gives, since a Load repeats turn numbers. | `curl -s 'localhost:8090/report?turn=<turn>&time=<time>'` |
| `GET /memories` | `memories.json` | `curl -s localhost:8090/memories` |
| `GET /notes` | The notes, as the MEMORY panel lists them | `curl -s localhost:8090/notes` |
| `GET /status` | The runner's status, forwarded | `curl -s localhost:8090/status` |
| `GET /control` | `running`, `paused` or `stopped`, the last for an unreachable runner | `curl -s localhost:8090/control` |
| `GET /objectives` | The objectives and which are done | `curl -s localhost:8090/objectives` |
| `GET /milestones` | Badges, Pokédex additions and blackouts | `curl -s localhost:8090/milestones` |
| `GET /atlas` | The outdoor world, one character per tile | `curl -s localhost:8090/atlas` |
| `GET /games` | The saved states you can load | `curl -s localhost:8090/games` |
| `GET /games/current` | The game being played | `curl -s localhost:8090/games/current` |

`/atlas/map/<bank>/<number>.webp` and `/atlas/border/<bank>/<number>.png` serve a map's art from your ROM, for the atlas.

### Acting

| Route | What it does | Call |
|---|---|---|
| `POST /control` | Takes `{"state": "running"}` or `{"state": "paused"}` | `curl -s -d '{"state": "paused"}' localhost:8090/control` |
| `POST /pause`, `/resume`, `/clear` | Forwarded to the runner | `curl -s -X POST localhost:8090/pause` |
| `POST /request` | Takes `{"text": ...}`, then waits up to 120 s for the referee | `curl -s -d '{"text": "catch a Pidgey"}' localhost:8090/request` |
| `POST /press` | Takes `{"button": ...}`: `up`, `down`, `left`, `right`, `a`, `b`, `start` or `select` | `curl -s -d '{"button": "a"}' localhost:8090/press` |
| `POST /games/new` | Saves a state. `{"name": ...}` takes letters, digits, `_` and `-`. A blank name becomes the place and time. | `curl -s -d '{"name": "before_brock"}' localhost:8090/games/new` |
| `POST /games/<name>/load` | Loads a saved state. It needs the runner, which must hear of the load, so it fails in a box with no model. | `curl -s -X POST localhost:8090/games/before_brock/load` |

- **A press pauses the model.** The first press waits out the turn in flight, and the runner stays paused until Resume. The model is not told about hand presses. Its next report shows the game as it is, but its recent moves leave them out.
- **A save or a load holds the runner** and waits out the turn in flight. A load then sends `/loaded`.
- **A test run locks the emulator.** While pytest, `one_turn.py` or `hold.py` runs, the page's save, load and presses answer 409. Each test run loads the live game back when it ends. The page's own save, load and presses take the same lock, so a test that starts meanwhile waits.
- If the referee gives no verdict in 120 s, the page answers 504 and the request stays pending. The page never treats that as an accept.

## Notes

The runner holds `memories.json` in memory and saves over it each turn. So a hand edit to the file is lost. Use these calls:

| Route | Body |
|---|---|
| `POST /notes/add` | `{"text": ...}` |
| `POST /notes/edit` | `{"id": ..., "text": ...}` |
| `POST /notes/drop` | `{"id": ...}` |

`GET /notes` lists each note with `id`, `text`, `turn`, `time`, `place` and `visible`. `visible` marks the notes the report shows. Take the ids from there. The dashboard's MEMORY panel, NOTES tab, makes the same calls.

```
curl -s -d '{"text": "The guard wants a drink."}' localhost:8090/notes/add
```

- **The runner applies a write between turns,** also while paused. The reply says `"state": "applied"` once the change landed, else `"state": "queued"`.
- **Each applied change** adds a `note-change` line to `run.jsonl`.
- **An edit keeps the note's place.** Its turn, time, map and position in the list stay as they were.
- **A person's notes survive a Load.** The report never marks who wrote a note.
