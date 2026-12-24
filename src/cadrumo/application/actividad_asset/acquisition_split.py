"""Split one purchase into the elements it bought, so each part can feed its own element.

One supplier invoice can list several elements. Each is its own unit for amortization:
LIS art. 12.3.b reads its 300 euro ceiling per element ("valor unitario"), and the
register keeps one element per acquisition. The purchase is split through the ledger's
own classified split, so each part keeps the purchase's classification and evidence and
carries its own taxable base and IVA; the part an existing element keeps is then named
in that element's acquisition by a correction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from ...core.external_constants import CLASSIFIED_BY_MANUAL, DEFAULT_CURRENCY
from ...domain.renta.actividad_asset.errors import ActividadAssetValidationError
from ...domain.renta.actividad_asset.lifecycle import AcquisitionLineageReference, ActivityAssetRevision
from ...domain.transactions.models import Transaction
from ..ledger.action_ports import LedgerActionPorts
from ..ledger.actions_split_merge import split_transaction_with_classified_children
from ..ledger.id_resolution import open_stored_transaction
from ..ledger.models import ManualLedgerTransactionPatch, SplitChildCommand, SplitTransactionResult
from .history import ActivityAssetHistory
from .operations import ActivityAssetOperations


@dataclass(frozen=True, slots=True)
class AcquisitionPart:
    """One element of a purchase: what it cost in total and its own taxable base and IVA."""

    amount: Decimal
    taxable_base: Decimal
    iva_amount: Decimal
    description: str


@dataclass(frozen=True, slots=True)
class KeptPart:
    """The element that names the purchase, the part it keeps, and the cost it states for that part."""

    asset_id: str
    part_index: int
    basis_amount: Decimal
    non_deductible_iva: Decimal


_SOURCE_COMMAND = "aeat app ledger actividad-asset split-acquisition"


@dataclass(frozen=True, slots=True)
class PreparedAcquisitionSplit:
    """A purchase split checked against the ledger and the register, before anything is written."""

    parent: Transaction
    parts: tuple[AcquisitionPart, ...]
    patches: tuple[ManualLedgerTransactionPatch, ...]
    kept: KeptPart | None
    kept_current: ActivityAssetRevision | None


def prepare_acquisition_split(
    *,
    operations: ActivityAssetOperations,
    ledger_actions: LedgerActionPorts,
    transaction_id: str,
    parts: Sequence[AcquisitionPart],
    kept: KeptPart | None,
) -> PreparedAcquisitionSplit:
    """Check the split an operator states before it touches either store.

    The element ``kept`` names must name this purchase as its acquisition, and the parts'
    bases and IVA must add up to the purchase's.
    """
    resolved, catalogue = open_stored_transaction(
        transaction_id, ledger_actions.transaction_repository, operation=ledger_actions.operation
    )
    parent = catalogue.transactions[resolved]
    current = None
    if kept is not None:
        current = operations.inspect(kept.asset_id)[-1]
        if current.acquisition.observed_transaction_id != parent.transaction_id:
            raise ActividadAssetValidationError(
                translated_message="ledger.actividad_asset.errors.split_acquisition_not_its_purchase",
            )
    return PreparedAcquisitionSplit(
        parent=parent,
        parts=tuple(parts),
        patches=split_child_patches(parent, parts),
        kept=kept,
        kept_current=current,
    )


def apply_acquisition_split(
    prepared: PreparedAcquisitionSplit,
    *,
    operations: ActivityAssetOperations,
    ledger_actions: LedgerActionPorts,
    bucket_id: str,
    actor: str,
    recorded_at: datetime,
    origin: str,
) -> tuple[SplitTransactionResult, ActivityAssetHistory | None]:
    """Split the purchase in the ledger, then move the kept element onto its part.

    The ledger split is the ledger's one classified split, released only for the kept
    element. The correction follows it in the register; should it fail, the element
    still names the split purchase and the register lists it as a stale acquisition,
    which the element's own correction repairs.
    """
    kept = prepared.kept
    result = split_transaction_with_classified_children(
        bucket_id=bucket_id,
        transaction_id=prepared.parent.transaction_id,
        children=split_children(prepared.parts),
        child_classifications=prepared.patches,
        classified_by=CLASSIFIED_BY_MANUAL,
        actor=actor,
        source_command=_SOURCE_COMMAND,
        ports=ledger_actions,
        occurred_at=recorded_at,
        expected_current=prepared.parent,
        released_asset_id=None if kept is None else kept.asset_id,
    )
    if kept is None or prepared.kept_current is None:
        return result, None
    history = operations.correct(
        kept_part_revision(
            prepared.kept_current,
            kept_transaction_id=result.child_transaction_ids[kept.part_index],
            basis_amount=kept.basis_amount,
            non_deductible_iva=kept.non_deductible_iva,
        ),
        recorded_at=recorded_at,
        origin=origin,
    )
    return result, history


def split_children(parts: Sequence[AcquisitionPart]) -> tuple[SplitChildCommand, ...]:
    """Return the ledger split's children, one per element."""
    return tuple(SplitChildCommand(amount=part.amount, description=part.description) for part in parts)


def split_child_patches(
    parent: Transaction, parts: Sequence[AcquisitionPart]
) -> tuple[ManualLedgerTransactionPatch, ...]:
    """Give each part the purchase's classification and evidence, with its own taxable base and IVA.

    The parts' bases and IVA must add up to the purchase's own when the purchase states
    them, so the split neither creates nor loses a deductible figure.
    """
    _require_parts_add_up(parent, parts)
    inherited: dict[str, object] = {
        "business_classification": parent.business_classification,
        "business_pct": parent.business_pct,
        "category_id": parent.category_id,
        "iva_rate": parent.iva_rate,
        "iva_category": parent.iva_category,
        "deduction_fact_kind": parent.deduction_fact_kind,
        "irpf_category": parent.irpf_category,
        "usage_ratio_id": parent.usage_ratio_id,
    }
    if parent.purchase_invoice_evidence_id is not None:
        inherited["purchase_invoice_evidence_id"] = parent.purchase_invoice_evidence_id
    elif parent.attachment_ids:
        inherited["attachment_ids"] = parent.attachment_ids
    if parent.raw.currency != DEFAULT_CURRENCY:
        inherited["derive_eur_figures"] = True
    stated = {key: value for key, value in inherited.items() if value is not None}
    return tuple(
        ManualLedgerTransactionPatch.model_validate(
            {**stated, "taxable_base": part.taxable_base, "iva_amount": part.iva_amount},
        )
        for part in parts
    )


def kept_part_revision(
    current: ActivityAssetRevision,
    *,
    kept_transaction_id: str,
    basis_amount: Decimal,
    non_deductible_iva: Decimal,
) -> ActivityAssetRevision:
    """Return the correction that moves an element from the whole purchase onto the part it keeps.

    The element keeps its evidence; only the payment it names and the cost the operator
    states for its part change.
    """
    lineage: AcquisitionLineageReference = current.acquisition
    return ActivityAssetRevision.model_validate(
        {
            **current.model_dump(),
            "revision_number": current.revision_number + 1,
            "supersedes_revision_id": current.revision_id,
            "acquisition": lineage.model_copy(update={"observed_transaction_id": kept_transaction_id}),
            "basis": current.basis.model_copy(
                update={"basis_amount": basis_amount, "non_deductible_iva": non_deductible_iva},
            ),
        },
    )


_CENT = Decimal("0.01")
_PARTS_DO_NOT_ADD_UP_LOCALE_KEYS = {
    "taxable_base": "ledger.actividad_asset.errors.split_acquisition_bases_do_not_add_up",
    "iva_amount": "ledger.actividad_asset.errors.split_acquisition_iva_does_not_add_up",
}


def _with_cents(amount: Decimal) -> Decimal:
    """Write an amount with its cents, which a stored figure may omit; a finer figure keeps its digits."""
    in_cents = amount.quantize(_CENT)
    return in_cents if in_cents == amount else amount


def _require_parts_add_up(parent: Transaction, parts: Sequence[AcquisitionPart]) -> None:
    for field, stated in (("taxable_base", parent.taxable_base), ("iva_amount", parent.iva_amount)):
        if stated is None:
            continue
        total = sum((getattr(part, field) for part in parts), Decimal("0"))
        if total != stated:
            raise ActividadAssetValidationError(
                translated_message=_PARTS_DO_NOT_ADD_UP_LOCALE_KEYS[field],
                context={"stated": _with_cents(stated), "parts": _with_cents(total)},
            )
