"""The benchmark (25 original + 7 structure questions) must stay at 100% top-5 recall and citation accuracy."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "eval"))


def test_eval_benchmark(db, capsys):
    from run_eval import run_evaluation

    result = asyncio.run(run_evaluation())
    assert result["top5"] == result["total"], result["misses"]
    assert result["cited"] == result["total"], result["misses"]
