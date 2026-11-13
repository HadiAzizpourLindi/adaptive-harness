"""Picks the worker's model from past results. Plain code; no model call.

The ladder is HARNESS_ALLOWED_MODELS in the order the user wrote it: cheapest first, strongest
last. For a task type, the router takes the cheapest model that has not been shown to fail, and
after a failed review the run moves one step up the ladder.
"""

from __future__ import annotations

MIN_RUNS = 2  # attempts before a model's pass rate counts as evidence
PASS_RATE = 0.7  # below this, with enough attempts, a model is skipped for the task type
MAX_ESCALATIONS = 2


def _rate(s: dict) -> float:
    return s["passes"] / s["runs"] if s["runs"] else 0.0


def choose(ladder: tuple[str, ...], stats: dict) -> tuple[str, str]:
    """Return (model, reason). `stats` maps model -> {"runs", "passes"} for one task type."""
    for model in ladder:
        s = stats.get(model)
        if not s or s["runs"] < MIN_RUNS:
            tried = s["runs"] if s else 0
            return model, f"cheapest model without enough evidence against it ({tried} run(s) so far)"
        if _rate(s) >= PASS_RATE:
            return model, f"cheapest model that passes this task type ({s['passes']}/{s['runs']})"
    best = max(ladder, key=lambda m: (_rate(stats[m]), ladder.index(m)))
    s = stats[best]
    return best, f"every model is below the pass threshold; best so far ({s['passes']}/{s['runs']})"


def stronger(ladder: tuple[str, ...], model: str) -> str | None:
    """The next model up the ladder, or None at the top."""
    i = ladder.index(model) if model in ladder else len(ladder)
    return ladder[i + 1] if i + 1 < len(ladder) else None
