"""Tests for the ``.env`` loader (app/env.py)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.env import ALLOWED_KEYS, load_env


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Start every test with the loaded keys unset."""
    for key in ALLOWED_KEYS:
        monkeypatch.delenv(key, raising=False)


def write_env(tmp_path, text: str) -> str:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_a_missing_file_is_not_an_error(tmp_path):
    assert load_env(tmp_path / "nope.env") == {}


def test_values_are_loaded(tmp_path):
    path = write_env(tmp_path, "LLM_MODEL=gpt-4o\n")
    applied = load_env(path)
    assert applied == {"LLM_MODEL": "gpt-4o"}
    assert os.environ["LLM_MODEL"] == "gpt-4o"


def test_comments_and_blank_lines_are_ignored(tmp_path):
    path = write_env(
        tmp_path,
        "# a comment\n\nLLM_MODEL=gpt-4o\n\n  # another comment\n",
    )
    assert load_env(path) == {"LLM_MODEL": "gpt-4o"}


def test_quotes_are_stripped(tmp_path):
    path = write_env(tmp_path, "LLM_MODEL='gpt-4o'\nLLM_BASE_URL=\"https://x/v1\"\n")
    applied = load_env(path)
    assert applied["LLM_MODEL"] == "gpt-4o"
    assert applied["LLM_BASE_URL"] == "https://x/v1"


def test_export_prefix_is_accepted(tmp_path):
    path = write_env(tmp_path, "export LLM_MODEL=gpt-4o\n")
    assert load_env(path) == {"LLM_MODEL": "gpt-4o"}


def test_unknown_keys_are_ignored(tmp_path):
    path = write_env(tmp_path, "SECRET_TOKEN=abc\nLLM_MODEL=gpt-4o\n")
    applied = load_env(path)
    assert applied == {"LLM_MODEL": "gpt-4o"}
    assert "SECRET_TOKEN" not in os.environ


def test_existing_environment_variables_win(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "already-set")
    path = write_env(tmp_path, "LLM_MODEL=gpt-4o\nLLM_BASE_URL=https://x/v1\n")
    applied = load_env(path)
    # The existing value is untouched; the missing one is filled in.
    assert os.environ["LLM_MODEL"] == "already-set"
    assert applied.get("LLM_MODEL") is None
    assert applied["LLM_BASE_URL"] == "https://x/v1"


def test_a_line_without_an_equals_sign_is_ignored(tmp_path):
    path = write_env(tmp_path, "garbage\nLLM_MODEL=gpt-4o\n")
    assert load_env(path) == {"LLM_MODEL": "gpt-4o"}


def test_the_allowed_keys_cover_what_the_compiler_reads():
    from app import compiler, llm

    assert "LLM_API_KEY" in ALLOWED_KEYS
    assert "LLM_BASE_URL" in ALLOWED_KEYS
    assert "LLM_MODEL" in ALLOWED_KEYS
    assert "COMPILER_MODE" in ALLOWED_KEYS

    # Every LLM_* key the code reads must be loadable from .env.
    sources = [
        Path(llm.__file__).read_text(encoding="utf-8"),
        Path(compiler.__file__).read_text(encoding="utf-8"),
    ]
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_API_STYLE"):
        assert any(f'os.environ.get("{key}")' in source for source in sources), key
        assert key in ALLOWED_KEYS, key


def test_the_compiler_reads_the_mode_and_the_key():
    from app import compiler

    source = Path(compiler.__file__).read_text(encoding="utf-8")
    assert 'os.environ.get("COMPILER_MODE"' in source
    assert 'os.environ.get("LLM_API_KEY"' in source
