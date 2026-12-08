"""Tests for alerts deduplication and Plaid provider with real plaid-python request models."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from invest_agent.alerts import evaluate_alerts, notify_report_ready
from invest_agent.analytics.bundle import build_analysis_bundle
from invest_agent.config import load_settings
from invest_agent.ingest.plaid_provider import PlaidProvider
from invest_agent.store import PortfolioStore
from tests.test_analytics import _build_fixture_snapshot


def test_alerts_evaluation_and_deduplication(tmp_path: Path):
    settings = load_settings()
    store = PortfolioStore(tmp_path / "p.db")
    snap = _build_fixture_snapshot()
    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )
    bundle.watchlist_tickers = ["AAPL"]

    with patch(
        "invest_agent.alerts.get_quote_cached",
        return_value={"ticker": "AAPL", "price": 230.0, "change_pct": -4.2},
    ):
        first = evaluate_alerts(settings, store, bundle, price_move_threshold_pct=3.0)
        assert any("AAPL" in msg for _, msg in first)
        assert any("TLH opportunity" in msg for _, msg in first)
        assert any("Allocation drift alert" in msg for _, msg in first)

        # Second call within 24h deduplicates identical alerts
        second = evaluate_alerts(settings, store, bundle, price_move_threshold_pct=3.0)
        assert second == []


def test_alerts_scrub_account_names_and_report_push(tmp_path: Path):
    settings = load_settings()
    settings.ntfy_url = "https://ntfy.sh/test-topic-123"
    store = PortfolioStore(tmp_path / "p.db")
    snap = _build_fixture_snapshot()
    for a in snap.accounts:
        a.label = f"John Doe Secret {a.account_type} ****9999"
    bundle = build_analysis_bundle(
        snap, settings.profile, settings.asset_classes, settings.tax_limits
    )

    alerts = evaluate_alerts(settings, store, bundle)
    joined = "\n".join(msg for _, msg in alerts)
    assert "John Doe" not in joined
    assert "9999" not in joined

    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    with patch("invest_agent.alerts.requests.post", return_value=mock_resp) as mock_post:
        res = notify_report_ready(settings, tmp_path / "2026-11-21.md", bundle)
        assert res == "ntfy.sh"
        assert mock_post.call_count == 1
        sent_body = mock_post.call_args.kwargs["data"].decode("utf-8")
        assert "John Doe" not in sent_body
        assert "reports/latest.md" in sent_body


def test_gmail_smtp_report_email_strips_app_password_spaces(tmp_path: Path):
    settings = load_settings()
    settings.ntfy_url = ""
    settings.smtp_host = "smtp.gmail.com"
    settings.smtp_port = 587
    settings.smtp_user = "user@example.com"
    settings.smtp_password = "abcd efgh ijkl mnop"
    settings.smtp_to = "user@example.com"

    report_file = tmp_path / "2026-11-21.md"
    report_file.write_text("# Report\n\n| A | B |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8")

    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp
    with patch("invest_agent.alerts.smtplib.SMTP", return_value=mock_smtp):
        res = notify_report_ready(settings, report_file, bundle=None)

    assert res == "smtp"
    mock_smtp.starttls.assert_called_once()
    mock_smtp.login.assert_called_once_with("user@example.com", "abcdefghijklmnop")
    sent_msg = mock_smtp.send_message.call_args[0][0]
    assert sent_msg["Subject"] == "Invest Agent Report — 2026-11-21"
    assert sent_msg.is_multipart()
    html_part = sent_msg.get_body(preferencelist=("html",))
    assert html_part is not None
    assert "<table>" in html_part.get_content()

    # latest.md extracts the date from the Markdown header instead of using "latest"
    latest_file = tmp_path / "latest.md"
    latest_file.write_text("# Portfolio Report — 2026-12-07\n\nBody\n", encoding="utf-8")
    with patch("invest_agent.alerts.smtplib.SMTP", return_value=mock_smtp):
        res2 = notify_report_ready(settings, latest_file, bundle=None)
    assert res2 == "smtp"
    sent_msg2 = mock_smtp.send_message.call_args[0][0]
    assert sent_msg2["Subject"] == "Invest Agent Report — 2026-12-07"


def test_plaid_provider_real_models_filtering_and_cache():
    fake_client = MagicMock()
    fake_client.investments_holdings_get.return_value = {
        "accounts": [
            {
                "account_id": "acc_checking",
                "name": "Fidelity Checking",
                "type": "depository",
                "subtype": "checking",
                "mask": "0001",
                "balances": {"current": 5000.0},
            },
            {
                "account_id": "acc_1",
                "name": "Fidelity Individual",
                "type": "investment",
                "subtype": "brokerage",
                "mask": "1234",
                "balances": {"current": 10000.0},
            },
            {
                "account_id": "acc_2",
                "name": "Vanguard Roth IRA",
                "type": "investment",
                "subtype": "roth",
                "mask": "5678",
                "balances": {"current": 20000.0},
            },
        ],
        "securities": [
            {"security_id": "sec_vti", "ticker_symbol": "VTI", "name": "Vanguard Total Stock"}
        ],
        "holdings": [
            {
                "account_id": "acc_1",
                "security_id": "sec_vti",
                "quantity": 35.0,
                "institution_price": 285.71,
                "institution_value": 10000.0,
                "cost_basis": 12000.0,
            }
        ],
    }
    fake_client.investments_transactions_get.side_effect = [
        {
            "accounts": [{"account_id": "acc_2", "subtype": "roth"}],
            "securities": [{"security_id": "sec_vti", "ticker_symbol": "VTI"}],
            "total_investment_transactions": 2,
            "investment_transactions": [
                {
                    "investment_transaction_id": "tx_1",
                    "account_id": "acc_2",
                    "security_id": "sec_vti",
                    "date": date(2026, 11, 10),
                    "type": "buy",
                    "subtype": "buy",
                    "quantity": 5.0,
                    "amount": 1400.0,
                    "name": "Buy VTI",
                }
            ],
        },
        {
            "accounts": [{"account_id": "acc_2", "subtype": "roth"}],
            "securities": [{"security_id": "sec_vti", "ticker_symbol": "VTI"}],
            "total_investment_transactions": 2,
            "investment_transactions": [
                {
                    "investment_transaction_id": "tx_2",
                    "account_id": "acc_2",
                    "security_id": "sec_vti",
                    "date": date(2026, 10, 10),
                    "type": "buy",
                    "subtype": "buy",
                    "quantity": 3.0,
                    "amount": 840.0,
                    "name": "Buy VTI",
                }
            ],
        },
    ]

    settings = load_settings()
    with patch(
        "invest_agent.ingest.plaid_provider.get_secret",
        side_effect=lambda k: "tok" if k.endswith(":fidelity") else None,
    ):
        prov = PlaidProvider(
            item_names=["fidelity"],
            client_id="cid",
            secret="sec",
            asset_classes_cfg=settings.asset_classes,
            client=fake_client,
        )
        accts = prov.list_accounts()
        # Checking account is filtered out; only 2 investment accounts remain
        assert len(accts) == 2
        assert [a.account_id for a in accts] == ["acc_1", "acc_2"]
        assert accts[1].account_type == "roth_ira"

        holdings = prov.holdings()
        assert len(holdings) == 1
        assert holdings[0].ticker == "VTI"
        assert holdings[0].basis_source == "average"
        # Holdings endpoint called only ONCE across list_accounts() + holdings()
        assert fake_client.investments_holdings_get.call_count == 1

        txs = prov.transactions(days=730)
        assert len(txs) == 2
        assert fake_client.investments_transactions_get.call_count == 2
        assert txs[0].account_type == "roth_ira"
        assert txs[0].tx_type == "buy"


def test_plaid_cit_and_user_holdings_classification():
    fake_client = MagicMock()
    fake_client.investments_holdings_get.return_value = {
        "accounts": [
            {
                "account_id": "acc_401k",
                "name": "Company 401(k)",
                "type": "investment",
                "subtype": "401k",
                "mask": "4010",
                "balances": {"current": 70000.0},
            },
            {
                "account_id": "acc_roth",
                "name": "Roth IRA",
                "type": "investment",
                "subtype": "roth",
                "mask": "9001",
                "balances": {"current": 50000.0},
            },
        ],
        "securities": [
            {
                "security_id": "sec_cit500",
                "ticker_symbol": None,
                "name": "Instl 500 Index Trust",
                "type": "mutual fund",
                "is_cash_equivalent": False,
            },
            {
                "security_id": "sec_cash",
                "ticker_symbol": None,
                "name": "Settlement Cash",
                "type": "cash",
                "is_cash_equivalent": True,
            },
            {
                "security_id": "sec_vemrx",
                "ticker_symbol": "VEMRX",
                "name": "Vanguard Emerging Markets",
                "type": "mutual fund",
                "is_cash_equivalent": False,
            },
            {
                "security_id": "sec_qqqm",
                "ticker_symbol": "QQQM",
                "name": "Invesco NASDAQ 100 ETF",
                "type": "etf",
                "is_cash_equivalent": False,
            },
            {
                "security_id": "sec_amd",
                "ticker_symbol": "AMD",
                "name": "Advanced Micro Devices Inc.",
                "type": "equity",
                "is_cash_equivalent": False,
            },
        ],
        "holdings": [
            {"account_id": "acc_401k", "security_id": "sec_cit500", "quantity": 100, "institution_price": 450, "institution_value": 45000},
            {"account_id": "acc_401k", "security_id": "sec_vemrx", "quantity": 100, "institution_price": 35, "institution_value": 3500},
            {"account_id": "acc_roth", "security_id": "sec_cash", "quantity": 500, "institution_price": 1, "institution_value": 500},
            {"account_id": "acc_roth", "security_id": "sec_qqqm", "quantity": 60, "institution_price": 200, "institution_value": 12000},
            {"account_id": "acc_roth", "security_id": "sec_amd", "quantity": 50, "institution_price": 150, "institution_value": 7500},
        ],
    }

    settings = load_settings()
    with patch(
        "invest_agent.ingest.plaid_provider.get_secret",
        side_effect=lambda k: "tok" if k.endswith(":vanguard") else None,
    ):
        prov = PlaidProvider(
            item_names=["vanguard"],
            client_id="cid",
            secret="sec",
            asset_classes_cfg=settings.asset_classes,
            client=fake_client,
        )
        holdings = {h.ticker: h for h in prov.holdings()}
        assert "M219" in holdings
        assert holdings["M219"].asset_class_mix == {"us_stock": 1.0}
        assert holdings["M219"].unclassified is False
        assert holdings["M219"].is_broad_index is True

        assert holdings["CASH"].asset_class_mix == {"cash": 1.0}
        assert holdings["VEMRX"].asset_class_mix == {"intl_stock": 1.0}
        assert holdings["VEMRX"].is_broad_index is True
        assert holdings["QQQM"].asset_class_mix == {"us_stock": 1.0}
        assert holdings["QQQM"].is_broad_index is True
        assert holdings["AMD"].asset_class_mix == {"us_stock": 1.0}
        assert holdings["AMD"].is_broad_index is False
        assert holdings["AMD"].unclassified is False


def test_plaid_synthesizes_missing_fidelity_core_cash():
    fake_client = MagicMock()
    fake_client.investments_holdings_get.return_value = {
        "accounts": [
            {
                "account_id": "fid_tax",
                "name": "Individual - TOD",
                "type": "investment",
                "subtype": "brokerage",
                "mask": "1111",
                "balances": {"available": 1500.0, "current": 52500.0},
            }
        ],
        "securities": [
            {"security_id": "sec_fzrox", "ticker_symbol": "FZROX", "name": "Fidelity ZERO Total Market"}
        ],
        "holdings": [
            {
                "account_id": "fid_tax",
                "security_id": "sec_fzrox",
                "quantity": 1000.0,
                "institution_price": 50.0,
                "institution_value": 50000.0,
                "cost_basis": 45000.0,
            }
        ],
    }

    settings = load_settings()
    with patch(
        "invest_agent.ingest.plaid_provider.get_secret",
        side_effect=lambda k: "tok" if k.endswith(":fidelity") else None,
    ):
        prov = PlaidProvider(
            item_names=["fidelity"],
            client_id="cid",
            secret="sec",
            asset_classes_cfg=settings.asset_classes,
            client=fake_client,
        )
        holdings = {h.ticker: h for h in prov.holdings()}
        assert "SPAXX" in holdings
        assert holdings["SPAXX"].market_value == 2500.0
        assert holdings["SPAXX"].asset_class_mix == {"cash": 1.0}
        assert holdings["SPAXX"].account_type == "taxable"
