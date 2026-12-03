"""The invoice draft options ``app ledger invoice add`` and ``preview`` both take, read one way.

A draft is stated either as ``--line`` JSON objects or as one ``--taxable-base``
with its ``--iva-rate``, never both; its currency is the ISO 4217 code a typed
token folds to. Each command builds its own request from what is read here, so a
preview answers exactly the draft its add would submit.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal

from ...application.invoices.figures_preview_contracts import INVOICE_FIGURES_PREVIEW_LABEL_PREFIX
from ...core.errors.hierarchy import CoreValidationError
from ...core.i18n.render import tr
from ...core.parsing.codes import normalise_iso_4217_currency
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.invoices.rule_findings import InvoiceRuleFindingCode
from .common import bad
from .decimal_parsing import parse_optional_decimal_amount


def invoice_line_objects(raw_lines: Sequence[str]) -> tuple[dict[str, object], ...]:
    """Each ``--line`` as the one JSON object it must be, in the order stated."""
    parsed: list[dict[str, object]] = []
    for raw_line in raw_lines:
        try:
            payload = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise InvoiceValidationError("line must be one JSON object") from exc
        if not isinstance(payload, dict):
            raise InvoiceValidationError("line must be one JSON object")
        parsed.append({str(key): value for key, value in payload.items()})
    return tuple(parsed)


def invoice_draft_base_and_rate(
    *, has_lines: bool, taxable_base: str | None, iva_rate: str | None
) -> tuple[Decimal | None, Decimal | None]:
    """The stated base and IVA percentage of a draft without lines; a draft with lines states neither."""
    if has_lines and (taxable_base is not None or iva_rate is not None):
        raise InvoiceValidationError("--line cannot be combined with --taxable-base or --iva-rate")
    return (
        parse_optional_decimal_amount(taxable_base, label="taxable-base"),
        parse_optional_decimal_amount(iva_rate, label="iva-rate"),
    )


def require_invoice_draft_base(*, has_lines: bool, taxable_base: Decimal | None) -> None:
    """Refuse a draft to be stored that states neither lines nor a base."""
    if not has_lines and taxable_base is None:
        raise InvoiceValidationError("--taxable-base is required when --line is not supplied")


def invoice_currency(raw: str) -> str:
    """Fold a typed currency to its upper-case ISO 4217 code, or refuse it in the served words."""
    try:
        return normalise_iso_4217_currency(raw)
    except CoreValidationError as error:
        words = tr(f"{INVOICE_FIGURES_PREVIEW_LABEL_PREFIX}rule_finding.{InvoiceRuleFindingCode.CURRENCY_INVALID}")
        raise bad(f"--currency {raw!r}: {words}") from error


__all__ = [
    "invoice_currency",
    "invoice_draft_base_and_rate",
    "invoice_line_objects",
    "require_invoice_draft_base",
]
