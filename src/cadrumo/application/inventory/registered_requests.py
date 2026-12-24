"""Canonical profile-bound inventory requests and operation identifiers."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.decimal.constants import MONEY_ZERO
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.identity.digest import ContentDigest
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import validate_utc_aware
from ...domain.buckets.event import BUCKET_ACTOR_LABEL_MAX_LENGTH
from ...domain.contribuyente.inventory.closing_foundations import (
    InventoryClosingAuthority,
    InventoryClosingDecisionEvidence,
    InventoryClosingValuationBasis,
    PhysicalClosingEvidence,
    PhysicalClosingObservation,
    PriorClosingContinuityEvidence,
)
from ...domain.contribuyente.inventory.closing_value_facts import (
    InventoryClosingValueFacts,
    InventoryPhysicalCountFacts,
)
from ...domain.contribuyente.inventory.corrections import InventoryCorrectionRefusalReason
from ...domain.contribuyente.inventory.records import (
    InventoryAcquisitionCompleteness,
    InventoryAcquisitionCost,
    InventoryAcquisitionEvidence,
    InventoryAttributableCostComponent,
    InventoryAttributableCostKind,
    InventoryCorrectionReason,
    InventoryRetirementReason,
    MovementKind,
    PurchaseLedgerRow,
    ValuationMethod,
    derive_inventory_acquisition_totals,
)
from ...domain.filing_evidence import FilingEvidenceReference
from ..operations.public_scalar import PublicDecimal, require_stated_decimal

if TYPE_CHECKING:
    from ...domain.contribuyente.inventory.closing_authority_records import InventoryClosingAuthorityRecord

INVENTORY_LIST_OPERATION_DEFINITION_ID = "ledger.inventory.list"
INVENTORY_CREATE_OPERATION_DEFINITION_ID = "ledger.inventory.create"
INVENTORY_MOVEMENT_ADD_OPERATION_DEFINITION_ID = "ledger.inventory.movement.add"
INVENTORY_VALUATION_PREVIEW_OPERATION_DEFINITION_ID = "ledger.inventory.valuation.preview"
INVENTORY_CLOSING_AUTHORITY_RECORD_OPERATION_DEFINITION_ID = "ledger.inventory.closing-authority.record"
INVENTORY_CLOSING_VALUE_RECORD_OPERATION_DEFINITION_ID = "ledger.inventory.closing-value.record"
INVENTORY_INSPECT_OPERATION_DEFINITION_ID = "ledger.inventory.inspect"
INVENTORY_DESCRIBE_OPERATION_DEFINITION_ID = "ledger.inventory.describe"
INVENTORY_CORRECT_OPERATION_DEFINITION_ID = "ledger.inventory.correct"
INVENTORY_MOVEMENT_CORRECT_OPERATION_DEFINITION_ID = "ledger.inventory.movement.correct"
INVENTORY_MOVEMENT_REVERSE_OPERATION_DEFINITION_ID = "ledger.inventory.movement.reverse"
INVENTORY_MOVEMENT_CLAIM_OPERATION_DEFINITION_ID = "ledger.inventory.movement.claim"
INVENTORY_RETIRE_OPERATION_DEFINITION_ID = "ledger.inventory.retire"
INVENTORY_RESTORE_OPERATION_DEFINITION_ID = "ledger.inventory.restore"

INVENTORY_VALIDATION_REFUSAL_CODE = "REFUSED_PROFILE_INVENTORY_VALIDATION"
INVENTORY_SERVICE_INPUT_REFUSAL_CODE = "REFUSED_INVENTORY_SERVICE_INPUT"
INVENTORY_NOT_FOUND_REFUSAL_CODE = "REFUSED_INVENTORY_ACTIVIDAD_NOT_FOUND"
INVENTORY_CONFLICT_REFUSAL_CODE = "REFUSED_INVENTORY_ACTIVIDAD_CONFLICT"

InventoryRefusalReason = Literal[
    InventoryCorrectionRefusalReason,
    "activity_conflict",
    "activity_not_found",
    "invalid_valuation_method",
    "duplicate_movement_id",
    "inventory_validation",
    "closing_authority_conflict",
    "closing_authority_invalid",
    "evidence_file_not_admitted",
    "prior_closing_document_needed",
]
type InventoryRefusalCode = Literal[
    "REFUSED_PROFILE_INVENTORY_VALIDATION",
    "REFUSED_INVENTORY_SERVICE_INPUT",
    "REFUSED_INVENTORY_ACTIVIDAD_NOT_FOUND",
    "REFUSED_INVENTORY_ACTIVIDAD_CONFLICT",
]
InventoryLedgerChangeOperationId = Literal[
    "describe",
    "correct",
    "movement.correct",
    "movement.reverse",
    "movement.claim",
    "retire",
    "restore",
]
InventoryMutationOperationId = Literal[
    InventoryLedgerChangeOperationId,
    "create",
    "movement.add",
    "valuation.preview",
    "closing-authority.record",
    "closing-value.record",
]
InventoryOperationId = Literal[InventoryMutationOperationId, "list", "inspect"]


class _InventoryRequest(BaseModel):
    """Common hidden-input policy for financial inventory operands."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID


class InventoryListRequest(_InventoryRequest):
    """List every activity ledger in one immutable profile."""


class InventoryCreateRequest(_InventoryRequest):
    """Create one inventory ledger for the exact profile and activity."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear
    valuation_method: str = Field(min_length=1)
    opening_stock: PublicDecimal = Field(default_factory=lambda: PublicDecimal(decimal="0"))

    _stated_decimals = field_validator("*")(require_stated_decimal)


def _stated_or(stated: PublicDecimal | None, derived: Decimal) -> Decimal:
    return derived if stated is None else Decimal(stated.decimal)


class InventoryAttributableCostComponentRequest(BaseModel):
    """Closed input row with decimal strings at the public operation boundary."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    component_id: str = Field(min_length=1, max_length=128)
    kind: InventoryAttributableCostKind
    taxable_base: PublicDecimal
    iva_amount: PublicDecimal
    deductible_iva_ratio: PublicDecimal
    evidence_references: tuple[FilingEvidenceReference, ...] = Field(min_length=1)

    _stated_decimals = field_validator("*")(require_stated_decimal)

    @classmethod
    def from_domain(
        cls,
        component: InventoryAttributableCostComponent,
    ) -> InventoryAttributableCostComponentRequest:
        """Project the established canonical stdin representation onto the worker DTO."""
        return cls(
            component_id=component.component_id,
            kind=component.kind,
            taxable_base=PublicDecimal(decimal=str(component.taxable_base)),
            iva_amount=PublicDecimal(decimal=str(component.iva_amount)),
            deductible_iva_ratio=PublicDecimal(decimal=str(component.deductible_iva_ratio)),
            evidence_references=component.evidence_references,
        )


class InventoryAcquisitionCostRequest(BaseModel):
    """Secure request DTO for sensitive purchase-cost evidence and amounts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    consideration_excluding_iva: PublicDecimal
    consideration_iva_amount: PublicDecimal
    consideration_deductible_iva_ratio: PublicDecimal
    attributable_cost_components: tuple[InventoryAttributableCostComponentRequest, ...]
    evidence: tuple[InventoryAcquisitionEvidence, ...] = Field(min_length=1)
    completeness: InventoryAcquisitionCompleteness
    consideration_recargo_amount: PublicDecimal | None = None
    directly_attributable_cost_total: PublicDecimal | None = None
    nonrecoverable_iva_included: PublicDecimal | None = None
    recoverable_iva_excluded: PublicDecimal | None = None
    total_acquisition_cost: PublicDecimal | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)

    @classmethod
    def from_domain(cls, acquisition: InventoryAcquisitionCost) -> InventoryAcquisitionCostRequest:
        """Keep the operator's canonical JSON payload while storing typed scalars."""
        return cls(
            consideration_excluding_iva=PublicDecimal(decimal=str(acquisition.consideration_excluding_iva)),
            consideration_iva_amount=PublicDecimal(decimal=str(acquisition.consideration_iva_amount)),
            consideration_deductible_iva_ratio=PublicDecimal(
                decimal=str(acquisition.consideration_deductible_iva_ratio),
            ),
            attributable_cost_components=tuple(
                InventoryAttributableCostComponentRequest.from_domain(component)
                for component in acquisition.attributable_cost_components
            ),
            evidence=acquisition.evidence,
            completeness=acquisition.completeness,
            consideration_recargo_amount=(
                None
                if acquisition.consideration_recargo_amount == MONEY_ZERO
                else PublicDecimal(decimal=str(acquisition.consideration_recargo_amount))
            ),
            directly_attributable_cost_total=PublicDecimal(decimal=str(acquisition.directly_attributable_cost_total)),
            nonrecoverable_iva_included=PublicDecimal(decimal=str(acquisition.nonrecoverable_iva_included)),
            recoverable_iva_excluded=PublicDecimal(decimal=str(acquisition.recoverable_iva_excluded)),
            total_acquisition_cost=PublicDecimal(decimal=str(acquisition.total_acquisition_cost)),
        )

    def to_domain(self) -> InventoryAcquisitionCost:
        """Build the canonical domain operand inside worker custody.

        Totals the request omits are derived from its components; totals it states
        are checked against that same derivation by the domain's validators.
        """
        components = tuple(
            InventoryAttributableCostComponent(
                component_id=component.component_id,
                kind=component.kind,
                taxable_base=Decimal(component.taxable_base.decimal),
                iva_amount=Decimal(component.iva_amount.decimal),
                deductible_iva_ratio=Decimal(component.deductible_iva_ratio.decimal),
                evidence_references=component.evidence_references,
            )
            for component in self.attributable_cost_components
        )
        consideration = Decimal(self.consideration_excluding_iva.decimal)
        iva = Decimal(self.consideration_iva_amount.decimal)
        ratio = Decimal(self.consideration_deductible_iva_ratio.decimal)
        stated_recargo = self.consideration_recargo_amount
        recargo = MONEY_ZERO if stated_recargo is None else Decimal(stated_recargo.decimal)
        derived = derive_inventory_acquisition_totals(
            consideration_excluding_iva=consideration,
            consideration_iva_amount=iva,
            consideration_recargo_amount=recargo,
            consideration_deductible_iva_ratio=ratio,
            attributable_cost_components=components,
        )
        return InventoryAcquisitionCost(
            consideration_excluding_iva=consideration,
            consideration_iva_amount=iva,
            consideration_recargo_amount=recargo,
            consideration_deductible_iva_ratio=ratio,
            attributable_cost_components=components,
            evidence=self.evidence,
            completeness=self.completeness,
            directly_attributable_cost_total=_stated_or(
                self.directly_attributable_cost_total, derived.directly_attributable_cost_total
            ),
            nonrecoverable_iva_included=_stated_or(
                self.nonrecoverable_iva_included, derived.nonrecoverable_iva_included
            ),
            recoverable_iva_excluded=_stated_or(self.recoverable_iva_excluded, derived.recoverable_iva_excluded),
            total_acquisition_cost=_stated_or(self.total_acquisition_cost, derived.total_acquisition_cost),
        )


class InventoryMovementAddRequest(_InventoryRequest):
    """Append one typed movement without putting source evidence on argv."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear
    movement_id: str = Field(min_length=1, max_length=64)
    movement_date: date
    kind: MovementKind
    quantity: PublicDecimal
    unit_cost: PublicDecimal | None = None
    taxable_base: PublicDecimal | None = None
    acquisition_cost: InventoryAcquisitionCostRequest | None = None
    ledger_row: PurchaseLedgerRow = PurchaseLedgerRow.UNSTATED
    claimed_transaction_id: TransactionId | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryValuationPreviewRequest(_InventoryRequest):
    """Run and audit a valuation preview for one exact activity ledger."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear


class InventoryInspectRequest(_InventoryRequest):
    """Read one exact activity ledger with its movements and retained history."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear


class InventoryLedgerChangeRequest(_InventoryRequest):
    """One change to an exact ledger; repeating ``correction_id`` with the same request is a replay."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear
    correction_id: str = Field(min_length=1, max_length=64)


class InventoryDescribeRequest(InventoryLedgerChangeRequest):
    """Replace the descriptive facts, which never enter valuation."""

    label: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, min_length=1, max_length=1024)


class InventoryCorrectRequest(InventoryLedgerChangeRequest):
    """Rectify the opening value or the valuation method of an unconsumed ledger."""

    reason: InventoryCorrectionReason
    opening_stock: PublicDecimal | None = None
    valuation_method: ValuationMethod | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryMovementCorrectRequest(InventoryLedgerChangeRequest):
    """Supersede one movement with a replacement under a new ``movement_id``."""

    target_movement_id: str = Field(min_length=1, max_length=64)
    reason: InventoryCorrectionReason
    movement_id: str = Field(min_length=1, max_length=64)
    movement_date: date
    kind: MovementKind
    quantity: PublicDecimal
    unit_cost: PublicDecimal | None = None
    taxable_base: PublicDecimal | None = None
    acquisition_cost: InventoryAcquisitionCostRequest | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryMovementReverseRequest(InventoryLedgerChangeRequest):
    """Take one movement out of the effective set, retaining it as evidence."""

    target_movement_id: str = Field(min_length=1, max_length=64)
    reason: InventoryCorrectionReason


class InventoryMovementClaimRequest(InventoryLedgerChangeRequest):
    """State which ledger transaction books one purchase, that none does, or clear the statement."""

    movement_id: str = Field(min_length=1, max_length=64)
    ledger_row: PurchaseLedgerRow
    claimed_transaction_id: TransactionId | None = None

    @model_validator(mode="after")
    def _transaction_only_when_claimed(self) -> InventoryMovementClaimRequest:
        if (self.ledger_row is PurchaseLedgerRow.CLAIMED) != (self.claimed_transaction_id is not None):
            raise ValueError("a transaction is named exactly when the purchase claims one")
        return self


class InventoryRetireRequest(InventoryLedgerChangeRequest):
    """Take the inventory out of the active register with every fact retained."""

    reason: InventoryRetirementReason


class InventoryRestoreRequest(InventoryLedgerChangeRequest):
    """Bring a retired inventory back to the active register."""


class InventoryPhysicalCountFactsInput(BaseModel):
    """What a year-end count found, with the documents that show it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    observed_on: date
    closing_value: PublicDecimal
    valuation_basis: InventoryClosingValuationBasis
    evidence: tuple[PhysicalClosingEvidence, ...] = Field(min_length=2)

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryClosingValueFactsInput(BaseModel):
    """The plain facts of one closing value; every fingerprint is derived behind this boundary.

    ``prior_evidence`` may stay empty only when the prior year's book holds its own closing.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    decision_id: str = Field(min_length=1, max_length=64)
    authority: InventoryClosingAuthority
    reason: str = Field(min_length=1, max_length=512)
    decision_evidence: tuple[InventoryClosingDecisionEvidence, ...] = Field(min_length=1)
    physical_count: InventoryPhysicalCountFactsInput | None = None
    prior_evidence: tuple[PriorClosingContinuityEvidence, ...] = ()

    def to_domain(self, *, actividad_id: str, year: int) -> InventoryClosingValueFacts:
        """Bind the facts to the book they close."""
        count = self.physical_count
        return InventoryClosingValueFacts(
            decision_id=self.decision_id,
            actividad_id=actividad_id,
            year=year,
            authority=self.authority,
            reason=self.reason,
            decision_evidence=self.decision_evidence,
            physical_count=(
                InventoryPhysicalCountFacts(
                    observed_on=count.observed_on,
                    closing_value=Decimal(count.closing_value.decimal),
                    valuation_basis=count.valuation_basis,
                    evidence=count.evidence,
                )
                if count is not None
                else None
            ),
            prior_evidence=self.prior_evidence,
        )


class InventoryClosingValueRecordRequest(_InventoryRequest):
    """Record one book's closing value from plain facts."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear
    facts: InventoryClosingValueFactsInput


class InventoryClosingAuthorityDecisionRequest(BaseModel):
    """Strict wire DTO for an inventory closing-authority decision.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    decision_id: str = Field(min_length=1, max_length=128)
    actividad_id: str = Field(min_length=1)
    filing_year: FilingYear
    authority: InventoryClosingAuthority
    physical_observation_id: str | None = Field(default=None, min_length=1, max_length=128)
    physical_observation_fingerprint: ContentDigest | None = None
    reason: str = Field(min_length=1, max_length=512)
    actor: str = Field(min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    source_command: str = Field(min_length=1, max_length=128)
    decided_at: datetime
    evidence: tuple[InventoryClosingDecisionEvidence, ...] = Field(min_length=1)

    _decision_timestamp_is_utc = field_validator("decided_at", mode="after")(
        pydantic_validation_boundary(validate_utc_aware)
    )


class InventoryPriorClosingLinkRequest(BaseModel):
    """Strict wire DTO for one immediately prior authoritative closing link."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    actividad_id: str = Field(min_length=1)
    current_filing_year: FilingYear
    prior_filing_year: FilingYear
    prior_authoritative_closing_value: PublicDecimal
    current_opening_value: PublicDecimal
    prior_authoritative_source_fingerprint: ContentDigest
    prior_authoritative_closing_fingerprint: ContentDigest
    evidence: tuple[PriorClosingContinuityEvidence, ...] = Field(min_length=1)

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryPhysicalClosingObservationRequest(BaseModel):
    """Strict wire DTO for a physical closing observation and its evidence."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    observation_id: str = Field(min_length=1, max_length=128)
    observed_on: date
    as_of_date: date
    actividad_id: str = Field(min_length=1)
    filing_year: FilingYear
    closing_value: PublicDecimal
    valuation_basis: InventoryClosingValuationBasis
    evidence: tuple[PhysicalClosingEvidence, ...] = Field(min_length=2)

    _stated_decimals = field_validator("*")(require_stated_decimal)


class InventoryClosingAuthorityRecordInput(BaseModel):
    """Full bounded private request for a closing-authority record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    decision: InventoryClosingAuthorityDecisionRequest
    physical_observation: InventoryPhysicalClosingObservationRequest | None = None
    prior_closing_link: InventoryPriorClosingLinkRequest

    @classmethod
    def from_domain(cls, record: InventoryClosingAuthorityRecord) -> InventoryClosingAuthorityRecordInput:
        """Convert the established canonical JSON record into the closed worker DTO."""
        decision = record.decision
        physical = record.physical_observation
        prior = record.prior_closing_link
        return cls(
            decision=InventoryClosingAuthorityDecisionRequest(
                decision_id=decision.decision_id,
                actividad_id=decision.actividad_id,
                filing_year=decision.filing_year,
                authority=decision.authority,
                physical_observation_id=decision.physical_observation_id,
                physical_observation_fingerprint=decision.physical_observation_fingerprint,
                reason=decision.reason,
                actor=decision.actor,
                source_command=decision.source_command,
                decided_at=decision.decided_at,
                evidence=decision.evidence,
            ),
            physical_observation=(
                InventoryPhysicalClosingObservationRequest(
                    observation_id=physical.observation_id,
                    observed_on=physical.observed_on,
                    as_of_date=physical.as_of_date,
                    actividad_id=physical.actividad_id,
                    filing_year=physical.filing_year,
                    closing_value=PublicDecimal(decimal=str(physical.closing_value)),
                    valuation_basis=physical.valuation_basis,
                    evidence=physical.evidence,
                )
                if physical is not None
                else None
            ),
            prior_closing_link=InventoryPriorClosingLinkRequest(
                actividad_id=prior.actividad_id,
                current_filing_year=prior.current_filing_year,
                prior_filing_year=prior.prior_filing_year,
                prior_authoritative_closing_value=PublicDecimal(
                    decimal=str(prior.prior_authoritative_closing_value),
                ),
                current_opening_value=PublicDecimal(decimal=str(prior.current_opening_value)),
                prior_authoritative_source_fingerprint=prior.prior_authoritative_source_fingerprint,
                prior_authoritative_closing_fingerprint=prior.prior_authoritative_closing_fingerprint,
                evidence=prior.evidence,
            ),
        )

    def to_domain(self, *, actor: str | None = None) -> InventoryClosingAuthorityRecord:
        """Build the canonical evidenced authority bundle inside worker custody.

        ``actor`` replaces the decision's typed actor when the executing session
        names the one to record; the decision's fingerprint covers it.
        """
        from ...domain.contribuyente.inventory.closing_authority_records import (
            InventoryClosingAuthorityDecision,
            InventoryClosingAuthorityRecord,
            PriorAuthoritativeClosingLink,
        )

        decision = InventoryClosingAuthorityDecision(
            decision_id=self.decision.decision_id,
            actividad_id=self.decision.actividad_id,
            filing_year=self.decision.filing_year,
            authority=self.decision.authority,
            physical_observation_id=self.decision.physical_observation_id,
            physical_observation_fingerprint=self.decision.physical_observation_fingerprint,
            reason=self.decision.reason,
            actor=self.decision.actor if actor is None else actor,
            source_command=self.decision.source_command,
            decided_at=self.decision.decided_at,
            evidence=self.decision.evidence,
        )
        physical = self.physical_observation
        physical_observation = (
            PhysicalClosingObservation(
                observation_id=physical.observation_id,
                observed_on=physical.observed_on,
                as_of_date=physical.as_of_date,
                actividad_id=physical.actividad_id,
                filing_year=physical.filing_year,
                closing_value=Decimal(physical.closing_value.decimal),
                valuation_basis=physical.valuation_basis,
                evidence=physical.evidence,
            )
            if physical is not None
            else None
        )
        prior = self.prior_closing_link
        prior_closing_link = PriorAuthoritativeClosingLink(
            actividad_id=prior.actividad_id,
            current_filing_year=prior.current_filing_year,
            prior_filing_year=prior.prior_filing_year,
            prior_authoritative_closing_value=Decimal(prior.prior_authoritative_closing_value.decimal),
            current_opening_value=Decimal(prior.current_opening_value.decimal),
            prior_authoritative_source_fingerprint=prior.prior_authoritative_source_fingerprint,
            prior_authoritative_closing_fingerprint=prior.prior_authoritative_closing_fingerprint,
            evidence=prior.evidence,
        )
        return InventoryClosingAuthorityRecord(
            decision=decision,
            physical_observation=physical_observation,
            prior_closing_link=prior_closing_link,
        )


class InventoryClosingAuthorityRecordRequest(_InventoryRequest):
    """Record one complete typed closing-authority source in the profile."""

    actividad_id: str = Field(min_length=1)
    year: FourDigitYear
    authority_record: InventoryClosingAuthorityRecordInput


__all__ = [
    "INVENTORY_CLOSING_AUTHORITY_RECORD_OPERATION_DEFINITION_ID",
    "INVENTORY_CONFLICT_REFUSAL_CODE",
    "INVENTORY_CORRECT_OPERATION_DEFINITION_ID",
    "INVENTORY_CREATE_OPERATION_DEFINITION_ID",
    "INVENTORY_DESCRIBE_OPERATION_DEFINITION_ID",
    "INVENTORY_INSPECT_OPERATION_DEFINITION_ID",
    "INVENTORY_LIST_OPERATION_DEFINITION_ID",
    "INVENTORY_MOVEMENT_ADD_OPERATION_DEFINITION_ID",
    "INVENTORY_MOVEMENT_CLAIM_OPERATION_DEFINITION_ID",
    "INVENTORY_MOVEMENT_CORRECT_OPERATION_DEFINITION_ID",
    "INVENTORY_MOVEMENT_REVERSE_OPERATION_DEFINITION_ID",
    "INVENTORY_NOT_FOUND_REFUSAL_CODE",
    "INVENTORY_RESTORE_OPERATION_DEFINITION_ID",
    "INVENTORY_RETIRE_OPERATION_DEFINITION_ID",
    "INVENTORY_SERVICE_INPUT_REFUSAL_CODE",
    "INVENTORY_VALIDATION_REFUSAL_CODE",
    "INVENTORY_VALUATION_PREVIEW_OPERATION_DEFINITION_ID",
    "InventoryAcquisitionCostRequest",
    "InventoryAttributableCostComponentRequest",
    "InventoryClosingAuthorityDecisionRequest",
    "InventoryClosingAuthorityRecordInput",
    "InventoryClosingAuthorityRecordRequest",
    "InventoryCorrectRequest",
    "InventoryCreateRequest",
    "InventoryDescribeRequest",
    "InventoryInspectRequest",
    "InventoryLedgerChangeOperationId",
    "InventoryLedgerChangeRequest",
    "InventoryListRequest",
    "InventoryMovementAddRequest",
    "InventoryMovementClaimRequest",
    "InventoryMovementCorrectRequest",
    "InventoryMovementReverseRequest",
    "InventoryMutationOperationId",
    "InventoryOperationId",
    "InventoryPhysicalClosingObservationRequest",
    "InventoryPriorClosingLinkRequest",
    "InventoryRefusalCode",
    "InventoryRefusalReason",
    "InventoryRestoreRequest",
    "InventoryRetireRequest",
    "InventoryValuationPreviewRequest",
]
