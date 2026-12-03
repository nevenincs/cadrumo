"""Request and answer of the read that names the presented declarations an invoice's dates fall in.

An invoice added, or corrected, inside the period of a declaration registered as
presented leaves that declaration no longer matching its records: it needs a
correction. Saving stays allowed; the editor says so first, from this answer.
"""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from pydantic import BaseModel, Field

from ...core.external_constants import OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID: Final = "ledger.invoice.presented-declarations"


class InvoiceDates(BaseModel):
    """The dates one invoice would be saved with."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    issued_at: date
    operation_date: date | None = None


class InvoicePresentedDeclarationsRequest(BaseModel):
    """The exact profile, the language its periods are named in, and the invoice's dates.

    A correction asks with the dates as stored and as corrected: a move out of a
    presented period changes that declaration as much as a move into one. The
    answer is the union over every date given, so the count carries no meaning.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    output_language: OutputLanguage
    dates: tuple[InvoiceDates, ...] = Field(min_length=1)


class InvoicePresentedDeclaration(BaseModel):
    """One declaration registered as presented whose period holds one of the dates."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    modelo: str
    filing_year: int
    #: The registry token of the period, such as ``3T``.
    period: str
    #: The period in the filer's words, such as "3.er trimestre 2026".
    period_words: str
    calculation_revision_id: str


class InvoicePresentedDeclarationsResult(BaseModel):
    """Every presented declaration the dates fall in, in modelo, year and period order; empty when none."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    output_language: OutputLanguage
    declarations: tuple[InvoicePresentedDeclaration, ...]


class InvoicePresentedDeclarationsExecutionResult(BaseModel):
    """Private result kept in the worker's encrypted operation record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: InvoicePresentedDeclarationsResult


__all__ = [
    "INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID",
    "InvoiceDates",
    "InvoicePresentedDeclaration",
    "InvoicePresentedDeclarationsExecutionResult",
    "InvoicePresentedDeclarationsRequest",
    "InvoicePresentedDeclarationsResult",
]
