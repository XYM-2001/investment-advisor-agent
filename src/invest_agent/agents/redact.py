"""Privacy redaction before sending portfolio context to free-tier LLMs."""

from __future__ import annotations

import copy
import re
from typing import Any

from invest_agent.models import AnalysisBundle

ACCOUNT_TYPE_LABELS: dict[str, str] = {
    "taxable": "Taxable",
    "roth_ira": "Roth IRA",
    "401k": "401k",
}


def round_dollar_100(val: float) -> float:
    return float(round(val / 100.0) * 100.0)


def _collect_sensitive_strings(profile: dict[str, Any], bundle: AnalysisBundle) -> list[str]:
    secrets_list: list[str] = []
    for acct_id, cfg in (profile.get("accounts") or {}).items():
        secrets_list.append(str(acct_id))
        matcher = str(cfg.get("account_number_match") or "").strip()
        if matcher:
            secrets_list.append(matcher)
    for acct in bundle.allocation.by_account:
        secrets_list.append(acct.account_id)
    for item in bundle.asset_location:
        secrets_list.append(item.account_id)
    # Sort longest first so partial overlaps don't leave fragments
    return sorted({s for s in secrets_list if len(s) >= 3}, key=len, reverse=True)


def scrub_sensitive_text(text: str, sensitive_tokens: list[str]) -> str:
    out = text
    for tok in sensitive_tokens:
        out = re.sub(re.escape(tok), "[REDACTED]", out, flags=re.IGNORECASE)
    return out


def _round_dollars_in_obj(obj: Any, share_dollars: bool) -> Any:
    if share_dollars:
        return obj
    if isinstance(obj, dict):
        new_d = {}
        for k, v in obj.items():
            if any(
                key_part in k
                for key_part in (
                    "dollars",
                    "value",
                    "limit",
                    "contributions",
                    "plan",
                    "remaining",
                    "match",
                    "basis",
                    "fee",
                )
            ) and isinstance(v, (int, float)):
                new_d[k] = round_dollar_100(float(v))
            elif k in {"us_stock", "intl_stock", "bonds", "reit", "cash", "unclassified"} and isinstance(v, (int, float)) and float(v) > 1.0:
                new_d[k] = round_dollar_100(float(v))
            else:
                new_d[k] = _round_dollars_in_obj(v, share_dollars)
        return new_d
    if isinstance(obj, list):
        return [_round_dollars_in_obj(x, share_dollars) for x in obj]
    return obj


def redact_bundle_for_llm(
    bundle: AnalysisBundle,
    profile: dict[str, Any],
    share_dollars: bool = False,
) -> dict[str, Any]:
    """Strip account numbers/IDs, map accounts to generic labels, and optionally round dollars to $100."""
    raw = copy.deepcopy(bundle.model_dump(mode="json"))

    acct_id_to_label: dict[str, str] = {}
    for acct in bundle.allocation.by_account:
        acct_id_to_label[acct.account_id] = ACCOUNT_TYPE_LABELS.get(acct.account_type, acct.account_type)
    for acct_id, cfg in (profile.get("accounts") or {}).items():
        atype = str(cfg.get("account_type", "taxable"))
        acct_id_to_label.setdefault(acct_id, ACCOUNT_TYPE_LABELS.get(atype, atype))

    sensitive = _collect_sensitive_strings(profile, bundle)

    def _sanitize(node: Any) -> Any:
        if isinstance(node, dict):
            cleaned: dict[str, Any] = {}
            acct_type_val = node.get("account_type")
            for k, v in node.items():
                if k == "account_id":
                    continue
                if k in {"account_label", "label"} and acct_type_val in ACCOUNT_TYPE_LABELS:
                    cleaned[k] = ACCOUNT_TYPE_LABELS[str(acct_type_val)]
                    continue
                cleaned[k] = _sanitize(v)
            return cleaned
        if isinstance(node, list):
            return [_sanitize(x) for x in node]
        if isinstance(node, str):
            res = node
            for aid, lbl in acct_id_to_label.items():
                res = re.sub(re.escape(aid), lbl, res, flags=re.IGNORECASE)
            return scrub_sensitive_text(res, sensitive)
        return node

    sanitized = _sanitize(raw)
    sanitized = _round_dollars_in_obj(sanitized, share_dollars)
    sanitized["privacy_mode"] = {
        "dollars_exact": share_dollars,
        "dollars_rounded_to": None if share_dollars else 100,
    }
    return sanitized


def redact_profile_for_llm(
    profile: dict[str, Any], share_dollars: bool = False
) -> dict[str, Any]:
    """Return a privacy-safe subset of profile.yaml without account numbers or PII."""
    tlh_cfg = profile.get("tlh") or {}
    min_loss = float(tlh_cfg.get("min_loss_dollars", 1000.0))
    return {
        "birth_year": profile.get("birth_year"),
        "retirement_year": profile.get("retirement_year"),
        "filing_status": profile.get("filing_status"),
        "federal_marginal_bracket": profile.get("federal_marginal_bracket"),
        "state": profile.get("state"),
        "risk_tolerance": profile.get("risk_tolerance"),
        "target_allocation": profile.get("target_allocation"),
        "rebalance_bands": profile.get("rebalance_bands"),
        "tlh": {
            "min_loss_dollars": min_loss if share_dollars else round_dollar_100(min_loss),
            "min_loss_pct": tlh_cfg.get("min_loss_pct", 5.0),
        },
        "ips_rules": profile.get("ips_rules") or [],
    }
