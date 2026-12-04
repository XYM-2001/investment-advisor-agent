"""yfinance news + SEC EDGAR fundamentals/filings for non-index tickers."""

from __future__ import annotations

from datetime import date
from typing import Any

import requests
import yfinance as yf

from invest_agent.store import PortfolioStore

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def fetch_yfinance_context(ticker: str, max_news: int = 5) -> dict[str, Any]:
    """Fetch summary info and recent news headlines via yfinance."""
    sym = ticker.upper()
    t = yf.Ticker(sym)
    summary: dict[str, Any] = {"ticker": sym, "news": [], "fundamentals": {}}
    try:
        info = t.info or {}
        summary["fundamentals"] = {
            "shortName": info.get("shortName"),
            "quoteType": info.get("quoteType"),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "marketCap": info.get("marketCap"),
            "trailingPE": info.get("trailingPE"),
            "forwardPE": info.get("forwardPE"),
            "dividendYield": info.get("dividendYield"),
            "expenseRatio": info.get("annualReportExpenseRatio") or info.get("netExpenseRatio"),
            "fiftyTwoWeekHigh": info.get("fiftyTwoWeekHigh"),
            "fiftyTwoWeekLow": info.get("fiftyTwoWeekLow"),
        }
    except Exception:
        pass

    try:
        raw_news = t.news or []
        items = []
        for item in raw_news[:max_news]:
            content = item.get("content") if isinstance(item, dict) and "content" in item else item
            if not isinstance(content, dict):
                continue
            title = content.get("title") or item.get("title") or ""
            pub = content.get("pubDate") or item.get("providerPublishTime") or ""
            if title:
                items.append({"title": str(title), "published": str(pub)})
        summary["news"] = items
    except Exception:
        pass

    return summary


def fetch_sec_edgar_filings(
    ticker: str, user_agent: str, store: PortfolioStore | None = None
) -> dict[str, Any]:
    """Fetch recent 10-K / 10-Q / 8-K filings from SEC EDGAR (individual stocks only)."""
    sym = ticker.upper()
    today_str = date.today().isoformat()
    cache_key = f"sec:{sym}"
    if store is not None:
        cached = store.get_price_cache(cache_key, today_str)
        if cached is not None:
            return cached

    headers = {"User-Agent": user_agent or "InvestAgent personal@example.com"}
    result: dict[str, Any] = {"ticker": sym, "cik": None, "recent_filings": []}
    try:
        resp = requests.get(SEC_TICKERS_URL, headers=headers, timeout=10)
        resp.raise_for_status()
        mapping = resp.json()
        cik: str | None = None
        for entry in mapping.values():
            if str(entry.get("ticker", "")).upper() == sym:
                cik = str(entry["cik_str"]).zfill(10)
                break
        if not cik:
            return result
        result["cik"] = cik
        sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        sub_resp = requests.get(sub_url, headers=headers, timeout=10)
        sub_resp.raise_for_status()
        recent = (sub_resp.json().get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        descs = recent.get("primaryDocDescription") or []
        filings = []
        for form, dt, desc in zip(forms, dates, descs):
            if form in {"10-K", "10-Q", "8-K"}:
                filings.append({"form": form, "date": dt, "description": desc})
            if len(filings) >= 6:
                break
        result["recent_filings"] = filings
        if store is not None:
            store.set_price_cache(cache_key, today_str, result)
    except Exception:
        pass
    return result


def get_research_context(
    ticker: str, user_agent: str, store: PortfolioStore | None = None
) -> dict[str, Any]:
    """Combined free research context from yfinance + SEC EDGAR."""
    ctx = fetch_yfinance_context(ticker)
    qtype = str((ctx.get("fundamentals") or {}).get("quoteType") or "").upper()
    if qtype in {"EQUITY", ""}:
        ctx["sec_edgar"] = fetch_sec_edgar_filings(ticker, user_agent, store=store)
    else:
        ctx["sec_edgar"] = {"ticker": ticker.upper(), "cik": None, "recent_filings": []}
    return ctx
