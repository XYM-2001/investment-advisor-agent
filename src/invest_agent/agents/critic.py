"""Deterministic number checker + Critic LLM verification against IPS and bundle."""

from __future__ import annotations

import json
import re
from typing import Any

from invest_agent.agents.llm import LLMClient, extract_json_block
from invest_agent.agents.redact import redact_bundle_for_llm, redact_profile_for_llm, round_dollar_100
from invest_agent.models import (
    AdvisorOutput,
    AnalysisBundle,
    CriticReport,
    NumberCheckResult,
    ResearchNote,
)

DOLLAR_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)")
PCT_RE = re.compile(r"([+-]?[0-9]+(?:\.[0-9]+)?)\s*%")


def _collect_allowed_numbers(
    bundle: AnalysisBundle,
    profile: dict[str, Any],
    tax_limits_cfg: dict[str, Any],
    share_dollars: bool,
) -> tuple[set[float], set[float]]:
    """Collect valid dollar figures and percentages from deterministic bundle & configs."""
    allowed_dollars: set[float] = set()
    allowed_pcts: set[float] = {0.0, 5.0, 15.0, 20.0, 25.0, 30.0, 100.0}

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (int, float)):
                    fv = abs(float(v))
                    if "pct" in k or "rate" in k or "bracket" in k or "ratio" in k:
                        allowed_pcts.add(fv)
                        allowed_pcts.add(fv * 100.0)
                    else:
                        allowed_dollars.add(fv if share_dollars else round_dollar_100(fv))
                        allowed_dollars.add(fv)  # also allow exact if deterministic fallback
                else:
                    _walk(v)
        elif isinstance(obj, list):
            for x in obj:
                _walk(x)

    _walk(bundle.model_dump(mode="json"))
    _walk(redact_bundle_for_llm(bundle, profile, share_dollars=share_dollars))
    _walk(profile.get("target_allocation") or {})
    _walk(profile.get("rebalance_bands") or {})
    _walk(profile.get("tlh") or {})
    _walk(tax_limits_cfg)
    if profile.get("federal_marginal_bracket") is not None:
        br = float(profile["federal_marginal_bracket"])
        allowed_pcts.add(br * 100.0)
    if profile.get("magi_estimate") is not None:
        magi = abs(float(profile["magi_estimate"]))
        allowed_dollars.add(magi)
        allowed_dollars.add(round_dollar_100(magi))

    # Extract $ and % numbers that legitimately appear inside bundle text (news headlines, overlap notes, flags)
    text_sources: list[str] = [
        *bundle.costs.overlap_notes,
        *bundle.rebalance.trigger_reasons,
        *(fl for c in bundle.contributions for fl in c.flags),
    ]
    if bundle.market_context:
        text_sources.append(json.dumps(bundle.market_context))
    for txt in text_sources:
        for m in DOLLAR_RE.finditer(txt):
            val = float(m.group(1).replace(",", ""))
            allowed_dollars.add(val)
            allowed_dollars.add(round_dollar_100(val))
        for m in PCT_RE.finditer(txt):
            allowed_pcts.add(abs(float(m.group(1))))

    return allowed_dollars, allowed_pcts


def deterministic_number_check(
    texts: list[str],
    bundle: AnalysisBundle,
    profile: dict[str, Any],
    tax_limits_cfg: dict[str, Any],
    share_dollars: bool = False,
) -> NumberCheckResult:
    """Verify every $ and % token in LLM prose matches a deterministic bundle/config figure."""
    allowed_dollars, allowed_pcts = _collect_allowed_numbers(
        bundle, profile, tax_limits_cfg, share_dollars
    )
    unmatched: list[str] = []
    checked = 0

    for text in texts:
        for m in DOLLAR_RE.finditer(text):
            checked += 1
            raw_num = float(m.group(1).replace(",", ""))
            tol = 1.0 if share_dollars else 50.0
            if not any(abs(raw_num - ref) <= tol for ref in allowed_dollars):
                unmatched.append(m.group(0))

        for m in PCT_RE.finditer(text):
            checked += 1
            raw_pct = abs(float(m.group(1)))
            if not any(abs(raw_pct - ref) <= 0.25 for ref in allowed_pcts):
                unmatched.append(m.group(0))

    return NumberCheckResult(
        checked_count=checked,
        unmatched_tokens=sorted(set(unmatched)),
        passed=len(unmatched) == 0,
    )


def _gather_advisor_texts(advisor: AdvisorOutput, research: list[ResearchNote]) -> list[str]:
    texts = [
        advisor.executive_summary,
        advisor.allocation_commentary,
        *advisor.allocation_actions,
        advisor.tax_strategy_commentary,
        *advisor.tax_actions,
        *advisor.risk_and_stock_actions,
        *advisor.year_end_actions,
        *advisor.action_checklist,
    ]
    for note in research:
        texts.extend(
            [
                note.bull_case,
                note.bear_case,
                note.judge_verdict,
                note.fit_for_ips,
                note.recommended_action,
            ]
        )
    return texts


def run_critic(
    advisor: AdvisorOutput,
    research: list[ResearchNote],
    bundle: AnalysisBundle,
    profile: dict[str, Any],
    tax_limits_cfg: dict[str, Any],
    llm: LLMClient | None,
    model: str,
    share_dollars: bool = False,
) -> CriticReport:
    """Run deterministic number check + optional single Critic LLM call (CHEAP_MODEL)."""
    texts = _gather_advisor_texts(advisor, research)
    num_check = deterministic_number_check(
        texts, bundle, profile, tax_limits_cfg, share_dollars=share_dollars
    )

    if llm is None:
        return CriticReport(
            approved=num_check.passed and not bundle.costs.ips_violations,
            ips_issues=list(bundle.costs.ips_violations),
            number_issues=[f"Unmatched number token: {t}" for t in num_check.unmatched_tokens],
            deterministic_number_check=num_check,
            notes="Deterministic critic verification completed (LLM skipped).",
        )

    redacted_bundle = redact_bundle_for_llm(bundle, profile, share_dollars=share_dollars)
    redacted_bundle.pop("market_context", None)
    redacted_profile = redact_profile_for_llm(profile, share_dollars=share_dollars)
    prompt = f"""You are an independent Compliance & Risk Critic.
Verify the advisor output and research notes against the deterministic analysis_bundle and IPS rules.

Check:
1. Does any recommendation violate an IPS rule (e.g., >5% single stock, leverage, selling in taxable unnecessarily)?
2. Are all cited numbers supported by analysis_bundle? (Our regex pre-check found unmatched tokens: {num_check.unmatched_tokens})
3. Is the tone strictly informational/read-only (no automatic trade execution claims)?

Return ONLY a valid JSON object matching:
{{
  "approved": true,
  "ips_issues": ["..."],
  "number_issues": ["..."],
  "notes": "1-2 sentence verification summary"
}}

ips_rules: {json.dumps(redacted_profile.get("ips_rules", []))}
advisor_output: {advisor.model_dump_json()}
research_notes: {json.dumps([r.model_dump(mode="json") for r in research], separators=(",", ":"))}
analysis_bundle: {json.dumps(redacted_bundle, separators=(",", ":"))}
"""
    raw = llm.complete(prompt, model=model)
    data = extract_json_block(raw)
    number_issues = list(data.get("number_issues") or [])
    for tok in num_check.unmatched_tokens:
        msg = f"Unmatched number in LLM text: {tok}"
        if msg not in number_issues:
            number_issues.append(msg)

    approved = bool(data.get("approved", True)) and num_check.passed and not number_issues
    return CriticReport(
        approved=approved,
        ips_issues=list(data.get("ips_issues") or []),
        number_issues=number_issues,
        deterministic_number_check=num_check,
        notes=str(data.get("notes") or ""),
    )
