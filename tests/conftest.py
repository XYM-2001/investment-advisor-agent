"""Pytest fixtures ensuring tests always run against profile.example.yaml, never user personal profile.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_test_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    example_profile = Path(__file__).resolve().parents[1] / "config" / "profile.example.yaml"
    monkeypatch.setenv("INVEST_AGENT_PROFILE", str(example_profile))
    monkeypatch.setenv("LLM_SHARE_DOLLARS", "false")
    monkeypatch.setenv("DAILY_DIGEST_ENABLED", "true")
    for var in ("NTFY_URL", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_TO"):
        monkeypatch.setenv(var, "")
