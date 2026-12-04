"""Pydantic data models for portfolio snapshots, analytics, and agent outputs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

AccountType = Literal["taxable", "roth_ira", "401k"]
BasisSource = Literal["lot", "average", "unknown"]
TxType = Literal["buy", "sell", "dividend", "contribution", "fee", "other"]


class Account(BaseModel):
    account_id: str
    label: str
    institution: str
    account_type: AccountType
    account_number_masked: str = ""
    total_value: float = 0.0


class Lot(BaseModel):
    lot_id: str = ""
    acquired_date: date | None = None
    shares: float
    cost_basis_total: float
    term: Literal["short", "long", "unknown"] = "unknown"


class Holding(BaseModel):
    account_id: str
    account_type: AccountType
    ticker: str
    name: str = ""
    shares: float = 0.0
    price: float = 0.0
    market_value: float = 0.0
    cost_basis_total: float | None = None
    basis_source: BasisSource = "unknown"
    lots: list[Lot] = Field(default_factory=list)
    asset_class_mix: dict[str, float] = Field(default_factory=dict)
    expense_ratio: float | None = None
    is_broad_index: bool = False
    unclassified: bool = False


class Transaction(BaseModel):
    tx_id: str
    account_id: str
    account_type: AccountType
    tx_date: date
    tx_type: TxType
    ticker: str = ""
    shares: float = 0.0
    amount: float = 0.0
    description: str = ""


class Snapshot(BaseModel):
    snapshot_id: str
    created_at: datetime
    source: str
    accounts: list[Account] = Field(default_factory=list)
    holdings: list[Holding] = Field(default_factory=list)
    transactions: list[Transaction] = Field(default_factory=list)


class AssetClassAllocation(BaseModel):
    asset_class: str
    dollars: float
    actual_pct: float
    target_pct: float
    abs_drift_pct: float
    rel_drift_pct: float | None = None
    out_of_band: bool = False


class AccountAllocation(BaseModel):
    account_id: str
    label: str
    account_type: AccountType
    total_value: float
    by_asset_class: dict[str, float] = Field(default_factory=dict)


class AllocationResult(BaseModel):
    total_portfolio_value: float
    household: list[AssetClassAllocation] = Field(default_factory=list)
    by_account: list[AccountAllocation] = Field(default_factory=list)
    unclassified_tickers: list[str] = Field(default_factory=list)


class RebalanceTrade(BaseModel):
    account_id: str
    account_label: str
    account_type: AccountType
    step: Literal["idle_cash", "new_contribution", "tax_advantaged_swap", "taxable_sell_last_resort"]
    action: Literal["buy", "sell"]
    asset_class: str
    suggested_ticker: str
    dollars: float
    estimated_tax_note: str = ""


class RebalancePlan(BaseModel):
    rebalance_triggered: bool
    trigger_reasons: list[str] = Field(default_factory=list)
    idle_cash_deployed_total: float = 0.0
    planned_new_contributions_total: float = 0.0
    trades: list[RebalanceTrade] = Field(default_factory=list)
    post_rebalance_by_class: dict[str, float] = Field(default_factory=dict)
    reconciliation_error_dollars: float = 0.0


class AssetLocationItem(BaseModel):
    ticker: str
    account_id: str
    account_label: str
    account_type: AccountType
    asset_class: str
    market_value: float
    tax_efficiency_score: int  # 1 (least tax-efficient, put in 401k/IRA) to 5 (most tax-efficient, fine in taxable)
    recommendation: str
    reason: str


class TLHOpportunity(BaseModel):
    account_id: str
    account_label: str
    ticker: str
    lot_id: str = ""
    acquired_date: date | None = None
    shares: float
    market_value: float
    cost_basis_total: float
    unrealized_loss_dollars: float
    unrealized_loss_pct: float
    term: str = "unknown"
    basis_note: str  # "lot-level (short-term)", "lot-level (long-term)", "pre-2yr lot (long-term)", or "average-cost estimate"
    substitutes: list[str] = Field(default_factory=list)
    wash_sale_risk: bool = False
    wash_sale_reasons: list[str] = Field(default_factory=list)


class CostAnalysis(BaseModel):
    weighted_expense_ratio: float
    annual_fee_dollars: float
    cash_dollars: float
    cash_pct: float
    cash_drag_flag: bool
    overlap_notes: list[str] = Field(default_factory=list)
    single_stock_concentrations: list[dict[str, float | str]] = Field(default_factory=list)
    ips_violations: list[str] = Field(default_factory=list)


class AccountContributionStatus(BaseModel):
    account_id: str
    account_label: str
    account_type: AccountType
    ytd_contributions: float
    annual_plan: float
    irs_limit: float | None = None
    remaining_to_irs_limit: float | None = None
    remaining_to_plan: float
    employer_match_ytd: float = 0.0
    employer_match_target: float = 0.0
    employer_match_remaining: float = 0.0
    flags: list[str] = Field(default_factory=list)


class K401FundTarget(BaseModel):
    ticker: str
    name: str = ""
    asset_class: str
    current_dollars: float
    current_pct: float
    target_pct: int
    target_dollars: float
    change_dollars: float


class K401TargetMix(BaseModel):
    account_label: str
    total_value: float
    class_target_pcts: dict[str, float] = Field(default_factory=dict)
    funds: list[K401FundTarget] = Field(default_factory=list)


class PendingTrade(BaseModel):
    id: int = 0
    group_id: str
    account_id: str
    account_label: str = ""
    account_type: AccountType
    action: Literal["buy", "sell"]
    ticker: str
    dollars: float | None = None
    shares: float | None = None
    lot_acquired_date: date | None = None
    is_contribution: bool = False
    note: str = ""
    placed_at: datetime
    baseline_shares: float = 0.0
    baseline_value: float = 0.0
    status: Literal["pending", "settled", "expired", "cancelled"] = "pending"
    resolved_at: datetime | None = None
    resolved_reason: str = ""


class AnalysisBundle(BaseModel):
    as_of: str
    total_portfolio_value: float
    allocation: AllocationResult
    rebalance: RebalancePlan
    k401_target_mix: K401TargetMix | None = None
    asset_location: list[AssetLocationItem] = Field(default_factory=list)
    tlh_opportunities: list[TLHOpportunity] = Field(default_factory=list)
    costs: CostAnalysis
    contributions: list[AccountContributionStatus] = Field(default_factory=list)
    non_index_tickers: list[str] = Field(default_factory=list)
    watchlist_tickers: list[str] = Field(default_factory=list)
    market_context: dict[str, dict] = Field(default_factory=dict)
    pending_trades: list[PendingTrade] = Field(default_factory=list)
    pending_notes: list[str] = Field(default_factory=list)


class AdvisorOutput(BaseModel):
    executive_summary: str
    allocation_commentary: str
    allocation_actions: list[str] = Field(default_factory=list)
    tax_strategy_commentary: str
    tax_actions: list[str] = Field(default_factory=list)
    risk_and_stock_actions: list[str] = Field(default_factory=list)
    year_end_actions: list[str] = Field(default_factory=list)
    action_checklist: list[str] = Field(default_factory=list)


class ResearchNote(BaseModel):
    ticker: str
    bull_case: str
    bear_case: str
    judge_verdict: str
    fit_for_ips: str
    recommended_action: str = ""


class NumberCheckResult(BaseModel):
    checked_count: int
    unmatched_tokens: list[str] = Field(default_factory=list)
    passed: bool


class CriticReport(BaseModel):
    approved: bool
    ips_issues: list[str] = Field(default_factory=list)
    number_issues: list[str] = Field(default_factory=list)
    deterministic_number_check: NumberCheckResult
    notes: str = ""
