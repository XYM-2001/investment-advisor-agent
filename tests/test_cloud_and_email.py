"""Tests for CI env-var secrets, encrypted state pack/unpack, broker email scanner, and workflow YAML."""

from __future__ import annotations

import io
import tarfile
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from cryptography.fernet import Fernet
from keyring.errors import NoKeyringError

from invest_agent.config import load_settings
from invest_agent.ingest.email_pending import (
    _is_duplicate_pending,
    parse_broker_confirmation_text,
)
from invest_agent.models import Transaction
from invest_agent.orchestrator import run_analysis
from invest_agent.secrets import get_secret
from invest_agent.state_crypto import _derive_fernet_key, pack_state, unpack_state
from invest_agent.store import PortfolioStore
from tests.test_analytics import _build_fixture_snapshot


def test_secrets_env_override_and_no_keyring_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLAID_ACCESS_TOKEN_FIDELITY", "access-prod-xyz")
    assert get_secret("plaid_access_token:fidelity") == "access-prod-xyz"

    monkeypatch.delenv("PLAID_ACCESS_TOKEN_FIDELITY", raising=False)
    monkeypatch.setattr("invest_agent.secrets.keyring.get_password", MagicMock(side_effect=NoKeyringError("headless")))
    assert get_secret("plaid_access_token:fidelity") is None


def test_multiline_invest_agent_env_bundle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("PLAID_ACCESS_TOKEN_FIDELITY", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("LLM_BACKEND", raising=False)
    monkeypatch.setenv(
        "INVEST_AGENT_ENV",
        "PLAID_ACCESS_TOKEN_FIDELITY=tok-bundle-123\nSMTP_USER=bundle@example.com\nLLM_BACKEND=none\n",
    )
    settings = load_settings(root=tmp_path)
    assert settings.smtp_user == "bundle@example.com"
    assert settings.llm_backend == "none"
    assert get_secret("plaid_access_token:fidelity") == "tok-bundle-123"


def test_state_crypto_roundtrip_wrong_key_and_path_traversal(tmp_path: Path):
    src_root = tmp_path / "src_root"
    (src_root / "data").mkdir(parents=True)
    (src_root / "config").mkdir(parents=True)
    (src_root / "reports").mkdir(parents=True)
    (src_root / "data" / "portfolio.db").write_bytes(b"sqlite-bytes")
    (src_root / "config" / "profile.yaml").write_text("birth_year: 1992\n", encoding="utf-8")
    (src_root / "reports" / "latest.md").write_text("# Report\n", encoding="utf-8")
    (src_root / "reports" / "latest_actions.json").write_text("{}", encoding="utf-8")

    enc_path = tmp_path / "state.enc"
    packed = pack_state(src_root, enc_path, "my-strong-passphrase")
    assert len(packed) == 4

    with pytest.raises(ValueError, match="Invalid STATE_ENCRYPTION_KEY"):
        unpack_state(enc_path, tmp_path / "bad_dst", "wrong-key")

    dst_root = tmp_path / "dst_root"
    extracted = unpack_state(enc_path, dst_root, "my-strong-passphrase")
    assert set(extracted) == set(packed)
    assert (dst_root / "config" / "profile.yaml").read_text(encoding="utf-8") == "birth_year: 1992\n"

    # Reject tar path traversal
    evil_buf = io.BytesIO()
    with tarfile.open(fileobj=evil_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("../evil.txt")
        data = b"nope"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    evil_enc = tmp_path / "evil.enc"
    evil_enc.write_bytes(Fernet(_derive_fernet_key("k")).encrypt(evil_buf.getvalue()))
    with pytest.raises(ValueError, match="unsafe tar member"):
        unpack_state(evil_enc, tmp_path / "evil_dst", "k")


def test_parse_broker_confirmations_and_filters():
    settings = load_settings()
    snap = _build_fixture_snapshot()
    dt = datetime(2026, 11, 24, 15, 30, tzinfo=timezone.utc)

    # 1. Spoofed sender rejected
    assert parse_broker_confirmation_text(
        "alerts@fidelity.evil.com",
        "Order Executed: Buy 10 shares of VTI",
        "Bought 10 shares of VTI",
        dt,
        snap,
        settings.profile,
        settings.asset_classes,
    ) == []

    # 2. Non-trade subjects filtered out
    for subj in ("Your monthly statement is ready", "Security verification code", "Dividend paid"):
        assert parse_broker_confirmation_text(
            "noreply@fidelity.com",
            subj,
            "Bought 10 shares of VTI",
            dt,
            snap,
            settings.profile,
            settings.asset_classes,
        ) == []

    # 3. Fidelity buy/sell share & dollar formats
    legs_nvda = parse_broker_confirmation_text(
        "Fidelity <alerts@fidelity.com>",
        "Trade Confirmation: Sold 15 shares of NVDA",
        "Your order to sell 15 shares of NVDA in Individual - TOD was executed.",
        dt,
        snap,
        settings.profile,
        settings.asset_classes,
    )
    assert len(legs_nvda) == 1
    assert legs_nvda[0].action == "sell"
    assert legs_nvda[0].ticker == "NVDA"
    assert legs_nvda[0].shares == 15.0
    assert legs_nvda[0].account_type == "taxable"

    legs_fzilx = parse_broker_confirmation_text(
        "alerts@fidelity.com",
        "Order Confirmation",
        "Bought $2,000.00 of FZILX in your brokerage account.",
        dt,
        snap,
        settings.profile,
        settings.asset_classes,
    )
    assert len(legs_fzilx) == 1
    assert legs_fzilx[0].action == "buy"
    assert legs_fzilx[0].ticker == "FZILX"
    assert legs_fzilx[0].dollars == 2000.0

    # 4. Vanguard 401(k) exchange format
    legs_401k = parse_broker_confirmation_text(
        "Vanguard <vanguard@eonline.vanguard.com>",
        "401(k) Exchange Confirmation",
        "We received your exchange from Instl 500 Index Trust (M219) to Developed Mkts Idx Trust (8561) for $10,000.00.",
        dt,
        snap,
        settings.profile,
        settings.asset_classes,
    )
    assert len(legs_401k) == 2
    assert legs_401k[0].action == "sell" and legs_401k[0].ticker == "M219"
    assert legs_401k[1].action == "buy" and legs_401k[1].ticker == "8561"
    assert legs_401k[0].dollars == 10000.0
    assert legs_401k[0].account_type == "401k"

    # 5. Deduplication of Received + Executed emails for same order
    legs_dup = parse_broker_confirmation_text(
        "alerts@fidelity.com",
        "Order Received: Sell 15 NVDA",
        "Sold 15 shares of NVDA.",
        dt,
        snap,
        settings.profile,
        settings.asset_classes,
    )
    assert _is_duplicate_pending(legs_dup[0], legs_nvda) is True


def test_parse_broker_confirmation_llm_fallback_scrubs_and_auto_settles(tmp_path: Path):
    settings = load_settings()
    store = PortfolioStore(tmp_path / "portfolio.db")
    snap = _build_fixture_snapshot()
    for acct in snap.accounts:
        store.upsert_account_data(
            acct,
            [h for h in snap.holdings if h.account_id == acct.account_id],
            [t for t in snap.transactions if t.account_id == acct.account_id],
            source="test",
        )

    mock_llm = MagicMock()
    mock_llm.complete.return_value = (
        '{"is_trade_order": true, "legs": [{"action": "buy", "ticker_or_fund": "VTI", "dollars": 3000.0, "shares": null}]}'
    )
    email_dt = datetime(2026, 11, 22, 14, 0, tzinfo=timezone.utc)
    legs = parse_broker_confirmation_text(
        "alerts@fidelity.com",
        "Trade Order Confirmation",
        "Account Z12345678 placed a market order for Vanguard Total Stock Market ETF worth three thousand dollars.",
        email_dt,
        snap,
        settings.profile,
        settings.asset_classes,
        llm=mock_llm,
        model="gemini-2.5-flash",
    )
    assert len(legs) == 1
    assert legs[0].ticker == "VTI"
    assert legs[0].dollars == 3000.0
    assert legs[0].placed_at == email_dt
    sent_prompt = mock_llm.complete.call_args[0][0]
    assert "Z12345678" not in sent_prompt

    # If Plaid already has the settled tx from 2026-11-23, run_analysis immediately settles it!
    store.add_pending_legs(legs)
    acct_tax = next(a for a in snap.accounts if a.account_id == "fidelity-taxable")
    h_tax = [h for h in snap.holdings if h.account_id == "fidelity-taxable"]
    t_tax = [t for t in snap.transactions if t.account_id == "fidelity-taxable"]
    t_tax.append(
        Transaction(
            tx_id="plaid-settled-vti",
            account_id="fidelity-taxable",
            account_type="taxable",
            tx_date=date(2026, 11, 23),
            tx_type="buy",
            ticker="VTI",
            shares=10.0,
            amount=3000.0,
            description="Settled",
        )
    )
    store.upsert_account_data(acct_tax, h_tax, t_tax, source="plaid")
    bundle = run_analysis(settings, store, as_of=date(2026, 11, 24))
    assert any("Settled" in n and "VTI" in n for n in bundle.pending_notes)


def test_weekly_workflow_yaml_valid():
    wf_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "weekly-report.yml"
    data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert data["name"] == "Weekly Portfolio Report"
    # Note: PyYAML parses unquoted `on:` as boolean True
    on_block = data.get("on") or data.get(True)
    assert "schedule" in on_block
    assert on_block["schedule"][0]["cron"] == "30 16 * * 0"
    assert "weekly-report" in data["jobs"]
