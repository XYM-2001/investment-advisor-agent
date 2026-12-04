"""Tests for privacy redaction, LLM backends, caching, call budgets, number checker, and report fallback."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from invest_agent.agents.advisor import run_advisor
from invest_agent.agents.critic import deterministic_number_check
from invest_agent.agents.llm import (
    AgyCLIBackend,
    GeminiAPIBackend,
    GeminiCLIBackend,
    LLMBudgetExceededError,
    LLMClient,
    LLMError,
    LLMUnavailableError,
    NullBackend,
)
from invest_agent.agents.redact import redact_bundle_for_llm
from invest_agent.config import load_settings
from invest_agent.ingest.csv_import import import_csv_file
from invest_agent.orchestrator import run_report_pipeline
from invest_agent.store import PortfolioStore
from tests.test_analytics import _build_fixture_snapshot

FIXTURES = Path(__file__).parent / "fixtures"


def test_privacy_redaction_strips_account_numbers_and_rounds_dollars():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    from invest_agent.analytics.bundle import build_analysis_bundle

    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )
    redacted = redact_bundle_for_llm(bundle, settings.profile, share_dollars=False)
    blob = json.dumps(redacted)

    # No account numbers or raw account IDs anywhere
    assert "Z12345678" not in blob
    assert "87654321" not in blob
    assert "99887766" not in blob
    assert "fidelity-taxable" not in blob
    assert "vanguard-roth" not in blob
    assert "vanguard-401k" not in blob
    assert "Taxable" in blob
    assert "Roth IRA" in blob
    assert "401k" in blob

    # Dollars rounded to nearest $100
    assert redacted["privacy_mode"]["dollars_exact"] is False
    # 248,500 is already a multiple of 100; check an odd value like 5940 -> 5900
    us_row = next(r for r in redacted["allocation"]["household"] if r["asset_class"] == "us_stock")
    assert us_row["dollars"] % 100 == 0


def test_advisor_prompt_contains_no_account_numbers(tmp_path: Path):
    settings = load_settings()
    snap = _build_fixture_snapshot()
    from invest_agent.analytics.bundle import build_analysis_bundle

    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )
    captured_prompts: list[str] = []

    class FakeBackend:
        def generate(self, prompt: str, model: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "executive_summary": "Total portfolio is $248,500 with 71.4% US stock.",
                    "allocation_commentary": "US stock is 71.4% vs 60.0% target.",
                    "tax_strategy_commentary": "VXUS has $3,500 unrealized loss.",
                    "year_end_actions": ["Review 401k contributions."],
                    "action_checklist": ["Direct new contributions to bonds."],
                }
            )

    llm = LLMClient(FakeBackend(), store=PortfolioStore(tmp_path / "p.db"), max_calls_per_run=6)
    out = run_advisor(bundle, settings.profile, llm, "gemini-2.5-pro", share_dollars=False)
    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]
    for secret_str in ("Z12345678", "87654321", "99887766", "fidelity-taxable", "vanguard-roth", "vanguard-401k"):
        assert secret_str not in prompt
    assert out.executive_summary.startswith("Total portfolio")


def test_deterministic_number_checker_catches_hallucination():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    from invest_agent.analytics.bundle import build_analysis_bundle

    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )
    ok = deterministic_number_check(
        ["Portfolio is $248,500 with 60.0% target US stock."],
        bundle,
        settings.profile,
        settings.tax_limits,
        share_dollars=False,
    )
    assert ok.passed is True

    bad = deterministic_number_check(
        ["Portfolio is $999,123 with 42.7% mystery allocation."],
        bundle,
        settings.profile,
        settings.tax_limits,
        share_dollars=False,
    )
    assert bad.passed is False
    assert "$999,123" in bad.unmatched_tokens
    assert "42.7%" in bad.unmatched_tokens


def test_llm_cache_and_budget_enforcement(tmp_path: Path):
    store = PortfolioStore(tmp_path / "p.db")
    backend = MagicMock()
    backend.generate.return_value = "cached answer"
    client = LLMClient(backend, store=store, max_calls_per_run=1)

    assert client.complete("prompt-1", "gemini-2.5-flash") == "cached answer"
    assert client.calls_made == 1
    # Cache hit does not consume budget or call backend again
    assert client.complete("prompt-1", "gemini-2.5-flash") == "cached answer"
    assert client.calls_made == 1
    assert client.cache_hits == 1
    assert backend.generate.call_count == 1

    # Different prompt exceeds budget of 1
    with pytest.raises(LLMBudgetExceededError):
        client.complete("prompt-2", "gemini-2.5-flash")


def test_gemini_cli_backend_mocked_and_missing():
    backend = GeminiCLIBackend()
    with patch.dict("os.environ", {"GEMINI_API_KEY": "stray-key", "GOOGLE_API_KEY": "stray-gkey"}), patch(
        "shutil.which", return_value="C:\\npm\\gemini.cmd"
    ), patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({"response": "ok-cli"}), stderr=""
        ),
    ) as mock_run:
        assert backend.generate("hello", "gemini-2.5-flash") == "ok-cli"
        assert "--output-format" in mock_run.call_args[0][0]
        passed_env = mock_run.call_args.kwargs["env"]
        assert "GEMINI_API_KEY" not in passed_env
        assert "GOOGLE_API_KEY" not in passed_env

    # Missing CLI gives clear install instructions
    with patch("shutil.which", return_value=None):
        with pytest.raises(LLMUnavailableError, match="npm.cmd install -g @google/gemini-cli"):
            backend.generate("hello", "gemini-2.5-flash")


def test_agy_cli_backend_mocked_and_missing():
    backend = AgyCLIBackend()
    with patch.dict("os.environ", {"GEMINI_API_KEY": "stray-key", "GOOGLE_API_KEY": "stray-gkey"}), patch(
        "shutil.which", return_value="C:\\Users\\x\\AppData\\Local\\agy\\bin\\agy.exe"
    ), patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({"status": "SUCCESS", "response": "ok-agy"}), stderr=""
        ),
    ) as mock_run:
        assert backend.generate("hello", "gemini-2.5-pro") == "ok-agy"
        cmd = mock_run.call_args[0][0]
        assert "--output-format" in cmd
        assert "gemini-4-neon-medium" in cmd
        passed_env = mock_run.call_args.kwargs["env"]
        assert "GEMINI_API_KEY" not in passed_env
        assert "GOOGLE_API_KEY" not in passed_env

    with patch.dict("os.environ", {"LOCALAPPDATA": ""}, clear=False), patch(
        "shutil.which", return_value=None
    ):
        with pytest.raises(LLMUnavailableError, match="antigravity.google/cli/install.ps1"):
            backend.generate("hello", "gemini-3.8-flash-medium")


def test_agy_cli_long_prompt_goes_over_stdin_not_argv():
    backend = AgyCLIBackend()
    long_prompt = "SECRET-PAYLOAD " * 2500  # ~37k chars, over the Windows command-line limit
    stream_out = "\n".join(
        [
            json.dumps({"event": "init", "init": {"model": "x"}}),
            json.dumps(
                {"event": "result", "result": {"status": "SUCCESS", "response": "ok-long"}}
            ),
        ]
    )
    with patch("shutil.which", return_value="C:\\agy\\agy.exe"), patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=stream_out, stderr=""),
    ) as mock_run:
        assert backend.generate(long_prompt, "gemini-2.5-pro") == "ok-long"

    cmd = mock_run.call_args[0][0]
    assert "stream-json" in cmd
    assert "--print=" in cmd
    assert not any("SECRET-PAYLOAD" in str(part) for part in cmd)
    sent = json.loads(mock_run.call_args.kwargs["input"].strip())
    assert sent["event"] == "user"
    assert "SECRET-PAYLOAD" in sent["message"]["content"]


def test_agy_cli_oserror_becomes_llm_error():
    backend = AgyCLIBackend()
    with patch("shutil.which", return_value="C:\\agy\\agy.exe"), patch(
        "subprocess.run", side_effect=FileNotFoundError("[WinError 206] The filename or extension is too long")
    ):
        with pytest.raises(LLMError, match="could not be launched"):
            backend.generate("hello", "gemini-2.5-pro")


def test_gemini_api_backend_429_retry():
    backend = GeminiAPIBackend(api_key="fake-key", max_retries=2, base_delay=0.01)
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = [
        RuntimeError("429 RESOURCE_EXHAUSTED"),
        SimpleNamespace(text="ok-api"),
    ]
    with patch("google.genai.Client", return_value=mock_client):
        assert backend.generate("hi", "gemini-2.5-flash") == "ok-api"
    assert mock_client.models.generate_content.call_count == 2


def test_null_backend():
    with pytest.raises(LLMUnavailableError):
        NullBackend().generate("hi", "gemini-2.5-flash")


def test_report_pipeline_no_llm_and_missing_cli_graceful_fallback(tmp_path: Path):
    settings = load_settings()
    settings.data_dir = tmp_path / "data"
    settings.reports_dir = tmp_path / "reports"
    store = PortfolioStore(settings.data_dir / "portfolio.db")

    for csv_name, acct_id in [
        ("fidelity_positions.csv", "fidelity-taxable"),
        ("vanguard_roth.csv", "vanguard-roth"),
        ("vanguard_401k.csv", "vanguard-401k"),
    ]:
        parsed = import_csv_file(
            FIXTURES / csv_name, acct_id, settings.profile, settings.asset_classes
        )
        acct, h, t = parsed[acct_id]
        assert acct is not None
        store.upsert_account_data(acct, h, t, source="test")

    # 1. --no-llm mode
    out_path, md, warnings = run_report_pipeline(settings, store, no_llm=True)
    assert out_path.exists()
    assert "## Top Action Plan (Start Here)" in md
    assert "## 1. Allocation & Rebalancing" in md
    assert "$248,500.00" in md
    assert "### Exact Dollar Rebalance Trades" in md
    assert "Tax-Loss Harvesting" in md
    assert "### 401(k) Target Fund Mix" in md
    assert "not financial, tax, or investment advice" in md.lower()

    # 2. gemini_cli missing -> graceful fallback + still writes template report
    settings.llm_backend = "gemini_cli"
    with patch("shutil.which", return_value=None):
        out_path2, md2, warnings2 = run_report_pipeline(settings, store, no_llm=False)
    assert out_path2.exists()
    assert any("npm.cmd install -g @google/gemini-cli" in w for w in warnings2)
    assert "## Top Action Plan (Start Here)" in md2
