"""Live proof tests: hit Facebook, so they only run when asked.

    set FBM_LIVE=1 && python -m pytest tests/test_live.py -s       (Windows cmd)
    $env:FBM_LIVE=1; python -m pytest tests/test_live.py -s       (PowerShell)

Run them when Facebook isn't limiting you (first run of the day), otherwise they fail for
that reason - which is itself worth knowing.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
pytestmark = pytest.mark.skipif(os.environ.get("FBM_LIVE") != "1", reason="set FBM_LIVE=1 to hit Facebook")

MIN_COVERAGE = float(os.environ.get("FBM_MIN_COVERAGE", "1.0"))   # target: miss nothing


@pytest.fixture(scope="module")
def report():
    import live_check
    sys.argv = ["live_check", "--runs", os.environ.get("FBM_RUNS", "2"), "--gap", os.environ.get("FBM_GAP", "120")]
    live_check.main()
    newest = max((Path(__file__).parent / "reports").glob("live-*.json"))
    return json.loads(newest.read_text(encoding="utf-8"))


def test_no_page_left_cut_short(report):
    assert all(r["thin_pages"] == 0 for r in report["runs"]), [r["thin_pages"] for r in report["runs"]]


def test_every_run_finds_every_post(report):
    gaps = {m: s for m, s in report["summary"].items() if min(s["coverage"]) < MIN_COVERAGE}
    assert not gaps, json.dumps({m: {"coverage": s["coverage"], "missed": s["missed_by_some_run"]}
                                 for m, s in gaps.items()}, indent=1)


def test_runs_agree(report):
    bad = {m: s["consistency"] for m, s in report["summary"].items() if s["consistency"] and min(s["consistency"]) < MIN_COVERAGE}
    assert not bad, bad
