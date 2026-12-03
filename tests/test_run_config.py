"""The full production Config run.py builds for each flag set deploy/start.sh can pass.

No emulator: deploy/test-box.sh run tests/test_run_config.py
"""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

HARNESS = Path(__file__).parent.parent / "harness"
sys.path[:0] = [str(HARNESS), str(HARNESS / "locationTracking")]
import player_ai
import run


def production(**changes):
    """What production must build with no flags, then the fields one flag set changes."""
    return replace(player_ai.Config(
        model="m", ollamaHost="h", turnDelay=1.5,
        logPath=Path("/data/run.jsonl"),
        memoriesPath=Path("/data/memories.json").resolve(),
        screenshotPath=Path("/data/screenshot.png").resolve(),
    ), **changes)


@pytest.mark.parametrize("flags, changes", [
    ([], {}),
    (["--think", "medium", "--num-predict", "2000"], {"think": "medium", "numPredict": 2000}),
    (["--think", "low"], {"think": "low", "numPredict": 1024}),  # room to think and answer
    (["--no-image"], {"sendImage": False}),
    (["--model-timeout", "7"], {"modelTimeout": 7}),
    (["--model-api", "llama-server"], {"modelApi": "llama-server"}),
])
def test_configForMatchesTheGoldenConfig(flags, changes):
    args = run.parseArgs(["--model", "m", "--ollama-host", "h", *flags])
    assert run.configFor(args) == production(**changes)
