"""JSON schemas for what each agent returns. Draft-07, as the Agent SDK expects."""

from . import policy

_str_list = {"type": "array", "items": {"type": "string"}}

MANIFEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "task_type", "rationale", "system_prompt", "tools", "write_globs", "bash_prefixes",
        "effort", "max_turns", "max_budget_usd", "success_criteria",
    ],
    "properties": {
        "task_type": {
            "type": "string",
            "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
            "description": "Short kebab-case class of task, reused across similar tasks.",
        },
        "rationale": {"type": "string"},
        "system_prompt": {"type": "string"},
        "tools": {"type": "array", "items": {"enum": list(policy.TOOL_CATALOG)}},
        "write_globs": {**_str_list, "description": "Workspace-relative globs the worker may write."},
        "bash_prefixes": {**_str_list, "description": "Command prefixes the worker may run, e.g. 'python -m pytest'."},
        "effort": {"enum": list(policy.ALLOWED_EFFORT)},
        "max_turns": {"type": "integer"},
        "max_budget_usd": {"type": "number"},
        "success_criteria": {
            **_str_list,
            "description": "Statements a reviewer can check by reading the workspace.",
        },
    },
}

GUARDIAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "reason", "tighten", "rules"],
    "properties": {
        "verdict": {"enum": ["approve", "reject"]},
        "reason": {"type": "string"},
        "tighten": {
            "type": "object",
            "additionalProperties": False,
            "description": "Optional narrower values. Omit a field to leave it unchanged.",
            "properties": {
                "tools": {"type": "array", "items": {"enum": list(policy.TOOL_CATALOG)}},
                "write_globs": _str_list,
                "bash_prefixes": _str_list,
                "max_budget_usd": {"type": "number"},
                "max_turns": {"type": "integer"},
            },
        },
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["tool", "field", "pattern", "reason"],
                "properties": {
                    "tool": {"enum": list(policy.TOOL_CATALOG) + ["*"]},
                    "field": {"type": "string", "description": "Tool input field, e.g. command, file_path, url, query."},
                    "pattern": {"type": "string", "description": "Python regex; the call is denied when it matches."},
                    "reason": {"type": "string"},
                },
            },
        },
    },
}

VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["criteria", "passed", "retry_could_help", "summary"],
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["criterion", "met", "evidence"],
                "properties": {
                    "criterion": {"type": "string"},
                    "met": {"type": "boolean"},
                    "evidence": {"type": "string"},
                },
            },
        },
        "passed": {"type": "boolean"},
        "retry_could_help": {
            "type": "boolean",
            "description": "False when a more capable worker could not change the outcome, e.g. a blocked resource.",
        },
        "summary": {"type": "string"},
    },
}
