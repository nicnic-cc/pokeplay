# pokeplay

pokeplay is the harness around a local model that plays Pokémon LeafGreen. Each turn it reads the game from the emulator's memory, writes the model a short report and runs the one command the model sends back.

## Layout

The box's processes and a turn's path: [docs/architecture.md](docs/architecture.md). The modules in `harness/`: [docs/harness.md](docs/harness.md).

## Checks

- **Tests** run in the test boxes, as [docs/testing.md](docs/testing.md#test-boxes) shows. Each test file's docstring says what it covers.
- **Lint** every Python change from the repo root: `uvx ruff@0.17.2 check`. Its settings are in `ruff.toml`.
- **Type-check** the touched files with pyright against a venv holding the Dockerfile's packages, or every import of them reads as an error. Make it once with `uv venv --managed-python <dir> && uv pip install --python <dir>/bin/python ollama pytest numpy opencv-python-headless` (the image has the last two from Debian), then run `uvx pyright --pythonpath <dir>/bin/python <files>`.

## Rules

*None yet. Rules for agents and contributors working in this repo go here.*

@.agents/local/AGENTS.md
