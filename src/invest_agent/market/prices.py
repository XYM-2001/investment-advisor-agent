"""yfinance price & history fetcher with daily SQLite caching."""

from __future__ import annotations

from datetime import date
from typing import Any

import yfinance as yf

from invest_agent.store import PortfolioStore


def get_quote_cached(
    ticker: str, store: PortfolioStore | None = None, as_of: date | None = None
) -> dict[str, Any]:
    """Fetch price, daily change %, 52-week range, and quoteType; cached per day."""
    sym = ticker.upper()
    if sym in {"CASH", "SPAXX", "FDRXX", "FZFXX", "VMFXX", "SWVXX"}:
        return {"ticker": sym, "price": 1.0, "prev_close": 1.0, "change_pct": 0.0, "quote_type": "MONEY_MARKET"}

    today_str = (as_of or date.today()).isoformat()
    cache_key = f"quote:{sym}"
    if store is not None:
        cached = store.get_price_cache(cache_key, today_str)
        if cached is not None:
            return cached

    t = yf.Ticker(sym)
    hist = t.history(period="5d")
    price = 0.0
    prev_close = 0.0
    change_pct = 0.0
    if not hist.empty:
        closes = hist["Close"].dropna()
        if len(closes) >= 1:
            price = float(closes.iloc[-1])
        if len(closes) >= 2:
            prev_close = float(closes.iloc[-2])
            if prev_close > 0:
                change_pct = ((price - prev_close) / prev_close) * 100.0
    info: dict[str, Any] = {}
    try:
        fast = t.fast_info
        if price == 0.0 and getattr(fast, "last_price", None):
            price = float(fast.last_price)
        quote_type = str(getattr(fast, "quote_type", "") or "")
    except Exception:
        quote_type = ""

    payload = {
        "ticker": sym,
        "price": round(price, 4),
        "prev_close": round(prev_close, 4),
        "change_pct": round(change_pct, 2),
        "quote_type": quote_type,
        "info": info,
    }
    if store is not None and price > 0:
        store.set_price_cache(cache_key, today_str, payload)
    return payload
