"""Loads the project's .env before any submodule reads the environment."""

import os
from pathlib import Path


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("\"'")
    if not values.get("ANTHROPIC_AUTH_TOKEN"):
        return  # template not filled in yet: leave the environment alone
    for key, value in values.items():
        if value or key == "ANTHROPIC_API_KEY":  # an empty API key is deliberate
            os.environ[key] = value


if not os.environ.get("HARNESS_SKIP_DOTENV"):
    _load_env(Path(__file__).resolve().parent.parent / ".env")
