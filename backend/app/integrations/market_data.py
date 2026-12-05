"""Market context providers (live web data via Nimble, honest LOCAL fallback).

Rewind's simulator is deterministic: every external number it uses must be *pinned* into the snapshot
with provenance.  A MarketDataProvider fetches two real-world inputs that a finance-ops recovery needs:

* ``sofr_bps``     — the latest published SOFR rate (basis points), used as the cost of capital when a
                      strategy would refund cash and re-collect it later (Strategy C's float cost).
* ``fed_holidays`` — Federal Reserve bank holidays, used to roll forecast settlement dates that land on a
                      weekend/holiday to the next business day.

The LOCAL provider never pretends to be live: its values are a static, labelled default rate and a
rule-computed holiday calendar.
"""
from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from typing import Any

LOCAL_DEFAULT_SOFR_BPS = 500  # labelled static default (matches the simulator's legacy 5% APR assumption)


class MarketDataError(Exception):
    pass


class MarketDataProvider(ABC):
    name: str = "market-data"
    mode: str = "LOCAL"

    @abstractmethod
    def fetch(self, as_of: str) -> dict[str, Any]:
        """Return {sofr_bps, sofr_effective_date, fed_holidays[], sources[], provider, mode, detail}."""

    @abstractmethod
    def health_check(self) -> dict:
        ...


# ----------------------------------------------------------------------------- rule-based Fed holiday calendar
def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    d = dt.date(year + (month == 12), (month % 12) + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def fed_holidays_by_rule(year: int) -> list[str]:
    """Federal Reserve holiday schedule computed from the published rules.

    Fed rule: a holiday that falls on Sunday is observed the following Monday; one that falls on Saturday is
    NOT moved (Reserve Banks are open the preceding Friday)."""
    fixed = [dt.date(year, 1, 1), dt.date(year, 6, 19), dt.date(year, 7, 4), dt.date(year, 11, 11), dt.date(year, 12, 25)]
    floating = [
        _nth_weekday(year, 1, 0, 3),   # Birthday of Martin Luther King, Jr.
        _nth_weekday(year, 2, 0, 3),   # Washington's Birthday
        _last_weekday(year, 5, 0),     # Memorial Day
        _nth_weekday(year, 9, 0, 1),   # Labor Day
        _nth_weekday(year, 10, 0, 2),  # Columbus Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving Day
    ]
    out = []
    for d in fixed:
        if d.weekday() == 6:
            d = d + dt.timedelta(days=1)
        elif d.weekday() == 5:
            continue
        out.append(d)
    out.extend(floating)
    return sorted(x.isoformat() for x in out)


class LocalMarketData(MarketDataProvider):
    name = "local-market-defaults"
    mode = "LOCAL"

    def __init__(self, reason: str = "Nimble not configured"):
        self.reason = reason

    def fetch(self, as_of: str) -> dict[str, Any]:
        year = int(as_of[:4])
        return {
            "sofr_bps": LOCAL_DEFAULT_SOFR_BPS,
            "sofr_effective_date": None,
            "fed_holidays": fed_holidays_by_rule(year) + fed_holidays_by_rule(year + 1),
            "sources": [{"kind": "static-default", "detail": "5.00% cost of capital (labelled default, not market data)"},
                        {"kind": "rule-computed", "detail": "Federal Reserve holiday rules computed locally"}],
            "provider": self.name, "mode": self.mode, "detail": f"LOCAL fallback — {self.reason}",
        }

    def health_check(self) -> dict:
        return {"name": self.name, "mode": self.mode, "target": "static default rate + rule-computed calendar",
                "detail": f"LOCAL fallback — {self.reason}"}
