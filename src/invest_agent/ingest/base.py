"""Base interface for read-only portfolio data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod

from invest_agent.models import Account, Holding, Transaction


class PortfolioProvider(ABC):
    """Read-only interface for fetching accounts, holdings, and transactions."""

    @abstractmethod
    def list_accounts(self) -> list[Account]:
        """Return all linked accounts."""

    @abstractmethod
    def holdings(self) -> list[Holding]:
        """Return normalized holdings across accounts."""

    @abstractmethod
    def transactions(self, days: int = 90) -> list[Transaction]:
        """Return normalized transactions for the last `days` days."""
