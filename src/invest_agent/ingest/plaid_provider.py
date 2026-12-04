"""Optional read-only Plaid Investments provider (requires `pip install .[plaid]`)."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from invest_agent.ingest.base import PortfolioProvider
from invest_agent.ingest.csv_import import enrich_holding_classification
from invest_agent.models import Account, AccountType, Holding, Transaction, TxType
from invest_agent.secrets import get_secret

INVESTMENT_SUBTYPES = {
    "401a",
    "401k",
    "403b",
    "457b",
    "529",
    "brokerage",
    "cash isa",
    "crypto exchange",
    "education savings account",
    "fixed annuity",
    "gic",
    "health reimbursement arrangement",
    "hsa",
    "ira",
    "isa",
    "keogh",
    "lif",
    "lira",
    "lrif",
    "lrsp",
    "mutual fund",
    "non-custodial wallet",
    "non-taxable brokerage account",
    "other annuity",
    "other insurance",
    "pension",
    "plan",
    "prif",
    "profit sharing plan",
    "qshr",
    "rdsp",
    "resp",
    "retirement",
    "rlif",
    "roth",
    "roth 401k",
    "rrif",
    "rrsp",
    "sarsep",
    "sep ira",
    "simple ira",
    "sipp",
    "stock plan",
    "tfsa",
    "trust",
    "ugma",
    "utma",
    "variable annuity",
}


def _require_plaid() -> tuple[Any, Any, SimpleNamespace]:
    try:
        import plaid
        from plaid.api import plaid_api
        from plaid.model.country_code import CountryCode
        from plaid.model.investments_holdings_get_request import (
            InvestmentsHoldingsGetRequest,
        )
        from plaid.model.investments_refresh_request import (
            InvestmentsRefreshRequest,
        )
        from plaid.model.investments_transactions_get_request import (
            InvestmentsTransactionsGetRequest,
        )
        from plaid.model.investments_transactions_get_request_options import (
            InvestmentsTransactionsGetRequestOptions,
        )
        from plaid.model.item_public_token_exchange_request import (
            ItemPublicTokenExchangeRequest,
        )
        from plaid.model.link_token_create_request import LinkTokenCreateRequest
        from plaid.model.link_token_create_request_user import (
            LinkTokenCreateRequestUser,
        )
        from plaid.model.products import Products
        from plaid.model.sandbox_public_token_create_request import (
            SandboxPublicTokenCreateRequest,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Plaid support is optional. Install it with: pip install .[plaid]"
        ) from exc

    plaid_models = SimpleNamespace(
        CountryCode=CountryCode,
        InvestmentsHoldingsGetRequest=InvestmentsHoldingsGetRequest,
        InvestmentsRefreshRequest=InvestmentsRefreshRequest,
        InvestmentsTransactionsGetRequest=InvestmentsTransactionsGetRequest,
        InvestmentsTransactionsGetRequestOptions=InvestmentsTransactionsGetRequestOptions,
        ItemPublicTokenExchangeRequest=ItemPublicTokenExchangeRequest,
        LinkTokenCreateRequest=LinkTokenCreateRequest,
        LinkTokenCreateRequestUser=LinkTokenCreateRequestUser,
        Products=Products,
        SandboxPublicTokenCreateRequest=SandboxPublicTokenCreateRequest,
    )
    return plaid, plaid_api, plaid_models


def _to_dict(resp: Any) -> dict[str, Any]:
    if hasattr(resp, "to_dict"):
        return resp.to_dict()
    return dict(resp)


def build_plaid_client(client_id: str, secret: str, env: str = "sandbox") -> Any:
    plaid, plaid_api, _ = _require_plaid()
    host = (
        plaid.Environment.Production
        if env == "production"
        else plaid.Environment.Sandbox
    )
    configuration = plaid.Configuration(
        host=host,
        api_key={"clientId": client_id, "secret": secret},
    )
    api_client = plaid.ApiClient(configuration)
    return plaid_api.PlaidApi(api_client)


def create_sandbox_test_token(
    client_id: str, secret: str, institution_id: str = "ins_109508"
) -> str:
    """Create a Plaid Sandbox investments item and return its access_token."""
    _, _, plaid_models = _require_plaid()
    client = build_plaid_client(client_id, secret, env="sandbox")
    sandbox_req = plaid_models.SandboxPublicTokenCreateRequest(
        institution_id=institution_id,
        initial_products=[plaid_models.Products("investments")],
    )
    sandbox_resp = _to_dict(client.sandbox_public_token_create(sandbox_req))
    ex_req = plaid_models.ItemPublicTokenExchangeRequest(
        public_token=sandbox_resp["public_token"]
    )
    ex_resp = _to_dict(client.item_public_token_exchange(ex_req))
    return str(ex_resp["access_token"])


def _map_plaid_account_type(subtype: Any) -> AccountType:
    s = str(subtype or "").lower()
    if "roth" in s:
        return "roth_ira"
    if "401" in s or "403" in s:
        return "401k"
    return "taxable"


def _is_investment_account(acct: dict[str, Any], holding_acct_ids: set[str]) -> bool:
    acct_id = str(acct.get("account_id") or "")
    acct_type = str(acct.get("type") or "").lower()
    subtype = str(acct.get("subtype") or "").lower()
    if acct_type == "investment":
        return True
    if subtype in INVESTMENT_SUBTYPES:
        return True
    return acct_id in holding_acct_ids


def _map_plaid_tx_type(tx_type: Any, subtype: Any) -> TxType:
    combined = f"{tx_type or ''} {subtype or ''}".lower()
    if "buy" in combined:
        return "buy"
    if "sell" in combined:
        return "sell"
    if "dividend" in combined or "distribution" in combined:
        return "dividend"
    if "contribution" in combined:
        return "contribution"
    if "fee" in combined:
        return "fee"
    return "other"


def _derive_plaid_ticker(sec: dict[str, Any], asset_classes_cfg: dict[str, Any]) -> str:
    """Resolve ticker symbol, never mislabeling institutional 401(k) CITs as CASH."""
    sym = str(sec.get("ticker_symbol") or "").strip().upper()
    if sym:
        return sym

    sec_name = str(sec.get("name") or "")
    name_lower = sec_name.lower()
    sec_type = str(sec.get("type") or "").lower()
    is_cash = bool(sec.get("is_cash_equivalent")) or sec_type == "cash" or any(
        kw in name_lower for kw in ("money market", "cash", "sweep", "u s dollar")
    )
    if is_cash:
        return "CASH"

    for pat in asset_classes_cfg.get("name_patterns") or []:
        needle = str(pat.get("match") or "").lower()
        if needle and needle in name_lower and pat.get("ticker"):
            return str(pat["ticker"]).upper()

    slug = "".join(ch for ch in sec_name.upper() if ch.isalnum())[:8]
    return f"CIT_{slug}" if slug else "CIT_UNKN"


class PlaidProvider(PortfolioProvider):
    """Read-only Plaid Investments provider. Uses tokens stored in OS keyring."""

    def __init__(
        self,
        item_names: list[str],
        client_id: str,
        secret: str,
        env: str = "sandbox",
        asset_classes_cfg: dict[str, Any] | None = None,
        client: Any = None,
    ) -> None:
        self.item_names = item_names
        self.asset_classes_cfg = asset_classes_cfg or {}
        self.client = client or build_plaid_client(client_id, secret, env)
        self._holdings_cache: dict[str, dict[str, Any]] = {}

    def refresh_investments(self, item_names: list[str] | None = None) -> list[str]:
        """Trigger /investments/refresh for linked items and clear cached holdings."""
        _, _, plaid_models = _require_plaid()
        target = set(item_names) if item_names else None
        refreshed: list[str] = []
        for name, token in self._tokens():
            if target is not None and name not in target:
                continue
            req = plaid_models.InvestmentsRefreshRequest(access_token=token)
            self.client.investments_refresh(req)
            self._holdings_cache.pop(token, None)
            refreshed.append(name)
        return refreshed

    def _tokens(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for name in self.item_names:
            tok = get_secret(f"plaid_access_token:{name}")
            if tok:
                out.append((name, tok))
        return out

    def _get_holdings_payload(self, token: str) -> dict[str, Any]:
        if token not in self._holdings_cache:
            _, _, plaid_models = _require_plaid()
            req = plaid_models.InvestmentsHoldingsGetRequest(access_token=token)
            self._holdings_cache[token] = _to_dict(self.client.investments_holdings_get(req))
        return self._holdings_cache[token]

    def list_accounts(self) -> list[Account]:
        accounts: list[Account] = []
        for inst_label, token in self._tokens():
            resp = self._get_holdings_payload(token)
            holding_acct_ids = {str(h["account_id"]) for h in resp.get("holdings") or []}
            for acct in resp.get("accounts") or []:
                if not _is_investment_account(acct, holding_acct_ids):
                    continue
                subtype = str(acct.get("subtype") or "")
                acct_type = _map_plaid_account_type(subtype)
                accounts.append(
                    Account(
                        account_id=str(acct["account_id"]),
                        label=str(acct.get("name") or inst_label),
                        institution=inst_label,
                        account_type=acct_type,
                        account_number_masked=f"***{acct.get('mask') or ''}",
                        total_value=float((acct.get("balances") or {}).get("current") or 0.0),
                    )
                )
        return accounts

    def holdings(self) -> list[Holding]:
        out: list[Holding] = []
        for inst_label, token in self._tokens():
            resp = self._get_holdings_payload(token)
            acct_type_map = {
                str(a["account_id"]): _map_plaid_account_type(a.get("subtype"))
                for a in resp.get("accounts") or []
            }
            sec_map = {str(s["security_id"]): s for s in resp.get("securities") or []}
            holding_acct_ids: set[str] = set()
            sum_val_by_acct: dict[str, float] = {}
            has_cash_by_acct: dict[str, bool] = {}

            for h in resp.get("holdings") or []:
                sec = sec_map.get(str(h["security_id"]), {})
                ticker = _derive_plaid_ticker(sec, self.asset_classes_cfg)
                cost_basis = h.get("cost_basis")
                # Plaid reports total cost basis at holding level (no per-lot dates) -> average-cost estimate
                basis_source = "average" if cost_basis is not None else "unknown"
                acct_id = str(h["account_id"])
                val = float(h.get("institution_value") or 0.0)
                holding = Holding(
                    account_id=acct_id,
                    account_type=acct_type_map.get(acct_id, "taxable"),
                    ticker=ticker,
                    name=str(sec.get("name") or ticker),
                    shares=float(h.get("quantity") or 0.0),
                    price=float(h.get("institution_price") or 0.0),
                    market_value=val,
                    cost_basis_total=float(cost_basis) if cost_basis is not None else None,
                    basis_source=basis_source,
                )
                enriched = enrich_holding_classification(holding, self.asset_classes_cfg)
                out.append(enriched)
                holding_acct_ids.add(acct_id)
                sum_val_by_acct[acct_id] = sum_val_by_acct.get(acct_id, 0.0) + val
                if enriched.asset_class_mix.get("cash", 0.0) >= 0.99:
                    has_cash_by_acct[acct_id] = True

            # Fidelity's Plaid feed includes core SPAXX cash in account.balances.current
            # while omitting it from holdings[]. Synthesize the residual core cash holding.
            for acct in resp.get("accounts") or []:
                if not _is_investment_account(acct, holding_acct_ids):
                    continue
                acct_id = str(acct.get("account_id") or "")
                acct_type = _map_plaid_account_type(acct.get("subtype"))
                holdings_sum = sum_val_by_acct.get(acct_id, 0.0)
                balances = acct.get("balances") or {}
                acct_current = float(balances.get("current") or 0.0)
                residual = round(acct_current - holdings_sum, 2)
                if (
                    holdings_sum > 0
                    and not has_cash_by_acct.get(acct_id, False)
                    and residual >= 1.0
                    and (acct_type in {"taxable", "roth_ira"} or balances.get("available") is not None)
                ):
                    is_fid = "fidelity" in inst_label.lower()
                    cash_ticker = "SPAXX" if is_fid else "CASH"
                    cash_name = "Fidelity Core Cash (SPAXX)" if is_fid else "Core Settlement Cash"
                    cash_h = Holding(
                        account_id=acct_id,
                        account_type=acct_type,
                        ticker=cash_ticker,
                        name=cash_name,
                        shares=residual,
                        price=1.0,
                        market_value=residual,
                        cost_basis_total=residual,
                        basis_source="average",
                    )
                    out.append(enrich_holding_classification(cash_h, self.asset_classes_cfg))
        return out

    def transactions(self, days: int = 730) -> list[Transaction]:
        _, _, plaid_models = _require_plaid()
        end_dt = date.today()
        start_dt = end_dt - timedelta(days=days)
        out: list[Transaction] = []
        for _, token in self._tokens():
            offset = 0
            while True:
                opts = plaid_models.InvestmentsTransactionsGetRequestOptions(
                    count=500, offset=offset
                )
                req = plaid_models.InvestmentsTransactionsGetRequest(
                    access_token=token,
                    start_date=start_dt,
                    end_date=end_dt,
                    options=opts,
                )
                resp = _to_dict(self.client.investments_transactions_get(req))
                acct_type_map = {
                    str(a["account_id"]): _map_plaid_account_type(a.get("subtype"))
                    for a in resp.get("accounts") or []
                }
                sec_map = {str(s["security_id"]): s for s in resp.get("securities") or []}
                batch = resp.get("investment_transactions") or []
                for tx in batch:
                    sec = sec_map.get(str(tx.get("security_id") or ""), {})
                    ticker = str(sec.get("ticker_symbol") or "").upper()
                    tx_dt = tx["date"]
                    if isinstance(tx_dt, str):
                        tx_dt = date.fromisoformat(tx_dt)
                    acct_id = str(tx["account_id"])
                    qty = abs(float(tx.get("quantity") or 0.0))
                    amt = float(tx.get("amount") or 0.0)
                    if amt == 0.0 and qty > 0 and tx.get("price"):
                        amt = round(qty * float(tx["price"]), 2)
                    out.append(
                        Transaction(
                            tx_id=str(tx["investment_transaction_id"]),
                            account_id=acct_id,
                            account_type=acct_type_map.get(acct_id, "taxable"),
                            tx_date=tx_dt,
                            tx_type=_map_plaid_tx_type(tx.get("type"), tx.get("subtype")),
                            ticker=ticker,
                            shares=qty,
                            amount=amt,
                            description=str(tx.get("name") or ""),
                        )
                    )
                total_tx = int(resp.get("total_investment_transactions") or len(batch))
                offset += len(batch)
                if not batch or offset >= total_tx:
                    break
        return out
