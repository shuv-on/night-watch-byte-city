"""Load a local ``.env`` file into ``os.environ``.

The service is normally configured with real environment variables (Render,
Docker, the shell).  This module adds one convenience: a ``.env`` file next to
the project root is read at import time so ``LLM_API_KEY`` and friends do not
have to be exported by hand.

Rules:

* Real environment variables always win -- ``.env`` never overrides them.
* The file is optional; a missing ``.env`` is not an error.
* ``.env`` is gitignored and must never be committed.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Keys the loader is allowed to read from ``.env``.
ALLOWED_KEYS = frozenset(
    {
        "LLM_API_KEY",
        "LLM_API_KEY_HEADER",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_API_STYLE",
        "LLM_MAX_TOKENS",
        "LLM_TIMEOUT_SECONDS",
        "COMPILER_MODE",
        "APP_PORT",
    }
)


def _parse(text: str) -> dict[str, str]:
    """Parse ``KEY=value`` lines.  Blank lines and ``#`` comments are ignored."""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in ALLOWED_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_env(path: str | Path | None = None) -> dict[str, str]:
    """Load ``.env`` into ``os.environ`` without overriding existing values.

    Returns the values that were applied.
    """
    if path is None:
        path = Path(__file__).resolve().parent.parent / ".env"
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}

    applied: dict[str, str] = {}
    for key, value in _parse(text).items():
        if key in os.environ:
            continue
        os.environ[key] = value
        applied[key] = value
    return applied
