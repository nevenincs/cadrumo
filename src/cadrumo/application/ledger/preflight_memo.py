"""The ledger preflight reports one authenticated session was served, kept under the store state they read."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from threading import Lock
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from ...core.period import Period
    from .preflight import LedgerPreflightReport

#: How many period reports one session keeps: a year's quarters and the year, for a few declarations.
_KEPT_REPORTS: Final = 16


@dataclass(frozen=True, slots=True)
class LedgerPreflightMemoKey:
    """Everything a ledger preflight report is computed from, the bucket's stored state named by its epoch."""

    bucket_id: str
    period: Period
    raw_afectacion_ratio: Decimal | None
    logical_generation: str
    checked_on: date
    store_epoch: str


class LedgerPreflightReports:
    """The preflight reports computed under one session, each kept under the key it was computed from.

    Every source a preflight reads (the period's movements, the invoices, the
    profile record and the usage ratios) is a secure object of the bucket's
    store, so the store's content epoch changes whenever any of them does.
    A report is kept only when the epoch read before it was computed still
    holds after it, and the memory is closed with the session that owns it.
    """

    def __init__(self) -> None:
        """Start empty."""
        self._lock = Lock()
        self._kept: OrderedDict[LedgerPreflightMemoKey, LedgerPreflightReport] = OrderedDict()
        self._closed = False

    def report(
        self,
        key: LedgerPreflightMemoKey,
        build: Callable[[], LedgerPreflightReport],
        *,
        store_epoch: Callable[[], str],
    ) -> LedgerPreflightReport:
        """Return the report kept for ``key``, or build it and keep it if the store did not move meanwhile."""
        with self._lock:
            kept = self._kept.get(key)
            if kept is not None:
                self._kept.move_to_end(key)
                return kept
        report = build()
        if store_epoch() != key.store_epoch:
            return report
        with self._lock:
            if not self._closed:
                self._kept[key] = report
                self._kept.move_to_end(key)
                while len(self._kept) > _KEPT_REPORTS:
                    self._kept.popitem(last=False)
        return report

    def close(self) -> None:
        """Drop every kept report and keep nothing further."""
        with self._lock:
            self._closed = True
            self._kept.clear()


@dataclass(frozen=True, slots=True)
class HeldLedgerPreflight:
    """A session's kept preflight reports and how to read the epoch of the store they are read from."""

    reports: LedgerPreflightReports
    store_epoch: Callable[[], str]


__all__ = ["HeldLedgerPreflight", "LedgerPreflightMemoKey", "LedgerPreflightReports"]
