# Adaptive Harness

A self-configuring agent with a guardian, built on the Claude Agent SDK.

For each task, one agent proposes the harness the work should run under, a second agent narrows it and writes guardrails, and plain code enforces all of it. The agent that does the work never edits its own harness.

## How a run works

1. **Architect** reads the task and proposes a manifest: system prompt, tools, writable paths, allowed shell commands, effort level, budget, and success criteria.
2. **Router** (`harness/router.py`) picks the worker's model from the results of earlier runs. This is code; no language model is involved.
3. **Policy floor** (`harness/policy.py`) checks the manifest. No agent can change it.
4. **Guardian** sees only the task and the manifest. It can narrow the manifest and add deny rules. Anything it returns that is wider than the proposal is ignored by code.
5. **Tiered approval**, by a risk tier that code computes:
   - Low (read-only): runs without asking.
   - Medium (write or web): needs a human approval the first time for a task type. Later runs start on their own as long as they ask for nothing beyond what was approved.
   - High (shell): needs approval on every run.
6. **Worker** runs under the final manifest. Every tool call passes through `Gate` before it executes, and is logged.
7. **Verifier** is a separate, read-only session that checks the success criteria against the files in the workspace. It treats the worker's report as a claim, not as evidence.
8. **Escalation after failure**: if the verifier rejects the work, the same task is retried on the next stronger model. Tools and limits stay the same.
9. **Profile memory** stores the outcome in `state/profiles.json`. Only a verified pass replaces the stored harness for a task type.

## How the router decides

`HARNESS_ALLOWED_MODELS` is a ladder that you write: cheapest model first, strongest last.

- For each task type, the number of runs and passes is recorded per model.
- The router takes the cheapest model that has not been shown to fail. A model is skipped once it has at least 2 runs and a pass rate below 70%.
- If every model is below the threshold, the one with the best pass rate is used.
- After a failed review the run moves one step up the ladder, at most 2 times. The verifier's findings are passed to the next attempt.
- If the verifier judges that a stronger model would not change the outcome (for example, a resource the policy blocks), the run does not escalate.

The three numbers are at the top of `harness/router.py`.

## What the guardrails cover

- The worker reads and writes only inside the workspace. Paths that escape it through `..`, absolute paths, symlinks, or glob patterns are denied.
- `.env` files, keys, tokens, `.ssh`, `.git`, `.claude`, and the harness's own code and state are never opened, whatever the manifest says. Add your own with `HARNESS_PROTECTED_GLOBS`.
- Shell runs one simple command per call, only with an approved prefix. Chaining, substitution, and redirection are denied.
- The guardian can only tighten: fewer tools, narrower paths, lower budget, extra deny rules.
- An approval is spent once, and a request for more than was approved asks again.

## Install

Requires Python 3.10 or later.

```bash
uv venv .venv --python 3.11
```

```bash
uv pip install --python .venv/bin/python -r requirements.txt
```

```bash
cp .env.example .env
```

Then fill in `.env`: your key, the model ladder, and the model for the control roles. The file is git-ignored.

You can use the Anthropic API directly, or any Anthropic-compatible gateway such as OpenRouter. Models must support tool calling.

## Run

The workspace is the folder the worker may touch. It must be separate from this repository.

```bash
.venv/bin/python -m harness.run run "describe the task" --workspace /path/to/folder
```

When approval is needed and the terminal is not interactive, the request waits in a queue:

```bash
.venv/bin/python -m harness.run approvals
```

```bash
.venv/bin/python -m harness.run approve ID
```

```bash
.venv/bin/python -m harness.run resume ID
```

Stored profiles and per-model results:

```bash
.venv/bin/python -m harness.run profiles
```

The tests make no model calls:

```bash
.venv/bin/python -m pytest tests -q
```

## Layout

| File | Role |
| --- | --- |
| `harness/policy.py` | Immutable floor, risk tiers, and `Gate`, which decides every tool call |
| `harness/router.py` | Outcome-based model choice and escalation |
| `harness/agents.py` | The four roles: architect, guardian, worker, verifier |
| `harness/memory.py` | Profile memory, approval queue, run log |
| `harness/run.py` | Command line and orchestration |
| `tests/` | Policy, router, and full-flow tests with the model calls stubbed |

## Limitations

- Once shell access is approved, the program it launches (a Python script, say) is no longer under `Gate`. That is why shell always needs approval. The next step here is the SDK's `sandbox` option.
- A retry runs in the same workspace, so files from the failed attempt are still there.
- The budget cap applies per attempt. With escalation, one task can cost up to three times the manifest's cap.
- With non-Claude models the reported cost is the SDK's estimate and is not accurate.
- A weaker model in the guardian role reviews less well. The policy floor and `Gate` do not depend on model quality.
- Not built yet: skill and MCP discovery, changing the harness mid-run, and an entry gate that skips adaptation for simple tasks.
