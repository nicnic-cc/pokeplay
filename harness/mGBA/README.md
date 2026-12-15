# mGBA scripts

`deploy/start.sh` loads three Lua scripts into mGBA when the box starts. Each script opens its own port inside the box.

| File | What it does |
|---|---|
| `mgba_server.lua` | Reads and writes game RAM, presses buttons and takes screenshots, on port 54321. It moves bytes only. The Python code decodes them. |
| `savestate.lua` | Saves and loads states on port 54322. The commands are `SAVE <name>` and `LOAD <name>`. The files go to `/data/states/`. |
| `textspeed.lua` | Keeps the game's text speed on Fast. Why: the harness takes its screenshot after a fixed wait, so slower text reaches the model cut off. |

The Python side:

| File | What it does |
|---|---|
| `mgba_client.py` | The client for `mgba_server.lua`. The harness imports it. Run it alone to send one command or to type commands by hand. |
| `discover.py` | Tools to read, search and compare RAM. Use them to measure an address again. |
| `screens.json` | A name for each screen id the game shows. `discover.py` reads and adds to it. |
| `addresses.json` | One measured address. No code reads it. The harness keeps its addresses in `harness/addresses.py`. |

To check that the server answers, run this inside the box:

```
docker exec -w /app/mGBA pp python3 mgba_client.py ping
```

Success is `PING: OK`. Each file's header lists all its commands.
