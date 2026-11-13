"""The orchestration with the four model calls stubbed: router, tiers, approval queue, resume, memory."""

import asyncio
import json

import pytest

from harness import agents, memory, policy, run
from harness.agents import Outcome

SMALL, MID, BIG = policy.DEFAULT_MODELS


def proposal(**over):
    """What the architect returns: a manifest without a model."""
    m = {
        "task_type": "notes-summary", "rationale": "r", "system_prompt": "s",
        "tools": ["Read", "Glob"], "write_globs": [], "bash_prefixes": [],
        "effort": "low", "max_turns": 10, "max_budget_usd": 0.2,
        "success_criteria": ["summary exists"],
    }
    m.update(over)
    return m


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for name, file in (("STATE", ""), ("PROFILES", "profiles.json"), ("APPROVALS", "approvals.json"), ("RUNS", "runs.jsonl")):
        monkeypatch.setattr(memory, name, state / file if file else state)
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = {"models": [], "reviews": []}

    def stub(proposed, guard=None, passing=None, retry_could_help=True):
        """`passing`: the set of models whose work passes review; None means all of them."""
        guard = guard or {"verdict": "approve", "reason": "ok", "tighten": {}, "rules": []}
        state = {}

        async def architect(task, workspace, profiles, feedback=""):
            return Outcome(True, "", proposed, 0.01)

        async def guardian(task, m, workspace):
            return Outcome(True, "", guard, 0.01)

        async def worker(task, m, rules, workspace, review=""):
            calls["models"].append(m["model"])
            calls["reviews"].append(review)
            calls["manifest"], calls["rules"] = m, rules
            state["model"] = m["model"]
            return Outcome(True, "done", None, 0.02), [{"tool": "Read", "input": {}, "allow": True, "reason": ""}]

        async def verifier(task, criteria, report, workspace):
            ok = passing is None or state["model"] in passing
            data = {"criteria": [{"criterion": c, "met": ok, "evidence": "e"} for c in criteria],
                    "passed": ok, "retry_could_help": retry_could_help, "summary": "s"}
            return Outcome(True, "", data, 0.01)

        for fn in (architect, guardian, worker, verifier):
            monkeypatch.setattr(agents, fn.__name__, fn)

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    return ws, calls, stub


def go(ws):
    return asyncio.run(run.cmd_run("task", ws))


def last_log():
    return json.loads(memory.RUNS.read_text().splitlines()[-1])


# --- router and escalation -------------------------------------------------

def test_first_run_uses_cheapest_model_and_is_remembered(env):
    ws, calls, stub = env
    stub(proposal())
    assert go(ws) == 0 and calls["models"] == [SMALL]
    p = memory.profiles()["notes-summary"]
    assert p["runs"] == 1 and p["passes"] == 1 and p["manifest"]["tools"] == ["Read", "Glob"]
    assert "model" not in p["manifest"] and p["models"] == {SMALL: {"runs": 1, "passes": 1}}
    assert last_log()["passed"] is True


def test_escalates_after_failed_review_and_passes_findings_on(env):
    ws, calls, stub = env
    stub(proposal(), passing={BIG})
    assert go(ws) == 0 and calls["models"] == [SMALL, MID, BIG]
    assert calls["reviews"][0] == "" and "summary exists" in calls["reviews"][1]
    stats = memory.model_stats("notes-summary")
    assert stats[SMALL] == {"runs": 1, "passes": 0} and stats[BIG] == {"runs": 1, "passes": 1}
    log = last_log()
    assert [a["model"] for a in log["attempts"]] == [SMALL, MID, BIG] and log["manifest"]["model"] == BIG


def test_escalation_keeps_the_same_capabilities(env):
    ws, calls, stub = env
    stub(proposal(), passing={MID})
    assert go(ws) == 0
    assert calls["manifest"]["tools"] == ["Read", "Glob"] and calls["manifest"]["max_budget_usd"] == 0.2


def test_no_escalation_when_a_stronger_model_would_not_help(env):
    ws, calls, stub = env
    stub(proposal(), passing=set(), retry_could_help=False)
    assert go(ws) == 2 and calls["models"] == [SMALL]
    p = memory.profiles()["notes-summary"]
    assert p["passes"] == 0 and p["manifest"] is None


def test_all_models_fail_then_stops_at_the_top(env):
    ws, calls, stub = env
    stub(proposal(), passing=set())
    assert go(ws) == 2 and calls["models"] == [SMALL, MID, BIG]


def test_router_learns_to_skip_a_failing_model(env):
    ws, calls, stub = env
    stub(proposal(), passing={MID, BIG})
    assert go(ws) == 0 and go(ws) == 0  # two runs: small fails twice, mid passes twice
    calls["models"].clear()
    assert go(ws) == 0 and calls["models"] == [MID]  # the third run starts on mid


# --- tiers and approval ----------------------------------------------------

def test_medium_queues_then_resumes_then_runs_unprompted(env):
    ws, calls, stub = env
    stub(proposal(tools=["Read", "Write"], write_globs=["summary.md"]))
    assert go(ws) == 3 and calls["models"] == []
    (rid, item), = memory.approvals().items()
    assert item["status"] == "pending" and item["tier"] == "medium" and item["manifest"]["model"] == SMALL

    assert asyncio.run(run.cmd_resume(rid)) == 1  # not approved yet
    memory.set_approval(rid, "approved")
    assert asyncio.run(run.cmd_resume(rid)) == 0 and len(calls["models"]) == 1
    assert memory.approvals()[rid]["status"] == "used"
    assert asyncio.run(run.cmd_resume(rid)) == 1  # an approval is spent once

    assert go(ws) == 0 and len(calls["models"]) == 2  # same envelope: no prompt
    stub(proposal(tools=["Read", "Write", "WebFetch"], write_globs=["summary.md"]))
    assert go(ws) == 3 and len(calls["models"]) == 2  # wider envelope: asks again


def test_high_tier_always_asks(env):
    ws, calls, stub = env
    stub(proposal(tools=["Read", "Bash"], bash_prefixes=["python -m pytest"]))
    assert go(ws) == 3
    rid = next(iter(memory.approvals()))
    memory.set_approval(rid, "approved")
    assert asyncio.run(run.cmd_resume(rid)) == 0
    assert go(ws) == 3 and len(calls["models"]) == 1


def test_guardian_narrows_and_adds_rules(env):
    ws, calls, stub = env
    stub(
        proposal(tools=["Read", "Write", "WebFetch"], write_globs=["out/*"]),
        guard={"verdict": "approve", "reason": "no web needed",
               "tighten": {"tools": ["Read", "Bash"], "max_budget_usd": 0.05},
               "rules": [{"tool": "Read", "field": "file_path", "pattern": "private", "reason": "skip"},
                         {"tool": "Read", "field": "file_path", "pattern": "(", "reason": "bad regex"}]},
    )
    assert go(ws) == 0  # narrowed to read-only, so it is low tier
    assert calls["manifest"]["tools"] == ["Read"] and calls["manifest"]["max_budget_usd"] == 0.05
    assert [r.pattern for r in calls["rules"]] == ["private"]


def test_guardian_reject_and_floor_reject(env):
    ws, calls, stub = env
    stub(proposal(), guard={"verdict": "reject", "reason": "no", "tighten": {}, "rules": []})
    assert go(ws) == 1
    stub(proposal(max_budget_usd=50))
    assert go(ws) == 1 and calls["models"] == []
