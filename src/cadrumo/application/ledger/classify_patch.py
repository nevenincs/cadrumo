"""Resolve selected manual classification fields against one pinned catalogue."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import cast

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.decimal.grammar import try_parse_canonical_decimal
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.capital_mobiliario_facts import require_concepto_capital_mobiliario
from ...domain.calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ...domain.calculations.registry.gasto_capital_inmobiliario import require_gasto_capital_inmobiliario
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.iva_category_catalogue import require_iva_category
from ...domain.calculations.registry.iva_deduction_catalogue import require_iva_deduction_fact_kind
from ...domain.calculations.registry.iva_legal_vocabulary import require_iva_exemption_article
from ...domain.categories.spending_category_catalogue import require_spending_category
from ...domain.iva.vehicle_use import require_iva_vehicle_use
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.irpf_categories import require_ledger_irpf_category
from ...domain.transactions.m210_income_classification import M210IncomeClassification
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..user_profile.access_errors import ProfileAccessRefusedError
from .actions_common import display_decimal
from .classify_requests import (
    LedgerClassifyPatch,
    LedgerClassifyRequest,
    require_primary_classification,
)
from .m210_classification import resolve_m210_income_classification
from .models import (
    BulkClassifyRow,
    ManualLedgerTransactionPatch,
)
from .recargo_regime import require_recargo_regime_for_purchase
from .regularization import regularized_year_value

# The CSV columns that carry a value single classification also takes; the rest of the
# columns are the row's identity, its classification and the usage ratio.
_BULK_WIRE_COLUMNS = frozenset(
    {
        "business_pct",
        "category_id",
        "taxable_base",
        "iva_rate",
        "iva_amount",
        "iva_category",
        "irpf_category",
        "arrendamiento_ref",
        "inmueble_ref",
        "gasto_capital_inmobiliario",
        "posicion_ref",
        "concepto_capital_mobiliario",
        "notes",
    }
)


@dataclass(frozen=True, slots=True)
class _LoadedCatalogueView:
    """Expose the already-loaded COMMIT snapshot to the canonical M210 resolver."""

    bucket_id: str
    catalogue: TransactionCatalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        """Return the exact catalogue snapshot already held by the executor."""
        return self.catalogue

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the held snapshot's rows among ``transaction_ids``."""
        held = (self.catalogue.get(transaction_id) for transaction_id in transaction_ids)
        return TransactionCatalogue.from_transactions(
            tuple(row for row in held if row is not None), authority=operation
        )


def decode_classification_decimal_option(value: str | None, field_name: str) -> Decimal | None:
    """Decode one optional canonical decimal wire value."""
    if value is None:
        return None
    parsed = try_parse_canonical_decimal(value, signed=False)
    if parsed is None:
        raise TransactionValidationError(f"M210 {field_name} must be canonical decimal text")
    return parsed


def _resolve_manual_field_value(
    field_name: str,
    wire_patch: LedgerClassifyPatch,
    *,
    current: Transaction,
    operation: PinnedAuthorityOperation,
) -> object:
    value = getattr(wire_patch, field_name)
    if value is None:
        return None
    if field_name == "business_classification":
        return BusinessClassification(value)
    if field_name in {
        "business_pct",
        "taxable_base",
        "iva_rate",
        "iva_amount",
        "recargo_amount",
        "taxable_base_eur",
        "iva_amount_eur",
        "recargo_amount_eur",
    }:
        return _manual_decimal_value(field_name, value)
    return _resolve_manual_authority_value(field_name, value, current=current, operation=operation)


def _resolve_manual_authority_value(
    field_name: str,
    value: str,
    *,
    current: Transaction,
    operation: PinnedAuthorityOperation,
) -> object:
    if field_name == "category_id":
        return _manual_spending_category(value, operation)
    if field_name == "irpf_category":
        return require_ledger_irpf_category(value, authority=operation) if value.strip() else None
    if field_name == "regularized_year":
        return regularized_year_value(value, movement_year=current.raw.booked_date.year)
    if field_name in _MANUAL_IVA_FIELDS:
        return _resolve_manual_iva_value(field_name, value, current=current, operation=operation)
    if field_name == "concepto_capital_mobiliario":
        stated = value.strip()
        return (
            require_concepto_capital_mobiliario(stated, effective_date=current.raw.booked_date, authority=operation)
            if stated
            else None
        )
    return _resolve_rental_link_value(field_name, value, operation=operation)


_MANUAL_IVA_FIELDS = frozenset(
    {"iva_category", "exemption_article", "deduction_fact_kind", "iva_vehicle_use", "counterparty_identification_state"}
)


def _resolve_manual_iva_value(
    field_name: str,
    value: str,
    *,
    current: Transaction,
    operation: PinnedAuthorityOperation,
) -> object:
    """Resolve an IVA classification field against the pinned authority's vocabulary."""
    if field_name == "iva_category":
        return require_iva_category(value, effective_date=current.raw.booked_date, authority=operation)
    if field_name == "exemption_article":
        # The row's own IVA date, as the stored row's admission reads the article.
        effective_date = current.operation_date or current.raw.value_date or current.raw.booked_date
        return require_iva_exemption_article(value, effective_date=effective_date, authority=operation)
    if field_name == "deduction_fact_kind":
        return require_iva_deduction_fact_kind(value, authority=operation)
    if field_name == "iva_vehicle_use":
        return require_iva_vehicle_use(value)
    return require_eu_member_state(value, authority=operation)


def _resolve_rental_link_value(field_name: str, value: str, *, operation: PinnedAuthorityOperation) -> object:
    """Resolve a rental link field: a reference is trimmed, the expense concept is the registry's; blank clears."""
    stated = value.strip()
    if not stated:
        return None
    if field_name == "gasto_capital_inmobiliario":
        return require_gasto_capital_inmobiliario(stated, authority=operation)
    return stated if field_name in {"arrendamiento_ref", "inmueble_ref", "posicion_ref"} else value


def _manual_spending_category(value: str, operation: PinnedAuthorityOperation) -> str | None:
    normalized = value.strip()
    return require_spending_category(normalized, authority=operation).value if normalized else None


def _manual_decimal_value(field_name: str, value: str) -> Decimal:
    parsed = try_parse_canonical_decimal(value, signed=False)
    if parsed is None:
        raise TransactionValidationError(f"ledger classify {field_name} must be canonical decimal text")
    return parsed


def _resolve_m210_classification(
    payload: LedgerClassifyRequest,
    *,
    bucket_id: str,
    transaction_id: str,
    operation: PinnedAuthorityOperation,
    catalogue: TransactionCatalogue,
) -> M210IncomeClassification | None:
    if payload.m210 is None:
        return None
    m210 = payload.m210
    gross_income_amount = decode_classification_decimal_option(m210.gross_income_amount, "gross_income_amount")
    applicable_rate = decode_classification_decimal_option(m210.applicable_rate, "applicable_rate")
    # Cast rationale: M210 resolution only reads load and bucket_id from the immutable held catalogue view.
    snapshot = cast(  # nosemgrep: no-cast-in-domain-application
        TransactionCatalogueRepositoryProtocol,
        _LoadedCatalogueView(bucket_id=bucket_id, catalogue=catalogue),
    )
    with validating_governed_facts(operation):
        return resolve_m210_income_classification(
            bucket_id=bucket_id,
            transaction_id=transaction_id,
            tipo_renta_code=m210.tipo_renta_code,
            gross_income_amount=gross_income_amount,
            applicable_rate=applicable_rate,
            payer_mode=m210.payer_mode,
            payer_id=m210.payer_id,
            asset_or_right_id=m210.asset_or_right_id,
            transaction_repository=snapshot,
            authority=operation,
        )


def _validate_patch_selection(
    patch: ManualLedgerTransactionPatch,
    payload: LedgerClassifyRequest,
    transaction_id: str,
) -> ManualLedgerTransactionPatch:
    if set(patch.model_fields_set) != set(payload.patch_fields):
        raise TransactionValidationError(
            "ledger classify request omission mask does not match its canonical patch",
            context={"transaction_id": transaction_id},
        )
    return patch


def resolve_classification_patch_values(
    wire_patch: LedgerClassifyPatch,
    patch_fields: Iterable[str],
    *,
    current: Transaction,
    operation: PinnedAuthorityOperation,
) -> dict[str, object]:
    """Resolve each selected wire value against the pinned catalogues and the stored row.

    Single and CSV classification both resolve through here, so a category the
    published taxonomy does not declare, or a spending, IVA or member-state
    token the registry does not know, is refused identically on both.
    """
    return {
        field_name: _resolve_manual_field_value(field_name, wire_patch, current=current, operation=operation)
        for field_name in patch_fields
        if field_name != "m210_income_classification"
    }


def _bulk_wire_value(value: object) -> str:
    if isinstance(value, Decimal):
        return display_decimal(value)
    if isinstance(value, StrEnum):
        return value.value
    return str(value)


def build_bulk_row_classification_patch(
    row: BulkClassifyRow,
    provided_columns: frozenset[str],
    *,
    current: Transaction,
    operation: PinnedAuthorityOperation,
) -> ManualLedgerTransactionPatch:
    """Build one CSV row's patch under the rules of a single classification.

    The row's cells become the same bounded wire patch a single classification
    submits, so the two-decimal limit on amounts, the zero to one range and the
    mixed-only share, and the taxonomy and catalogue membership checks, are the
    ones single classification applies. ``usage_ratio_id`` is a CSV column single
    classification does not carry and passes through as typed.
    """
    wire_values: dict[str, str] = {"business_classification": row.classification.value}
    for column in provided_columns & _BULK_WIRE_COLUMNS:
        wire_values[column] = _bulk_wire_value(getattr(row, column))
    wire_patch = LedgerClassifyPatch.model_validate(wire_values)
    patch_fields = tuple(sorted(wire_values))
    require_primary_classification(wire_patch, patch_fields)
    patch_values = resolve_classification_patch_values(wire_patch, patch_fields, current=current, operation=operation)
    if "usage_ratio_id" in provided_columns:
        patch_values["usage_ratio_id"] = row.usage_ratio_id
    return ManualLedgerTransactionPatch.model_validate(patch_values)


def build_manual_classification_patch(
    payload: LedgerClassifyRequest,
    *,
    bucket_id: str,
    transaction_id: str,
    current: Transaction,
    operation: PinnedAuthorityOperation,
    catalogue: TransactionCatalogue,
) -> ManualLedgerTransactionPatch:
    """Rebuild the typed canonical patch under the selected registry authority.

    Parameter types: ``catalogue`` (:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`).
    """
    if not isinstance(current, Transaction):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    patch_values = resolve_classification_patch_values(
        payload.patch, payload.patch_fields, current=current, operation=operation
    )
    if "recargo_amount" in patch_values:
        # The resolver reads recargo_amount as a Decimal, or None when the patch blanks it.
        recargo = patch_values["recargo_amount"]
        require_recargo_regime_for_purchase(
            bucket_id=bucket_id,
            direction=current.direction,
            recargo_amount=recargo if isinstance(recargo, Decimal) else None,
            effective_date=current.raw.booked_date,
            operation=operation,
        )
    classification = _resolve_m210_classification(
        payload,
        bucket_id=bucket_id,
        transaction_id=transaction_id,
        operation=operation,
        catalogue=catalogue,
    )
    if classification is not None:
        patch_values["m210_income_classification"] = classification
    patch = ManualLedgerTransactionPatch.model_validate(patch_values)
    return _validate_patch_selection(patch, payload, transaction_id)
