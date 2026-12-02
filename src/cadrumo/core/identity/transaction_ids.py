"""Canonical ledger transaction identities and operator references."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import Field

from ..hex import Hex64Str

__all__ = ["PERIOD_ISSUE_ANCHOR", "LedgerIssueAnchor", "TransactionId", "TransactionIdReference"]


type TransactionId = Hex64Str
"""Hex-64 content-addressed ledger-transaction identity."""

TransactionIdReference = Annotated[str, Field(min_length=1, max_length=64)]
"""Operator-entered full transaction id or prefix resolved by the ledger."""

PERIOD_ISSUE_ANCHOR: Final = "__period__"
"""The anchor a readiness issue names when no movement carries it.

An invoice-side finding on an invoice no movement is linked to, and a finding
about the whole period, have no transaction to open, so they name the period.
"""

LedgerIssueAnchor = TransactionId | Literal["__period__"]
"""What a ledger readiness issue is keyed on: a movement's id or the period.

A plain union rather than a named alias, so a schema names the movement id
and the period literal it admits rather than a third id kind.
"""
