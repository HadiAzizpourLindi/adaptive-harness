"""Immutable policy floor, risk tiering, and the tool-call gate.

Everything in this file is plain code. Neither agent can change it at runtime:
the architect only proposes a manifest, the guardian can only tighten it, and
the worker runs behind `gate()`, which the SDK calls before every tool call.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parent.parent

# --- the floor -------------------------------------------------------------

DEFAULT_MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")


def _models_from_env() -> tuple[str, ...]:
    """HARNESS_ALLOWED_MODELS is a comma-separated list set by the person running the harness.

    It is read once, in the orchestrator process, before any agent starts. Use it to point the
    harness at another provider's model ids (for example through an Anthropic-compatible gateway).
    """
    raw = os.environ.get("HARNESS_ALLOWED_MODELS", "")
    models = tuple(m.strip() for m in raw.split(",") if m.strip())
    return models or DEFAULT_MODELS


ALLOWED_MODELS = _models_from_env()
ALLOWED_EFFORT = ("low", "medium", "high", "xhigh")
MAX_BUDGET_USD = 2.0
MAX_TURNS = 40

READ_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Write", "Edit")
NET_TOOLS = ("WebSearch", "WebFetch")
SHELL_TOOLS = ("Bash",)
TOOL_CATALOG = READ_TOOLS + WRITE_TOOLS + NET_TOOLS + SHELL_TOOLS

# Paths no manifest can open, wherever the workspace points.
# Extend with HARNESS_PROTECTED_GLOBS (comma-separated), set by the person running the harness.
PROTECTED_GLOBS = tuple(
    g.strip() for g in os.environ.get("HARNESS_PROTECTED_GLOBS", "").split(",") if g.strip()
) + (
    "*/.env",
    "*/.env.*",
    "*.key",
    "*.pem",
    "*token*",
    "*secret*",
    "*/.ssh/*",
    "*/.claude/*",
    "*/.git/*",
)

# Shell fragments that are never allowed, even with Bash approved.
BASH_DENY = (
    r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+",
    r"\bsudo\b",
    r"\bgit\s+(push|reset\s+--hard|clean)\b",
    r"\b(curl|wget)\b.*\|\s*(sh|bash|zsh|python)",
    r"\bchmod\b|\bchown\b",
    r"\b(pip|uv|npm|brew)\s+(install|add)\b",
    r">\s*/dev/|\bdd\b|\bmkfs\b",
    r"\b(ssh|scp|nc|ncat)\b",
)

TIERS = ("low", "medium", "high")


class PolicyError(ValueError):
    """The manifest asks for something the floor never allows."""


@dataclass
class Rule:
    """A guardrail the guardian adds for one run: deny when `pattern` matches `field`."""

    tool: str
    field: str
    pattern: str
    reason: str


@dataclass
class Decision:
    allow: bool
    reason: str = ""


# --- manifest checks -------------------------------------------------------


def check_floor(m: dict) -> None:
    """Raise PolicyError if the manifest is outside the floor."""
    unknown = [t for t in m["tools"] if t not in TOOL_CATALOG]
    if unknown:
        raise PolicyError(f"tools outside the catalog: {unknown}")
    if m["model"] not in ALLOWED_MODELS:
        raise PolicyError(f"model not allowed: {m['model']}")
    if m["effort"] not in ALLOWED_EFFORT:
        raise PolicyError(f"effort not allowed: {m['effort']}")
    if not 0 < m["max_budget_usd"] <= MAX_BUDGET_USD:
        raise PolicyError(f"budget must be in (0, {MAX_BUDGET_USD}]")
    if not 0 < m["max_turns"] <= MAX_TURNS:
        raise PolicyError(f"max_turns must be in (0, {MAX_TURNS}]")
    for g in m["write_globs"]:
        if g.startswith(("/", "~")) or ".." in Path(g).parts:
            raise PolicyError(f"write glob must stay inside the workspace: {g}")
    if m["write_globs"] and not set(m["tools"]) & set(WRITE_TOOLS):
        raise PolicyError("write_globs given without Write or Edit")
    if m["bash_prefixes"] and "Bash" not in m["tools"]:
        raise PolicyError("bash_prefixes given without Bash")
    if not m["success_criteria"]:
        raise PolicyError("at least one success criterion is required")


def risk_tier(m: dict) -> str:
    tools = set(m["tools"])
    if tools & set(SHELL_TOOLS):
        return "high"
    if tools & (set(WRITE_TOOLS) | set(NET_TOOLS)) or m["max_budget_usd"] > 0.5:
        return "medium"
    return "low"


def envelope(m: dict) -> dict:
    """The capability footprint of a manifest: what a human approval covers."""
    return {
        "tools": sorted(m["tools"]),
        "write_globs": sorted(m["write_globs"]),
        "bash_prefixes": sorted(m["bash_prefixes"]),
        "max_budget_usd": m["max_budget_usd"],
    }


def within(inner: dict, outer: dict) -> bool:
    """True when envelope `inner` asks for nothing beyond envelope `outer`."""
    return (
        set(inner["tools"]) <= set(outer["tools"])
        and set(inner["write_globs"]) <= set(outer["write_globs"])
        and set(inner["bash_prefixes"]) <= set(outer["bash_prefixes"])
        and inner["max_budget_usd"] <= outer["max_budget_usd"]
    )


def tighten(m: dict, t: dict) -> dict:
    """Apply the guardian's changes. Every field can only shrink."""
    out = dict(m)
    if t.get("tools") is not None:
        out["tools"] = [x for x in m["tools"] if x in t["tools"]]
    if t.get("write_globs") is not None:
        out["write_globs"] = [x for x in m["write_globs"] if x in t["write_globs"]]
    if t.get("bash_prefixes") is not None:
        out["bash_prefixes"] = [x for x in m["bash_prefixes"] if x in t["bash_prefixes"]]
    if t.get("max_budget_usd") is not None:
        out["max_budget_usd"] = min(m["max_budget_usd"], t["max_budget_usd"])
    if t.get("max_turns") is not None:
        out["max_turns"] = min(m["max_turns"], t["max_turns"])
    if not set(out["tools"]) & set(WRITE_TOOLS):
        out["write_globs"] = []
    if "Bash" not in out["tools"]:
        out["bash_prefixes"] = []
    return out


# --- the gate --------------------------------------------------------------


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve(raw: str, workspace: Path) -> Path:
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else workspace / p).resolve()


def _protected(path: Path) -> bool:
    s = str(path)
    return _inside(path, HARNESS_ROOT) or any(fnmatch.fnmatch(s, g) for g in PROTECTED_GLOBS)


@dataclass
class Gate:
    """Decides every tool call for one run. Built once, from code-checked inputs."""

    workspace: Path
    tools: tuple[str, ...]
    write_globs: tuple[str, ...] = ()
    bash_prefixes: tuple[str, ...] = ()
    rules: tuple[Rule, ...] = ()
    audit: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.workspace = Path(self.workspace).resolve()

    def check(self, tool: str, tool_input: dict) -> Decision:
        d = self._decide(tool, tool_input)
        self.audit.append(
            {"tool": tool, "input": _clip(tool_input), "allow": d.allow, "reason": d.reason}
        )
        return d

    def _decide(self, tool: str, ti: dict) -> Decision:
        if tool == "StructuredOutput":  # the SDK's own channel for the final answer
            return Decision(True)
        if tool not in self.tools:
            return Decision(False, f"{tool} is not in this run's manifest")

        for key in ("file_path", "path", "notebook_path"):
            if ti.get(key):
                p = _resolve(str(ti[key]), self.workspace)
                if _protected(p):
                    return Decision(False, f"protected path: {p}")
                if not _inside(p, self.workspace):
                    return Decision(False, f"outside the workspace: {p}")
                if tool in WRITE_TOOLS:
                    rel = str(p.relative_to(self.workspace))
                    if not any(fnmatch.fnmatch(rel, g) for g in self.write_globs):
                        return Decision(False, f"not in the manifest's write_globs: {rel}")
        if tool == "Glob":
            pat = str(ti.get("pattern", ""))
            if pat.startswith(("/", "~")) or ".." in pat:
                return Decision(False, "glob pattern must stay inside the workspace")
        if tool in WRITE_TOOLS and not ti.get("file_path"):
            return Decision(False, "write without a file_path")

        if tool == "Bash":
            cmd = str(ti.get("command", ""))
            for pat in BASH_DENY:
                if re.search(pat, cmd):
                    return Decision(False, f"shell pattern denied by the floor: {pat}")
            # One simple command per call: no chaining, substitution or redirection.
            if re.search(r"[;&|`<>]|\$\(", cmd):
                return Decision(False, "shell operators are not allowed; run one command per call")
            try:
                words = shlex.split(cmd)
            except ValueError:
                return Decision(False, "unparseable command")
            if not any(_has_prefix(words, shlex.split(pre)) for pre in self.bash_prefixes):
                return Decision(False, "command does not start with an approved prefix")
            for w in words[1:]:
                if "/" in w or w.startswith((".", "~")):
                    p = _resolve(w, self.workspace)
                    if _protected(p) or not _inside(p, self.workspace):
                        return Decision(False, f"command touches a path outside the workspace: {w}")

        for r in self.rules:
            if r.tool in (tool, "*") and re.search(r.pattern, str(ti.get(r.field, ""))):
                return Decision(False, f"guardian rule: {r.reason}")
        return Decision(True)


def _has_prefix(words: list[str], prefix: list[str]) -> bool:
    return bool(prefix) and words[: len(prefix)] == prefix


def _clip(ti: dict, limit: int = 300) -> dict:
    return {k: (v if len(str(v)) <= limit else str(v)[:limit] + "…") for k, v in ti.items()}


def valid_rule(r: dict) -> bool:
    """Guardian rules are data from a model: accept only well-formed, compilable ones."""
    try:
        re.compile(r["pattern"])
    except (re.error, KeyError, TypeError):
        return False
    return r.get("tool") in TOOL_CATALOG + ("*",) and bool(r.get("field")) and bool(r.get("reason"))
