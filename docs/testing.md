# Testing

How to run the tests, replay one turn, hold the emulator by hand, and turn a bad live turn into a test. Running the live box: [running.md](running.md).

## Test boxes

Tests, `tests/one_turn.py` and `tests/hold.py` run in boxes `pp-test-1..N`. Each box has its own emulator, so the live game in `pp` never stops for them. `deploy/test-box.sh` starts them. `deploy/test-box.sh run tests/<file>` splits the tests across them. The script's header gives the usage. Run both from the repo root, with the image built and one `.gba` in `rom/`.

```
deploy/test-box.sh                      # start 2 boxes
deploy/test-box.sh run tests/test_tiles.py > log 2>&1
deploy/test-box.sh 0                    # remove them
```

- **A box has no `.data` mount and no model.** Tests copy states into `/data/states`, so a mounted `.data` would fill the live box's states.
- **Run two boxes, not more.** Four boxes made the whole suite slower (281 s against 180-240 s on two) and made the live game lag.
- **An idle box burns most of a core.** A box stops itself after 600 s with no `pytest`, `one_turn.py` or `hold.py` in it. Remove the boxes with `deploy/test-box.sh 0` once the run is done.
- **A rebuilt image reaches the boxes on the next `deploy/test-box.sh`,** which replaces them.
- **A Lua change reaches the boxes on `docker restart pp-test-1 pp-test-2`.** mGBA loads the `.lua` files at start, so until the restart, tests run the old Lua.
- **If a box's emulator stops, its pytest stops** and the run says so. Start fresh boxes.
- **If `pp`'s own emulator stalls during a run,** the run removes the test boxes at once.

## Which tests run on the intro states alone

`tests/states/` is git-ignored, because a savestate is game memory from the ROM. `tests/make_states.py` remakes only `intro_oak`, `intro_naming` and `bedroom` from a new game. Every other state was captured in a played game and cannot be remade.

Run it in a test box, from the repo root. A test box boots a new game, and no model presses buttons in it:

```
deploy/test-box.sh 1
docker exec pp-test-1 python /repo/tests/make_states.py
deploy/test-box.sh 0
```

Success is `saved: ['bedroom', 'intro_naming', 'intro_oak']`. The script copies the three files into `tests/states/` and replaces any older copies there.

Many tests need no state at all. They test logic with a fake game, or read only the ROM, often every map in it. A test that loads a state names it in its docstring. If that state is missing from `tests/states/`, the test skips and names the state.

`tests/test_page.py` needs the model's runner, so it runs in `pp`:

```
docker exec -w /repo pp pytest -q -p no:cacheprovider tests/test_page.py
```

## One turn: `one_turn.py`

`tests/one_turn.py` checks a change in a game scenario (a menu up, a box open) in seconds. It loads `tests/states/STATE.ss0` and plays one command as the model would. A lone button name means `press`. It prints the result and the next turn's report, then puts the live game back. `--save NAME` writes the moment after as `tests/states/NAME.ss0`.

```
docker exec -w /repo pp-test-1 python3 tests/one_turn.py bedroom goto Pallet Town
```

The command runs against an observation taken just before it. The live runner plays against the report the model read. So here, whatever moved on in between counts as already reported.

## Several commands: `hold.py`

`tests/hold.py` plays several commands in a row from one state. A holder process keeps the emulator. Separate calls play commands and save states:

```
docker exec -d pp-test-1 python3 /repo/tests/hold.py start STATE [--idle SECONDS]
docker exec -w /repo pp-test-1 python3 tests/hold.py do COMMAND...
docker exec -w /repo pp-test-1 python3 tests/hold.py save NAME
docker exec -w /repo pp-test-1 python3 tests/hold.py end
```

`end`, the idle timeout (600 s with no command) or SIGTERM put the live game back. The holder's own output goes to `/tmp/pp-hold.log`.

- **The game runs on between a command's report and `save`.** A moment that passes without A (a blackout after its last message) is gone by then, so save one command earlier.
- **Each hold has one long-lived holder, not a set of stateless calls.** It keeps the model's recent moves and pending checks across commands. It holds the test lock for its whole life, so pytest and `one_turn.py` wait. If a caller forgets `end`, it puts the live game back on the idle timeout.

## Hands on the emulator

Playing by hand on the page, and the lock each test run takes: [control-api.md](control-api.md#acting).

## From a bad turn to a test

If the live game shows a bug, rebuild the moment in a test box and pin it down with a test:

1. Find the turn in `.data/run.jsonl`. [What `.data/` holds](running.md#what-data-holds) lists what each line carries.
2. Pick the closest start: a state in `tests/states/`, or the runner's last autosave before that turn. `hold.py` loads only from `tests/states/`, so copy the autosave there from `.data/states/` under a name of its own.
3. `hold.py start` that state, then `do` the logged commands one at a time, reading each report, until the bug shows. For a single command, `one_turn.py` is quicker.
4. `save` the moment just before the command that goes wrong, then `end`.
5. Write the test against the saved state and watch it fail before the fix.

## Gotchas

- **A test that fails only now and then may be a wait on wall time.** An emulator behind real time outlasts such a wait, so waits count game frames (`gametime.py`). Why: a slow box must not fail a test that a fast one passes.
- **In tests too, a wait on the game uses `gametime.sleep` or `gametime.deadline`.** Only a wait on the runner, the page or the model stays wall time, marked `# noqa: TID251` with why. Ruff's TID251 (`ruff.toml`) fails any other `time.sleep`, `time.time` or `time.monotonic` under `tests/`.
- **To reproduce a wall-time failure, load a box, run the test there, then `docker exec pp-test-1 pkill yes`.** The nurse test passed 13 runs without load and failed 3 of 3 with it:

  ```
  docker exec -d pp-test-1 timeout 900 sh -c 'yes >/dev/null & yes >/dev/null'
  ```
