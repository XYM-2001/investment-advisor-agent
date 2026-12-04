"""Single-call Bull/Bear/Judge researcher for non-index holdings and watchlist tickers only."""

from __future__ import annotations

import json
from typing import Any

from invest_agent.agents.llm import LLMClient, extract_json_block
from invest_agent.agents.redact import redact_profile_for_llm
from invest_agent.models import ResearchNote


def deterministic_research_fallback(ticker: str, context: dict[str, Any]) -> ResearchNote:
    fund = context.get("fundamentals") or {}
    news = context.get("news") or []
    filings = (context.get("sec_edgar") or {}).get("recent_filings") or []
    pe = fund.get("trailingPE")
    sector = fund.get("sector") or "N/A"
    headline_str = news[0]["title"] if news else "No recent headlines fetched."
    filing_str = (
        f"Latest SEC filing: {filings[0]['form']} ({filings[0]['date']})."
        if filings
        else "No SEC EDGAR filings fetched."
    )
    return ResearchNote(
        ticker=ticker.upper(),
        bull_case=f"Sector: {sector}. Trailing P/E: {pe if pe is not None else 'N/A'}. Recent headline: {headline_str}",
        bear_case="Individual stocks and narrow sector ETFs carry idiosyncratic single-company/sector risk compared to broad total-market index funds.",
        judge_verdict=f"Deterministic summary (no LLM). {filing_str}",
        fit_for_ips="Verify position remains <= 5% single-stock IPS cap.",
        recommended_action=f"HOLD or TRIM if {ticker.upper()} exceeds 5% of total portfolio; direct new cash to broad index ETFs (VTI/VXUS).",
    )


def research_ticker(
    ticker: str,
    context: dict[str, Any],
    profile: dict[str, Any],
    llm: LLMClient,
    model: str,
    share_dollars: bool = False,
) -> ResearchNote:
    """Combined Bull / Bear / Judge research note in a single CHEAP_MODEL call."""
    sym = ticker.upper()
    redacted_profile = redact_profile_for_llm(profile, share_dollars=share_dollars)
    prompt = f"""You are a three-part investment research panel (Bull Analyst, Bear Analyst, and Independent Judge) evaluating {sym} for a growth-oriented Boglehead investor.

STRICT RULES:
1. Ground your analysis ONLY in the market_context provided below. Do not invent financial metrics.
2. Evaluate how {sym} fits the investor's IPS rules (e.g., 5% single-stock cap, low-cost passive core, prefer tax-advantaged trimming before taxable sales).
3. Include a concrete `recommended_action` (e.g. "TRIM inside Vanguard Roth IRA ($0 tax) down below 5% -> Buy VOO", or "HOLD small existing position; direct new cash to VTI/VXUS instead of adding more").
4. Return ONLY a valid JSON object matching this schema (keep every field tight and phone-scannable):
{{
  "ticker": "{sym}",
  "bull_case": "1 sharp sentence (<= 20 words) grounded in market_context",
  "bear_case": "1 sharp sentence (<= 20 words) grounded in market_context",
  "judge_verdict": "1 crisp sentence (<= 20 words) — no generic filler",
  "fit_for_ips": "Short phrase (<= 10 words) on IPS cap fit",
  "recommended_action": "1 short concrete instruction (<= 12 words, e.g., TRIM in Roth IRA -> VOO)"
}}

ips_rules: {json.dumps(redacted_profile.get("ips_rules", []))}
market_context:
{json.dumps(context, separators=(",", ":"))}
"""
    raw = llm.complete(prompt, model=model)
    data = extract_json_block(raw)
    data.setdefault("ticker", sym)
    return ResearchNote.model_validate(data)
