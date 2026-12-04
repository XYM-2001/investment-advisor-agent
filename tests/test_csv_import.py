"""Tests for Fidelity & Vanguard CSV parsing and inbox auto-importer."""

from __future__ import annotations

import shutil
from pathlib import Path

from invest_agent.config import load_settings
from invest_agent.ingest.csv_import import (
    import_csv_file,
    parse_fidelity_history,
    parse_fidelity_positions,
    parse_vanguard_ofx_csv,
    scan_inbox_and_import,
)
from invest_agent.store import PortfolioStore

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_fidelity_positions_and_lots():
    settings = load_settings()
    acct, holdings = parse_fidelity_positions(
        FIXTURES / "fidelity_positions.csv",
        "fidelity-taxable",
        settings.profile,
        settings.asset_classes,
    )
    assert acct.account_type == "taxable"
    assert acct.total_value == 87000.0
    assert len(holdings) == 3
    tickers = {h.ticker: h for h in holdings}
    assert tickers["VTI"].market_value == 56000.0
    assert tickers["VXUS"].cost_basis_total == 32500.0
    assert tickers["VXUS"].basis_source == "average"
    assert tickers["SPAXX"].asset_class_mix == {"cash": 1.0}

    # With optional lot-level CSV
    parsed = import_csv_file(
        FIXTURES / "fidelity_positions.csv",
        "fidelity-taxable",
        settings.profile,
        settings.asset_classes,
        lots_path=FIXTURES / "fidelity_lots.csv",
    )
    _, lot_holdings, _ = parsed["fidelity-taxable"]
    vxus = next(h for h in lot_holdings if h.ticker == "VXUS")
    assert vxus.basis_source == "lot"
    assert len(vxus.lots) == 2
    assert vxus.cost_basis_total == 32500.0


def test_parse_fidelity_history():
    settings = load_settings()
    txs = parse_fidelity_history(
        FIXTURES / "fidelity_history.csv", "fidelity-taxable", settings.profile
    )
    assert len(txs) == 2
    assert txs[0].tx_type == "buy"
    assert txs[0].ticker == "VTI"
    assert txs[1].tx_type == "dividend"


def test_parse_vanguard_dual_section_and_401k():
    settings = load_settings()
    roth_acct, roth_holdings, roth_txs = parse_vanguard_ofx_csv(
        FIXTURES / "vanguard_roth.csv",
        "vanguard-roth",
        settings.profile,
        settings.asset_classes,
    )
    assert roth_acct.account_type == "roth_ira"
    assert roth_acct.total_value == 51500.0
    assert len(roth_holdings) == 2
    assert len(roth_txs) == 1
    assert roth_txs[0].tx_type == "buy"
    assert roth_txs[0].ticker == "VTSAX"

    k401_acct, k401_holdings, _ = parse_vanguard_ofx_csv(
        FIXTURES / "vanguard_401k.csv",
        "vanguard-401k",
        settings.profile,
        settings.asset_classes,
    )
    assert k401_acct.account_type == "401k"
    assert k401_acct.total_value == 110000.0
    assert len(k401_holdings) == 3


def test_inbox_auto_import_and_archive(tmp_path: Path):
    settings = load_settings()
    inbox = tmp_path / "downloads"
    imported = tmp_path / "imported"
    inbox.mkdir()
    shutil.copy(FIXTURES / "fidelity_positions.csv", inbox / "Portfolio_Positions_Nov-20-2026.csv")
    shutil.copy(FIXTURES / "vanguard_roth.csv", inbox / "OfxDownload_roth.csv")
    shutil.copy(FIXTURES / "vanguard_401k.csv", inbox / "OfxDownload_401k.csv")

    store = PortfolioStore(tmp_path / "portfolio.db")
    msgs = scan_inbox_and_import(
        inbox, imported, store, settings.profile, settings.asset_classes
    )
    assert len(msgs) == 3
    assert len(list(inbox.glob("*.csv"))) == 0
    assert len(list(imported.glob("*.csv"))) == 3
    snap = store.latest_snapshot()
    assert snap is not None
    assert len(snap.accounts) == 3
    assert round(sum(a.total_value for a in snap.accounts), 2) == 248500.0
