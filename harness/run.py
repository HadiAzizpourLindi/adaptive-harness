"""Command line: propose a harness, review it, get approval by risk tier, run, verify, remember.

    python -m harness.run run "task" --workspace DIR
    python -m harness.run approvals
    python -m harness.run approve ID | deny ID
    python -m harness.run resume ID
    python -m harness.run profiles
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import agents, memory, policy, router


def _say(label: str, text: str = "") -> None:
    print(f"[{label}] {text}", flush=True)


def _show(m: dict, rules: list[dict], tier: str) -> None:
    print(f"  task type : {m['task_type']}   risk tier: {tier}")
    print(f"  model     : {m['model']} / {m['effort']}   turns ≤ {m['max_turns']}   budget ≤ ${m['max_budget_usd']} per attempt")
    ladder = policy.ALLOWED_MODELS
    if router.stronger(ladder, m["model"]):
        print(f"  on failure: retries on a stronger model, up to {router.MAX_ESCALATIONS} time(s), same tools and limits")
    print(f"  tools     : {', '.join(m['tools']) or '-'}")
    if m["write_globs"]:
        print(f"  may write : {', '.join(m['write_globs'])}")
    if m["bash_prefixes"]:
        print(f"  may run   : {', '.join(m['bash_prefixes'])}")
    for r in rules:
        print(f"  rule      : deny {r['tool']}.{r['field']} ~ /{r['pattern']}/  ({r['reason']})")
    print(f"  why       : {m['rationale']}")


async def propose(task: str, workspace: Path) -> tuple[dict, list[dict], float] | None:
    """Architect proposes, code checks the floor, guardian narrows. Returns the final manifest."""
    cost = 0.0
    feedback = ""
    m = None
    for _ in range(2):
        out = await agents.architect(task, workspace, memory.profiles(), feedback)
        cost += out.cost
        if not out.ok:
            _say("architect", f"failed: {out.error}")
            return None
        try:
            # The model is the router's decision, made from past results for this task type.
            model, why = router.choose(policy.ALLOWED_MODELS, memory.model_stats(out.data["task_type"]))
            candidate = {**out.data, "model": model}
            policy.check_floor(candidate)
            m = candidate
            _say("router", f"{model}: {why}")
            break
        except policy.PolicyError as e:
            feedback = str(e)
            _say("policy", f"manifest rejected: {e}")
    if m is None:
        return None
    _say("architect", f"proposed a '{m['task_type']}' harness with tools {m['tools']}")

    g = await agents.guardian(task, m, workspace)
    cost += g.cost
    if not g.ok:
        _say("guardian", f"failed: {g.error}")
        return None
    if g.data["verdict"] == "reject":
        _say("guardian", f"rejected: {g.data['reason']}")
        memory.log_run({"task": task, "stage": "guardian_reject", "manifest": m, "reason": g.data["reason"], "cost_usd": cost})
        return None

    final = policy.tighten(m, g.data.get("tighten") or {})
    rules = [r for r in g.data.get("rules", []) if policy.valid_rule(r)]
    try:
        policy.check_floor(final)
    except policy.PolicyError as e:
        _say("policy", f"tightened manifest is not runnable: {e}")
        return None
    _say("guardian", f"approved with {len(rules)} rule(s): {g.data['reason']}")
    return final, rules, cost


def needs_human(m: dict, tier: str) -> str:
    """Why this run needs a person, or '' when it may start on its own."""
    if tier == "low":
        return ""
    if tier == "high":
        return "Bash is requested; shell access is approved per run"
    approved = memory.approved_envelope(m["task_type"])
    if approved and policy.within(policy.envelope(m), approved):
        return ""
    return "first run of this task type with write or network tools, or it asks for more than was approved before"


async def attempt(task: str, workspace: Path, m: dict, rules: list[dict], review: str) -> dict:
    """One worker run under manifest `m`, followed by an independent review."""
    _say("worker", f"running on {m['model']}")
    w, audit = await agents.worker(task, m, [policy.Rule(**r) for r in rules], workspace, review)
    denied = [a for a in audit if not a["allow"]]
    _say("worker", f"{'finished' if w.ok else 'stopped: ' + w.error}; {len(audit)} tool calls, {len(denied)} denied")

    v = await agents.verifier(task, m["success_criteria"], w.text or "(no report)", workspace)
    passed = bool(w.ok and v.ok and v.data["passed"])
    if v.ok:
        for c in v.data["criteria"]:
            print(f"  {'✓' if c['met'] else '✗'} {c['criterion']}\n      {c['evidence']}")
        _say("verifier", f"{'PASS' if passed else 'FAIL'}: {v.data['summary']}")
    else:
        _say("verifier", f"failed: {v.error}")

    cost = w.cost + v.cost
    memory.record_run(m, passed, cost)
    return {
        "model": m["model"], "worker_ok": w.ok, "worker_error": w.error, "report": w.text,
        "audit": audit, "verdict": v.data, "passed": passed, "cost_usd": round(cost, 4),
        # Without a usable review there is nothing to say a stronger model would not help.
        "retry_could_help": v.data["retry_could_help"] if v.ok else True,
    }


def _findings(verdict: dict | None) -> str:
    if not verdict:
        return "The review itself did not complete."
    unmet = [f"- {c['criterion']}: {c['evidence']}" for c in verdict["criteria"] if not c["met"]]
    return "\n".join(unmet) or verdict["summary"]


async def execute(task: str, workspace: Path, m: dict, rules: list[dict], cost: float) -> bool:
    """Run the task, moving up the model ladder after a failed review. Tools and limits never change."""
    attempts = []
    review = ""
    while True:
        a = await attempt(task, workspace, m, rules, review)
        attempts.append(a)
        cost += a["cost_usd"]
        if a["passed"]:
            break
        nxt = router.stronger(policy.ALLOWED_MODELS, m["model"])
        if not a["retry_could_help"]:
            _say("router", "not escalating: the reviewer judged that a stronger model would not change the outcome")
            break
        if nxt is None or len(attempts) > router.MAX_ESCALATIONS:
            _say("router", "not escalating: no stronger model left to try")
            break
        _say("router", f"escalating from {m['model']} to {nxt}")
        m = {**m, "model": nxt}
        review = _findings(a["verdict"])

    passed = attempts[-1]["passed"]
    memory.log_run({
        "task": task, "workspace": str(workspace), "stage": "done", "manifest": m, "rules": rules,
        "tier": policy.risk_tier(m), "attempts": attempts, "passed": passed, "cost_usd": round(cost, 4),
    })
    _say("total", f"${cost:.3f} over {len(attempts)} attempt(s)")
    return passed


async def cmd_run(task: str, workspace: Path) -> int:
    proposal = await propose(task, workspace)
    if proposal is None:
        return 1
    m, rules, cost = proposal
    tier = policy.risk_tier(m)
    _show(m, rules, tier)

    why = needs_human(m, tier)
    if why:
        if sys.stdin.isatty():
            _say("approval", why)
            if input("Run with this harness? [y/N] ").strip().lower() != "y":
                _say("approval", "declined")
                return 1
        else:
            rid = memory.queue_approval(task, str(workspace), m, rules, tier, why)
            _say("approval", f"queued as {rid}: {why}")
            print(f"  approve with: python -m harness.run approve {rid} && python -m harness.run resume {rid}")
            return 3
        if tier == "medium":
            memory.remember_approval(m["task_type"], policy.envelope(m))
    else:
        _say("approval", f"{tier} tier: starting without a prompt")
    return 0 if await execute(task, workspace, m, rules, cost) else 2


async def cmd_resume(rid: str) -> int:
    item = memory.approvals().get(rid)
    if not item or item["status"] != "approved":
        _say("approval", f"{rid} is not approved")
        return 1
    m = item["manifest"]
    policy.check_floor(m)  # the queue file is data too
    if item["tier"] == "medium":
        memory.remember_approval(m["task_type"], policy.envelope(m))
    memory.set_approval(rid, "used")
    return 0 if await execute(item["task"], Path(item["workspace"]), m, item["rules"], 0.0) else 2


def main() -> int:
    ap = argparse.ArgumentParser(prog="harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("task")
    r.add_argument("--workspace", required=True, type=Path)
    for name in ("approve", "deny", "resume"):
        sub.add_parser(name).add_argument("id")
    sub.add_parser("approvals")
    sub.add_parser("profiles")
    a = ap.parse_args()

    if a.cmd == "run":
        ws = a.workspace.resolve()
        if not ws.is_dir():
            ap.error(f"workspace is not a directory: {ws}")
        if policy._inside(policy.HARNESS_ROOT, ws) or policy._inside(ws, policy.HARNESS_ROOT):
            ap.error("the workspace must be separate from the harness directory")
        return asyncio.run(cmd_run(a.task, ws))
    if a.cmd == "resume":
        return asyncio.run(cmd_resume(a.id))
    if a.cmd in ("approve", "deny"):
        item = memory.approvals().get(a.id)
        if not item or item["status"] != "pending":
            ap.error(f"no pending approval {a.id}")
        _show(item["manifest"], item["rules"], item["tier"])
        memory.set_approval(a.id, "approved" if a.cmd == "approve" else "denied")
        _say("approval", f"{a.id} {a.cmd}d")
        return 0
    if a.cmd == "approvals":
        for rid, item in memory.approvals().items():
            print(f"{rid}  {item['status']:<8} {item['tier']:<6} {item['created']}  {item['task'][:60]}")
        return 0
    if a.cmd == "profiles":
        print(json.dumps(memory.profiles(), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
