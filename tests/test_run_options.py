"""run.py's --think and --num-predict reach the model's Config: deploy/start.sh passes them from $THINK and $NUM_PREDICT.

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


@pytest.mark.parametrize("flags, think, numPredict", [
    ([], False, player_ai.Config.numPredict),
    (["--think", "medium", "--num-predict", "2000"], "medium", 2000),
    (["--think", "low"], "low", 1024),  # room to think and answer, as before
])
def test_thinkAndNumPredictReachTheConfig(flags, think, numPredict):
    args = run.parseArgs(["--model", "m", "--ollama-host", "h", *flags])
    cfg = player_ai.buildConfig(args)
    assert (cfg.think, cfg.numPredict) == (think, numPredict)
