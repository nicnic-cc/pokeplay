"""run.py's --think, --num-predict and --no-image reach the model's Config: deploy/start.sh passes them from $THINK, $NUM_PREDICT and $NO_IMAGE.

No emulator: deploy/test-box.sh run tests/test_run_options.py
"""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.noemu

HARNESS = Path(__file__).parent.parent / "harness"
sys.path[:0] = [str(HARNESS), str(HARNESS / "locationTracking")]
import player_ai
import run


@pytest.mark.parametrize("flags, think, numPredict, sendImage", [
    ([], False, player_ai.Config.numPredict, True),
    (["--think", "medium", "--num-predict", "2000"], "medium", 2000, True),
    (["--think", "low"], "low", 1024, True),  # room to think and answer, as before
    (["--no-image"], False, player_ai.Config.numPredict, False),
])
def test_runFlagsReachTheConfig(flags, think, numPredict, sendImage):
    args = run.parseArgs(["--model", "m", "--ollama-host", "h", *flags])
    cfg = run.configFor(args)
    assert (cfg.think, cfg.numPredict, cfg.sendImage) == (think, numPredict, sendImage)


def test_modelTimeoutFlagReachesTheConfig():
    args = run.parseArgs(["--model", "m", "--ollama-host", "h", "--model-timeout", "7"])
    cfg = run.configFor(args)
    assert cfg.modelTimeout == 7


@pytest.mark.parametrize("flags, expected", [
    ([], "ollama"),
    (["--model-api", "llama-server"], "llama-server"),
])
def test_modelApiFlagReachesTheConfig(flags, expected):
    args = run.parseArgs(["--model", "m", "--ollama-host", "h", *flags])
    assert run.configFor(args).modelApi == expected
