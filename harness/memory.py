"""Profile memory, the approval queue, and the run log. Plain JSON under state/."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from . import policy

STATE = policy.HARNESS_ROOT / "state"
PROFILES = STATE / "profiles.json"
APPROVALS = STATE / "approvals.json"
RUNS = STATE / "runs.jsonl"

# Fields worth reusing across tasks of the same type. Criteria are per task.
PROFILE_FIELDS = (
    "system_prompt", "tools", "write_globs", "bash_prefixes",
    "effort", "max_turns", "max_budget_usd",
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _save(path: Path, data: dict) -> None:
    STATE.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


# --- profiles --------------------------------------------------------------


def profiles() -> dict:
    return _load(PROFILES)


def record_run(manifest: dict, passed: bool, cost: float) -> None:
    """Update the profile for this task type. Only a verified pass replaces the stored harness."""
    data = profiles()
    p = data.setdefault(
        manifest["task_type"],
        {"runs": 0, "passes": 0, "cost_usd": 0.0, "manifest": None, "approved_envelope": None},
    )
    s = p.setdefault("models", {}).setdefault(manifest["model"], {"runs": 0, "passes": 0})
    s["runs"] += 1
    s["passes"] += int(passed)
    p["runs"] += 1
    p["passes"] += int(passed)
    p["cost_usd"] = round(p["cost_usd"] + cost, 4)
    p["last_used"] = time.strftime("%Y-%m-%d")
    if passed:
        p["manifest"] = {k: manifest[k] for k in PROFILE_FIELDS}
    _save(PROFILES, data)


def model_stats(task_type: str) -> dict:
    return profiles().get(task_type, {}).get("models", {})


def approved_envelope(task_type: str) -> dict | None:
    return profiles().get(task_type, {}).get("approved_envelope")


def remember_approval(task_type: str, env: dict) -> None:
    data = profiles()
    p = data.setdefault(
        task_type,
        {"runs": 0, "passes": 0, "cost_usd": 0.0, "manifest": None, "approved_envelope": None},
    )
    p["approved_envelope"] = env
    _save(PROFILES, data)


# --- approvals -------------------------------------------------------------


def queue_approval(task: str, workspace: str, manifest: dict, rules: list, tier: str, why: str) -> str:
    data = _load(APPROVALS)
    rid = uuid.uuid4().hex[:8]
    data[rid] = {
        "created": time.strftime("%Y-%m-%d %H:%M"),
        "status": "pending",
        "tier": tier,
        "why": why,
        "task": task,
        "workspace": workspace,
        "manifest": manifest,
        "rules": rules,
    }
    _save(APPROVALS, data)
    return rid


def approvals() -> dict:
    return _load(APPROVALS)


def set_approval(rid: str, status: str) -> dict:
    data = _load(APPROVALS)
    if rid not in data:
        raise KeyError(rid)
    data[rid]["status"] = status
    _save(APPROVALS, data)
    return data[rid]


# --- run log ---------------------------------------------------------------


def log_run(entry: dict) -> None:
    STATE.mkdir(exist_ok=True)
    with RUNS.open("a") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False) + "\n")
