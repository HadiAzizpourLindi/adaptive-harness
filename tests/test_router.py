"""Model choice from past results, and the step up after a failure. No model calls."""

from harness import router

LADDER = ("small", "mid", "big")


def s(runs, passes):
    return {"runs": runs, "passes": passes}


def test_no_history_starts_cheapest():
    assert router.choose(LADDER, {})[0] == "small"


def test_one_failure_is_not_enough_evidence():
    assert router.choose(LADDER, {"small": s(1, 0)})[0] == "small"


def test_proven_cheap_model_is_kept():
    assert router.choose(LADDER, {"small": s(10, 8), "big": s(3, 3)})[0] == "small"


def test_failing_model_is_skipped():
    assert router.choose(LADDER, {"small": s(4, 1)})[0] == "mid"
    assert router.choose(LADDER, {"small": s(4, 1), "mid": s(2, 0)})[0] == "big"
    assert router.choose(LADDER, {"small": s(4, 1), "mid": s(5, 4)})[0] == "mid"


def test_all_failing_picks_best_rate_then_strongest():
    assert router.choose(LADDER, {"small": s(4, 1), "mid": s(4, 2), "big": s(4, 0)})[0] == "mid"
    assert router.choose(LADDER, {"small": s(2, 0), "mid": s(2, 0), "big": s(2, 0)})[0] == "big"


def test_threshold_boundary():
    assert router.choose(LADDER, {"small": s(10, 7)})[0] == "small"
    assert router.choose(LADDER, {"small": s(10, 6)})[0] == "mid"


def test_stronger():
    assert router.stronger(LADDER, "small") == "mid"
    assert router.stronger(LADDER, "big") is None
    assert router.stronger(LADDER, "unknown") is None
    assert router.stronger(("only",), "only") is None
