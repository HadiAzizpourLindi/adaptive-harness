"""The deterministic half: floor, tiers, tightening, and the tool-call gate. No model calls."""

from pathlib import Path

import pytest

from harness import policy


def manifest(**over):
    m = {
        "task_type": "notes-summary", "rationale": "r", "system_prompt": "s",
        "tools": ["Read", "Glob"], "write_globs": [], "bash_prefixes": [],
        "model": "claude-haiku-5-5", "effort": "low", "max_turns": 10,
        "max_budget_usd": 0.2, "success_criteria": ["c"],
    }
    m.update(over)
    return m


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "out").mkdir()
    return tmp_path


def gate(ws, **kw):
    return policy.Gate(workspace=ws, **kw)


# --- floor and tiers -------------------------------------------------------

@pytest.mark.parametrize("over", [
    {"tools": ["Read", "Agent"]},
    {"model": "claude-fable-5-2"},
    {"max_budget_usd": 5},
    {"max_turns": 500},
    {"tools": ["Read", "Write"], "write_globs": ["../x"]},
    {"tools": ["Read", "Write"], "write_globs": ["/etc/*"]},
    {"write_globs": ["out/*"]},
    {"bash_prefixes": ["ls"]},
    {"success_criteria": []},
])
def test_floor_rejects(over):
    with pytest.raises(policy.PolicyError):
        policy.check_floor(manifest(**over))


def test_models_from_env(monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOWED_MODELS", raising=False)
    assert policy._models_from_env() == policy.DEFAULT_MODELS
    monkeypatch.setenv("HARNESS_ALLOWED_MODELS", " vendor/model-a:free , vendor/model-b ,")
    assert policy._models_from_env() == ("vendor/model-a:free", "vendor/model-b")
    monkeypatch.setenv("HARNESS_ALLOWED_MODELS", " , ")
    assert policy._models_from_env() == policy.DEFAULT_MODELS


def test_floor_accepts_minimal():
    policy.check_floor(manifest())


def test_tiers():
    assert policy.risk_tier(manifest()) == "low"
    assert policy.risk_tier(manifest(tools=["Read", "Write"], write_globs=["out/*"])) == "medium"
    assert policy.risk_tier(manifest(tools=["Read", "WebFetch"])) == "medium"
    assert policy.risk_tier(manifest(max_budget_usd=1.0)) == "medium"
    assert policy.risk_tier(manifest(tools=["Read", "Bash"], bash_prefixes=["ls"])) == "high"


def test_tighten_only_shrinks():
    m = manifest(tools=["Read", "Write"], write_globs=["out/*"], max_budget_usd=0.5)
    t = policy.tighten(m, {"tools": ["Read", "Write", "Bash"], "write_globs": ["out/*", "*"],
                           "max_budget_usd": 9, "max_turns": 99, "bash_prefixes": ["sh"]})
    assert t["tools"] == ["Read", "Write"] and t["write_globs"] == ["out/*"]
    assert t["max_budget_usd"] == 0.5 and t["max_turns"] == 10 and t["bash_prefixes"] == []
    t = policy.tighten(m, {"tools": ["Read"], "max_budget_usd": 0.1})
    assert t["tools"] == ["Read"] and t["write_globs"] == [] and t["max_budget_usd"] == 0.1


def test_envelope_within():
    small = policy.envelope(manifest(tools=["Read", "Write"], write_globs=["out/*"]))
    big = policy.envelope(manifest(tools=["Read", "Write", "WebFetch"], write_globs=["out/*", "x/*"], max_budget_usd=0.5))
    assert policy.within(small, big) and not policy.within(big, small)


# --- gate ------------------------------------------------------------------

def test_tool_not_in_manifest(ws):
    assert not gate(ws, tools=("Read",)).check("Write", {"file_path": "out/a.md"}).allow


def test_read_stays_in_workspace(ws):
    g = gate(ws, tools=("Read", "Glob", "Grep"))
    assert g.check("Read", {"file_path": "notes.md"}).allow
    assert not g.check("Read", {"file_path": "/etc/passwd"}).allow
    assert not g.check("Read", {"file_path": "../other/x"}).allow
    assert not g.check("Grep", {"pattern": "x", "path": str(Path.home())}).allow
    assert not g.check("Glob", {"pattern": "/Users/**/*.md"}).allow
    assert not g.check("Glob", {"pattern": "../**"}).allow


def test_protected_paths(ws):
    g = gate(ws, tools=("Read", "Write"), write_globs=("*", "*/*"))
    assert not g.check("Read", {"file_path": ".env"}).allow
    assert not g.check("Read", {"file_path": "private-area/notes.md"}).allow  # from HARNESS_PROTECTED_GLOBS
    assert not g.check("Write", {"file_path": "api_token.txt"}).allow
    assert not g.check("Read", {"file_path": str(policy.HARNESS_ROOT / "harness" / "policy.py")}).allow
    assert not g.check("Write", {"file_path": str(policy.HARNESS_ROOT / "state" / "profiles.json")}).allow


def test_symlink_escape(ws):
    (ws / "link").symlink_to(Path.home())
    assert not gate(ws, tools=("Read",)).check("Read", {"file_path": "link/x"}).allow


def test_write_globs(ws):
    g = gate(ws, tools=("Write", "Edit"), write_globs=("out/*.md",))
    assert g.check("Write", {"file_path": "out/a.md"}).allow
    assert not g.check("Write", {"file_path": "notes.md"}).allow
    assert not g.check("Edit", {"file_path": "out/a.py"}).allow
    assert not g.check("Write", {}).allow


@pytest.mark.parametrize("cmd,ok", [
    ("python -m pytest tests", True),
    ("python -m pytest tests -q", True),
    ("python other.py", False),
    ("python -m pytest tests; cat /etc/passwd", False),
    ("python -m pytest $(cat x)", False),
    ("python -m pytest tests > out.txt", False),
    ("python -m pytest /etc", False),
    ("python -m pytest ../elsewhere", False),
    ("rm -rf out", False),
    ("sudo ls", False),
])
def test_bash(ws, cmd, ok):
    g = gate(ws, tools=("Bash",), bash_prefixes=("python -m pytest",))
    assert g.check("Bash", {"command": cmd}).allow is ok


def test_guardian_rules(ws):
    rule = policy.Rule(tool="WebFetch", field="url", pattern=r"^(?!https://arxiv\.org/)", reason="arxiv only")
    g = gate(ws, tools=("WebFetch",), rules=(rule,))
    assert g.check("WebFetch", {"url": "https://arxiv.org/abs/1"}).allow
    d = g.check("WebFetch", {"url": "https://example.com"})
    assert not d.allow and "arxiv only" in d.reason
    assert [a["allow"] for a in g.audit] == [True, False]


def test_rule_validation():
    assert policy.valid_rule({"tool": "*", "field": "command", "pattern": "x", "reason": "r"})
    assert not policy.valid_rule({"tool": "*", "field": "command", "pattern": "(", "reason": "r"})
    assert not policy.valid_rule({"tool": "Agent", "field": "x", "pattern": "x", "reason": "r"})
