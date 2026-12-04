"""Pipeline orchestrator: deterministic analytics -> parallel low-cost agents -> critic -> report."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from invest_agent.actions import write_action_catalog
from invest_agent.agents.advisor import deterministic_advisor_fallback, run_advisor
from invest_agent.agents.critic import run_critic
from invest_agent.agents.llm import (
    LLMBudgetExceededError,
    LLMError,
    LLMUnavailableError,
    build_llm_client,
)
from invest_agent.agents.report_writer import render_report_markdown, write_report_file
from invest_agent.agents.researcher import deterministic_research_fallback, research_ticker
from invest_agent.analytics.bundle import build_analysis_bundle
from invest_agent.analytics.pending import reconcile_pending
from invest_agent.config import Settings
from invest_agent.market.news import get_research_context
from invest_agent.models import (
    AdvisorOutput,
    AnalysisBundle,
    CriticReport,
    ResearchNote,
    Snapshot,
)
from invest_agent.store import PortfolioStore


def run_analysis(
    settings: Settings,
    store: PortfolioStore,
    snapshot: Snapshot | None = None,
    as_of: date | None = None,
) -> AnalysisBundle:
    snap = snapshot or store.latest_snapshot()
    if snap is None:
        raise RuntimeError(
            "No portfolio snapshot found. Import CSVs (`invest-agent import-csv` or `invest-agent inbox`) or sync Plaid first."
        )
    ref_date = as_of or date.today()
    notes = reconcile_pending(store, snap, today=ref_date)
    pending = store.list_pending(
        statuses=("pending",),
        include_resolved_since=datetime.now(timezone.utc) - timedelta(days=3),
    )
    logged = store.contributions_logged(ref_date.year)
    bundle = build_analysis_bundle(
        snap,
        settings.profile,
        settings.asset_classes,
        settings.tax_limits,
        as_of=ref_date,
        pending_trades=pending,
        pending_notes=notes,
        contributions_logged=logged,
    )
    return bundle


def run_report_pipeline(
    settings: Settings,
    store: PortfolioStore,
    no_llm: bool = False,
    as_of: date | None = None,
) -> tuple[Path, str, list[str]]:
    """Run analytics, optional low-cost LLM agents, critic, and write reports/YYYY-MM-DD.md."""
    bundle = run_analysis(settings, store, as_of=as_of)
    write_action_catalog(settings.reports_dir, bundle)
    warnings: list[str] = []
    if settings.using_example_profile:
        warnings.append(
            "Using config/profile.example.yaml (copy to config/profile.yaml and customize)."
        )

    backend_name = "none" if no_llm else settings.llm_backend
    llm = build_llm_client(
        backend_name=backend_name,
        store=store,
        gemini_api_key=settings.gemini_api_key,
        max_calls_per_run=settings.llm_max_calls_per_run,
    )

    # Determine tickers needing research (non-index holdings + watchlist, capped)
    research_targets = list(
        dict.fromkeys([*bundle.non_index_tickers, *bundle.watchlist_tickers])
    )[: max(0, settings.research_max_tickers)]

    market_contexts: dict[str, dict[str, Any]] = {}
    for sym in research_targets:
        market_contexts[sym] = get_research_context(
            sym, settings.sec_user_agent, store=store
        )
    bundle.market_context = market_contexts

    advisor_out: AdvisorOutput | None = None
    research_notes: list[ResearchNote] = []

    if backend_name == "none":
        advisor_out = deterministic_advisor_fallback(bundle)
        research_notes = [
            deterministic_research_fallback(sym, market_contexts[sym])
            for sym in research_targets
        ]
        llm_note = "Generated in deterministic --no-llm mode ($0)."
    else:
        llm_note = ""
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                adv_fut = pool.submit(
                    run_advisor,
                    bundle,
                    settings.profile,
                    llm,
                    settings.strong_model,
                    settings.llm_share_dollars,
                )
                res_futs = {
                    sym: pool.submit(
                        research_ticker,
                        sym,
                        market_contexts[sym],
                        settings.profile,
                        llm,
                        settings.cheap_model,
                        settings.llm_share_dollars,
                    )
                    for sym in research_targets
                }

                try:
                    advisor_out = adv_fut.result()
                except (LLMUnavailableError, LLMBudgetExceededError, LLMError) as exc:
                    warnings.append(str(exc))
                    advisor_out = deterministic_advisor_fallback(bundle)

                for sym, fut in res_futs.items():
                    try:
                        research_notes.append(fut.result())
                    except (LLMUnavailableError, LLMBudgetExceededError, LLMError) as exc:
                        warnings.append(f"Research fallback for {sym}: {exc}")
                        research_notes.append(
                            deterministic_research_fallback(sym, market_contexts[sym])
                        )
        except Exception as exc:
            warnings.append(f"LLM pipeline error: {exc}")
            if advisor_out is None:
                advisor_out = deterministic_advisor_fallback(bundle)

        if warnings:
            llm_note = "Fallback to deterministic template on one or more steps: " + " | ".join(
                dict.fromkeys(warnings)
            )

    # Critic verification (1 CHEAP_MODEL call if LLM active + deterministic regex check)
    critic_llm = None if (backend_name == "none" or warnings) else llm
    try:
        critic = run_critic(
            advisor_out,
            research_notes,
            bundle,
            settings.profile,
            settings.tax_limits,
            critic_llm,
            settings.cheap_model,
            share_dollars=settings.llm_share_dollars,
        )
    except Exception as exc:  # LLM/CLI/parse failures must never abort report generation
        warnings.append(f"Critic fallback: {exc}")
        critic = run_critic(
            advisor_out,
            research_notes,
            bundle,
            settings.profile,
            settings.tax_limits,
            None,
            settings.cheap_model,
            share_dollars=settings.llm_share_dollars,
        )

    md = render_report_markdown(
        bundle, advisor_out, research_notes, critic, llm_note=llm_note
    )
    out_path = write_report_file(settings.reports_dir, bundle.as_of, md)
    return out_path, md, warnings
