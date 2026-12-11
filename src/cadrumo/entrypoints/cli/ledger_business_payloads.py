"""Typed ``--json`` payload schemas for the ledger invoice/inventory/evidence sub-apps.

Extracted from :mod:`~entrypoints.cli.ledger_results` to keep that
module under its size budget (`aeat-architecture-boundaries`,
`aeat-architecture-boundaries`); follows the same split pattern the
module's own docstring documents for
:mod:`~entrypoints.cli.ledger_rule_results`,
:mod:`~entrypoints.cli.ledger_llm_payloads`, and
:mod:`~entrypoints.cli.ledger_catalogue_invoice_results`.
Covers two CLI sub-app payload families:

* P07 -- the ``inventory`` sub-app.
* P08 -- the purchase-invoice ``evidence`` sub-app.

The ``invoice`` noun-group is *not* here: every invoice payload lives in
:mod:`~entrypoints.cli.ledger_catalogue_invoice_results`, which projects the
sole invoice aggregate.

Each class is a strict :class:`~core.json_contract.OutputSchema` subclass and
a deferred public schema target referenced by production-authored CommandSpec.
Consumers import these schemas from this defining module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AfterValidator, Field, NonNegativeInt, field_validator

from ...application.ledger.evidence_draft import UnreadConfirmField
from ...application.ledger.evidence_followup_contracts import EvidenceReviewReasonWordsWire
from ...application.ledger.invoice_draft_payloads import (
    EvidenceDraftDiscrepancyPayload,
    EvidenceFieldAmbiguityCandidatePayload,
    EvidenceFieldProvenancePayload,
    EvidenceFindingWordsPayload,
)
from ...core.decimal.constants import ZERO
from ...core.decimal.grammar import is_non_negative_canonical_decimal
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FourDigitYear
from ...core.hex import Hex64Str
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.json_contract import OutputSchema
from ...core.parsing.codes import IsoCurrencyCode
from ...core.percentage import PERCENTAGE_MAX, PERCENTAGE_MIN
from ...core.text_bounds import NonEmptyStr, PositiveCount
from ...core.unit_proportion import UNIT_PROPORTION_MAX, UNIT_PROPORTION_MIN
from ...domain.contribuyente.inventory.records import (
    INVENTORY_SCHEMA_VERSION,
    MovementKind,
    ValuationMethod,
)
from .decimal_wire import bounded_decimal_wire_validator
from .wire_scalars import IsoDateText, enum_value_validator

# The inventory transport is built by dumping the canonical InventoryLedger to
# JSON and re-validating the mapping, so every field below stays a string on
# the wire while carrying the canonical model's own bound.
#
# The two SCALE bounds read the constants that define those scales rather than
# respelling the numbers. That matters more here than the saving suggests: the
# same subsystem carries an ``iva_rate`` on the percentage scale and a
# deductible ratio on the share scale, and a local ``_HUNDRED`` beside a local
# ``_ONE`` is exactly the pairing that lets one field silently take the other
# convention. Named constants say which scale is meant.
_PositiveQuantity = Annotated[str, bounded_decimal_wire_validator(minimum=ZERO, exclusive_minimum=True)]
_NonNegativeAmount = Annotated[str, bounded_decimal_wire_validator(minimum=ZERO)]
_IvaRatePct = Annotated[str, bounded_decimal_wire_validator(minimum=PERCENTAGE_MIN, maximum=PERCENTAGE_MAX)]
_DeductibleRatio = Annotated[
    str, bounded_decimal_wire_validator(minimum=UNIT_PROPORTION_MIN, maximum=UNIT_PROPORTION_MAX)
]
_MovementKindText = Annotated[str, enum_value_validator(MovementKind)]
_ValuationMethodText = Annotated[str, enum_value_validator(ValuationMethod)]


def _validate_inventory_schema_version(value: str) -> str:
    """Refuse a schema version the canonical InventoryLedger would reject."""
    if value != INVENTORY_SCHEMA_VERSION:
        raise ValueError(f"unsupported inventory schema_version {value!r}; expected {INVENTORY_SCHEMA_VERSION!r}")
    return value


_InventorySchemaVersion = Annotated[str, AfterValidator(_validate_inventory_schema_version)]

if TYPE_CHECKING:
    from ...application.inventory.service import InventoryValuationPreviewResult

# ---------------------------------------------------------------------------
# P07 — Inventory sub-app
# ---------------------------------------------------------------------------


class InventoryStockLayerPayload(OutputSchema):
    """One :class:`StockLayer` transport row."""

    sku: NonEmptyStr = "default"
    quantity: _PositiveQuantity
    unit_cost: _NonNegativeAmount
    source_movement_id: NonEmptyStr


class InventoryAcquisitionCostSummaryPayload(OutputSchema):
    """Operator-safe acquisition summary without evidence identities."""

    consideration_excluding_iva: _NonNegativeAmount
    directly_attributable_cost_total: _NonNegativeAmount
    nonrecoverable_iva_included: _NonNegativeAmount
    recoverable_iva_excluded: _NonNegativeAmount
    total_acquisition_cost: _NonNegativeAmount
    component_count: NonNegativeInt
    evidence_count: PositiveCount
    complete: bool


class InventoryAttributableCostDetailPayload(OutputSchema):
    """One directly attributable cost as the operator stated it."""

    component_id: NonEmptyStr
    kind: NonEmptyStr
    taxable_base: str
    iva_amount: str
    deductible_iva_ratio: str
    evidence_references: list[str]


class InventoryAcquisitionDocumentPayload(OutputSchema):
    """One purchase document's identity."""

    reference: NonEmptyStr
    evidence_kind: NonEmptyStr
    content_digest: NonEmptyStr
    file_name: str | None = None


class InventoryAcquisitionDetailPayload(OutputSchema):
    """The private facts of one purchase, shown only by ``inventory inspect``."""

    consideration_iva_amount: str
    consideration_deductible_iva_ratio: str
    components: list[InventoryAttributableCostDetailPayload]
    documents: list[InventoryAcquisitionDocumentPayload]
    consideration_evidence: NonEmptyStr
    attributable_cost_review_evidence: NonEmptyStr
    iva_recoverability_review_evidence: NonEmptyStr


class InventoryMovementPayload(OutputSchema):
    """One :class:`MovementRecord` transport row."""

    movement_id: NonEmptyStr
    movement_date: IsoDateText
    kind: _MovementKindText
    sku: NonEmptyStr = "default"
    quantity: _PositiveQuantity
    unit_cost: _NonNegativeAmount | None = None
    taxable_base: _NonNegativeAmount | None = None
    iva_rate: _IvaRatePct
    iva_amount: _NonNegativeAmount | None = None
    deductible_iva_ratio: _DeductibleRatio
    acquisition_cost: InventoryAcquisitionCostSummaryPayload | None = None
    schema_version: _InventorySchemaVersion
    acquisition_detail: InventoryAcquisitionDetailPayload | None = None
    ledger_row: NonEmptyStr = "unstated"
    claimed_transaction_id: str | None = None


class InventoryClosingAuthorityFingerprintPayload(OutputSchema):
    """Non-sensitive identities for a persisted closing-authority bundle."""

    record: str
    decision: str
    physical_observation: str | None = None
    prior_closing_link: str


class InventoryDescriptorPayload(OutputSchema):
    """The descriptive facts of one inventory."""

    label: NonEmptyStr
    description: str | None = None


class InventoryHistoryEntryPayload(OutputSchema):
    """One retained change with the fact it displaced, evidence payloads removed."""

    correction_id: NonEmptyStr
    kind: NonEmptyStr
    recorded_at: NonEmptyStr
    actor: NonEmptyStr
    correction_reason: str | None = None
    retirement_reason: str | None = None
    superseded_movement: InventoryMovementPayload | None = None
    replacement_movement_id: str | None = None
    prior_opening_stock: str | None = None
    prior_valuation_method: str | None = None
    prior_descriptor: InventoryDescriptorPayload | None = None


class InventoryLedgerPayload(OutputSchema):
    """One per-actividad inventory ledger record.

    Mirrors :class:`InventoryLedger`'s
    ``model_dump(mode='json')`` plus the ``bucket_event_ids`` field the
    CLI appends at the emit site. Worker advisories are presented separately
    through envelope notices, rather than copied into this state payload.
    """

    actividad_id: NonEmptyStr
    year: FourDigitYear
    valuation_method: _ValuationMethodText
    opening_stock: _NonNegativeAmount
    opening_layers: list[InventoryStockLayerPayload] = []
    closing_authority_fingerprints: InventoryClosingAuthorityFingerprintPayload | None = None
    period_movements: list[InventoryMovementPayload] = []
    schema_version: _InventorySchemaVersion
    bucket_event_ids: list[str] = []
    descriptor: InventoryDescriptorPayload | None = None
    retired: bool = False
    retirement_reason: str | None = None
    history: list[InventoryHistoryEntryPayload] = []


class InventoryOptionPayload(OutputSchema):
    """One offered value and the key of its word."""

    value: NonEmptyStr
    label_key: NonEmptyStr
    role: str | None = None
    effect_key: str | None = None


class InventoryOptionFamilyPayload(OutputSchema):
    """One closed vocabulary."""

    family: NonEmptyStr
    options: list[InventoryOptionPayload]


class InventoryOptionsResult(OutputSchema):
    """JSON envelope for ``aeat app ledger inventory options``."""

    families: list[InventoryOptionFamilyPayload]


class InventoryClaimCandidatePayload(OutputSchema):
    """One ledger transaction a purchase may claim."""

    transaction_id: NonEmptyStr
    booked_date: IsoDateText
    counterparty: str | None = None
    description: NonEmptyStr
    currency: IsoCurrencyCode
    taxable_base: str | None = None
    iva_amount: str | None = None
    recargo_amount: str | None = None


class InventoryClaimCandidatesResult(OutputSchema):
    """JSON envelope for ``aeat app ledger inventory movement claim-candidates``."""

    actividad_id: NonEmptyStr
    year: FourDigitYear
    movement_id: NonEmptyStr
    candidates: list[InventoryClaimCandidatePayload]


class InventoryEvidenceAddResult(OutputSchema):
    """JSON envelope for ``aeat app ledger inventory evidence-add``."""

    reference: NonEmptyStr
    content_digest: NonEmptyStr


class InventoryListRowPayload(InventoryLedgerPayload):
    """One inventory summary row returned by the list command."""

    schema_version: _InventorySchemaVersion = INVENTORY_SCHEMA_VERSION
    movement_count: int = 0
    label: str | None = None
    correction_count: int = 0


class InventoryListResult(OutputSchema):
    """JSON envelope for ``aeat app ledger inventory list``."""

    bucket_id: BucketId
    rows: list[InventoryListRowPayload]
    count: int


class InventoryCreateResult(InventoryLedgerPayload):
    """JSON envelope for ``aeat app ledger inventory create``."""


class InventoryMovementAddResult(InventoryLedgerPayload):
    """JSON envelope for ``aeat app ledger inventory movement add``."""


class InventoryInspectResult(InventoryLedgerPayload):
    """JSON envelope for ``aeat app ledger inventory inspect``."""


class InventoryLedgerChangeResult(InventoryLedgerPayload):
    """JSON envelope for every inventory edit, rectification, retirement and restoration.

    ``outcome`` is ``applied``, or ``replayed`` when this exact request already applied.
    """

    outcome: NonEmptyStr


class InventoryClosingAuthorityRecordResult(OutputSchema):
    """Redacted result of recording inventory closing authority."""

    actividad_id: str
    year: int
    authority_record_fingerprint: str
    decision_fingerprint: str
    physical_observation_fingerprint: str | None = None
    prior_closing_link_fingerprint: str


class InventoryValuationPreviewPayload(OutputSchema):
    """JSON envelope for ``aeat app ledger inventory valuation preview``.

    Distinct from the application wrapper
    :class:`InventoryValuationPreviewResult`: this envelope *flattens* that wrapper, projecting its inner
    ``preview`` (:class:`InventoryValuationPreview`)
    fields and lifting the wrapper's ``bucket_event_ids`` to the top level.
    Derive via
    :meth:`~entrypoints.cli.ledger_business_payloads.InventoryValuationPreviewPayload.from_result`.
    """

    actividad_id: str
    year: int
    valuation_method: str
    derived_closing_value: str
    cogs: str
    bucket_event_ids: list[str] = []

    @field_validator("derived_closing_value", "cogs")
    @classmethod
    @pydantic_validation_boundary
    def _is_a_non_negative_canonical_amount(cls, value: str) -> str:
        """A closing inventory value and a cost of goods sold are magnitudes.

        Both are bounded ``ge=0`` on the record this payload flattens, and both
        lost that bound in the projection to a string.
        """
        if not is_non_negative_canonical_decimal(value):
            raise ValueError(f"amount must be a non-negative canonical decimal, got {value!r}")
        return value

    @classmethod
    def from_result(cls, result: InventoryValuationPreviewResult) -> InventoryValuationPreviewPayload:
        """Flatten the application preview wrapper into this CLI envelope.

        The wrapper carries an inner ``preview`` plus ``bucket_event_ids``;
        ``model_dump(mode="json")`` on the inner preview performs the
        enum/Decimal coercion, and the event ids are lifted onto the same level.

        Returns:
            :class:`InventoryValuationPreviewPayload`:
            Flattened CLI JSON envelope.
        """
        data = result.preview.model_dump(mode="json")
        data["bucket_event_ids"] = list(result.bucket_event_ids)
        return cls.model_validate(data)


# ---------------------------------------------------------------------------
# P08 — Purchase-invoice evidence sub-app
# ---------------------------------------------------------------------------


class EvidenceRecordPayload(OutputSchema):
    """One purchase-invoice evidence record.

    Mirrors ``PurchaseInvoiceEvidence.model_dump(mode='json')`` plus the
    ``bucket_event_ids`` field the CLI appends at the emit site (defaults
    to empty for read verbs).
    """

    evidence_id: str
    bucket_id: BucketId
    source_path: str
    source_sha256: str
    attachment_id: str | None = None
    media_kind: str
    supplier: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    taxable_base: str | None = None
    iva_rate: str | None = None
    iva_amount: str | None = None
    notes: str = ""
    created_at: str
    updated_at: str
    readability: Literal["readable", "unreadable", "unchecked"] = "unchecked"
    document_shape: str | None = None
    unreadable_cause: str | None = None
    readability_checked_at: str | None = None
    bucket_event_ids: list[str] = []


class EvidenceAddResult(EvidenceRecordPayload):
    """JSON envelope for ``aeat app ledger evidence add``."""


class EvidenceViewResult(EvidenceRecordPayload):
    """JSON envelope for ``aeat app ledger evidence view``."""


class EvidenceUpdateResult(EvidenceRecordPayload):
    """JSON envelope for ``aeat app ledger evidence update``."""


class EvidenceRemoveResult(EvidenceRecordPayload):
    """JSON envelope for ``aeat app ledger evidence remove``."""


class EvidenceVerifyResult(EvidenceRecordPayload):
    """JSON envelope for ``aeat app ledger evidence verify``: the record with the finding the check kept."""


class EvidenceListResult(OutputSchema):
    """JSON envelope for ``aeat app ledger evidence list``: the records read, newest first.

    ``total`` is how many records the profile holds; ``next_cursor`` continues
    after the records read and is ``None`` after the last one.
    """

    bucket_id: BucketId
    total: int
    items: list[EvidenceRecordPayload]
    next_cursor: str | None


class AttachmentReviewPayload(OutputSchema):
    """Review-safe provenance for one encrypted attachment."""

    attachment_id: str
    sha256: str
    mime_type: str
    bytes_size: int
    source: str
    provider_locator: str
    captured_at: str
    linked_invoice_ids: list[str] = []
    pending_review: bool


class AttachmentReviewQueueResult(OutputSchema):
    """Pending Drive attachments awaiting explicit invoice confirmation."""

    bucket_id: BucketId
    count: int
    rows: list[AttachmentReviewPayload] = []


class AttachmentReviewViewResult(AttachmentReviewPayload):
    """One stored attachment's non-secret metadata and provenance."""

    bucket_id: BucketId


class EvidencePageResult(OutputSchema):
    """One page of a stored document, drawn and written to the PNG file the operator named."""

    bucket_id: BucketId
    evidence_id: str | None = None
    attachment_id: Hex64Str
    media_type: str
    page: int
    page_count: int
    width: int
    height: int
    source_sha256: Hex64Str
    file_name: str | None = None
    output_path: str
    bytes_written: NonNegativeInt


class ConsentedDispatchPayload(OutputSchema):
    """One recorded off-host dispatch on the consent surface, and what its address names."""

    kind: Literal["dispatch"] = "dispatch"
    evidence_content_address: str
    reference_kind: Literal["evidence", "attachment"]
    source_file_name: str | None = None
    provider: str
    model: str
    surface: str
    recorded_at: str


class CloudDerivedArtefactPayload(OutputSchema):
    """One stored reading derived from an off-host read, and what its reference names."""

    kind: Literal["artefact"] = "artefact"
    evidence_reference: str
    reference_kind: Literal["evidence", "attachment"]
    source_file_name: str | None = None
    provenance_stamp: str
    transport: str | None = None
    drafted_at: str


class EvidenceConsentListResult(OutputSchema):
    """JSON envelope for ``aeat app ledger evidence consent list``: one page of one half of the history.

    ``part`` names the half, the documents sent off this computer or the
    readings made from them. ``transmitted_bytes_are_unrecallable`` is carried
    in the payload rather than only in the rendered text. A caveat that exists
    only in prose is invisible to the script consuming this envelope, and this
    is the one caveat on this surface that must never be missed.
    """

    bucket_id: BucketId
    part: Literal["dispatches", "artefacts"]
    transmitted_bytes_are_unrecallable: bool
    items: list[Annotated[ConsentedDispatchPayload | CloudDerivedArtefactPayload, Field(discriminator="kind")]] = []
    # Where the next page starts; ``None`` only when this half has no more rows.
    next_cursor: str | None = None


class EvidenceConfirmResult(OutputSchema):
    """JSON envelope for ``aeat app ledger evidence confirm``.

    Reports the persisted (or already-existing, on a guarded no-op) rich
    catalogue :class:`~domain.invoices.models.Invoice` -- mirroring
    ``CatalogueInvoiceRecordPayload`` -- plus the resolved evidence reference
    and a ``created`` flag distinguishing a fresh write
    (``aeat-cli-contract``) from a same-identity
    guarded retry.
    """

    bucket_id: BucketId
    evidence_id: str | None = None
    attachment_id: str | None = None
    source_sha256: Hex64Str
    reviewed_draft_sha256: Hex64Str
    created: bool
    invoice_id: InvoiceId
    kind: str
    invoice_number: str
    issued_at: str
    counterparty_name: str
    counterparty_tax_id: TaxIdIdentityToken
    counterparty_country: str
    base_total: str
    iva_total: str
    grand_total: str
    currency: IsoCurrencyCode
    payment_status: str
    linked_transaction_ids: list[str] = []
    notes: str = ""
    # The IVA treatment this confirm recorded and the rung that established it.
    # Both ``None`` where no resolution was attempted; ``iva_category`` alone is
    # ``None`` where the resolution ran and withheld a treatment, which the
    # outcome then names. Carried as a pair deliberately: a category placed by
    # the rule table and one settled by the rate the lines charged are the same
    # string, and only the outcome distinguishes them at rest.
    iva_category: str | None = None
    iva_category_outcome: str | None = None
    # The euro conversion stamp and the euro projection of the totals, at
    # parity with the catalogue surface through the shared field tuple. Every
    # one is ``None`` on a euro invoice, and the eur trio is ``None`` on a
    # foreign invoice no rate could be resolved for -- so the operator sees the
    # unconverted state at confirm, which is where they can still act on it.
    retention_rate: str | None = None
    retention_amount: str | None = None
    recargo_amount: str | None = None
    fx_rate: str | None = None
    fx_rate_date: str | None = None
    fx_rate_source: str | None = None
    base_total_eur: str | None = None
    iva_total_eur: str | None = None
    grand_total_eur: str | None = None
    # The provenance of the DRAFT the confirmation was based on, carried onto
    # the confirm surface too. The persisted invoice above is the operator's
    # decision; these say what the document was read to say and how, so a later
    # reader can tell an exactly-parsed figure from a model-read one without
    # re-running the extraction (D5: nothing launders a vision read into an
    # exact-looking one).
    provenance: list[EvidenceFieldProvenancePayload] = []
    discrepancies: list[EvidenceDraftDiscrepancyPayload] = []
    # The same envelopes with every operator-asserted field re-stamped OPERATOR.
    # Carried BESIDE `provenance` rather than replacing it: a correction is an
    # assertion, so the record must still answer what the document said.
    confirmed_provenance: list[EvidenceFieldProvenancePayload] = []
    # Address of the persisted confirmation provenance record -- who confirmed,
    # which fields they asserted, which findings they answered and how.
    confirmation_id: str | None = None


class EvidenceReviewFieldPayload(OutputSchema):
    """One reviewable field: what was read, how, from where, and how sure.

    The review row the human review gate is built around. A field row that
    showed only the value would make an exactly-parsed structured figure and a
    vision model's guess look identical at exactly the moment a person is
    deciding whether to accept it.

    ``value`` is the reading as printed, and ``anchor`` is the verbatim form it
    was read from -- ``"1.234,56 EUR"`` against a ``1234.56`` value. A field with
    no anchor and an ``unanchored`` outcome is the anti-fabrication signal
    reaching the operator intact: nobody can point at it in the document.

    ``refused_anchor`` is what keeps that signal from meaning two things at once.
    A blank anchor is reached both by a reader that offered nothing and by a
    reader whose offered form the check could not find, and this is the row where
    an operator reads a field's grounding -- so without the refusal beside the
    blank, the two arrive here identical and the operator cannot tell a reader
    limitation from a possible misread.
    """

    field: str
    value: str | None = None
    origin: str | None = None
    grounding: str | None = None
    anchor: str | None = None
    refused_anchor: str | None = None
    anchor_self_reported: bool = False
    candidates: list[EvidenceFieldAmbiguityCandidatePayload] = []
    # The printed context assigning an identity field to its party role, shown
    # on the review row for the same reason the anchor is: a person deciding
    # whether to accept a counterparty identifier needs to see what on the page
    # said it was the counterparty's, not only that it verified.
    role_evidence: str | None = None
    note: str = ""


class EvidenceReviewBlockerPayload(OutputSchema):
    """One finding that must be answered before this document may be confirmed.

    ``blocker_id`` is the address a resolution names. It is derived from what
    the blocker IS and never from the clock, so an operator can read a listing,
    inspect the document, and resolve the finding later against ids that have
    not moved.
    """

    blocker_id: str
    reason: str
    field: str | None = None
    detail: str = ""
    words: EvidenceFindingWordsPayload | None = None
    #: The sentence served for ``words`` and the language it is in.
    detail_words: str | None = None
    detail_words_language: str | None = None
    candidates: list[EvidenceFieldAmbiguityCandidatePayload] = []


class EvidenceReviewRowPayload(OutputSchema):
    """One pending draft in the review queue."""

    evidence_reference: str
    # What the reference names (an evidence record or an attachment) and the
    # document's file name as its record keeps it, so a row names the document.
    reference_kind: Literal["evidence", "attachment"]
    source_file_name: str | None = None
    extractor: str
    drafted_at: str
    blocking_count: int = 0
    reasons: list[str] = []
    reason_words: EvidenceReviewReasonWordsWire = []
    reason_words_language: Annotated[str, enum_value_validator(OutputLanguage)] | None = None
    # The queue's non-blocking half. A row carrying no blocker and two advisories
    # is a document nothing stops and something is wrong with, which the blocking
    # columns alone render identical to a clean one. Primary queue data rather
    # than a diagnostic: it is what the verb exists to report, per row, and the
    # channel carrying the operator's instruction about it is still `notices`.
    advisory_count: int = 0
    advisories: list[str] = []
    # The fields a confirm needs that the reading left empty; a row naming none and
    # carrying no blocker is the only one ready to confirm.
    unread_fields: list[UnreadConfirmField] = []


class EvidenceReviewListResult(OutputSchema):
    """JSON envelope for ``aeat app ledger evidence review list``.

    One page of the queue, newest draft first, never a confirmation surface. Every row is a document a person
    still has to look at; the filters narrow which ones, and narrowing to zero
    is an honest empty queue rather than a claim that nothing is pending.
    """

    bucket_id: BucketId
    filters: list[str] = []
    items: list[EvidenceReviewRowPayload] = []
    # Where the next page starts; ``None`` only when the queue has no more rows.
    # A page reads a bounded number of drafts, so it can hold fewer rows than
    # asked for while more follow.
    next_cursor: str | None = None


class EvidenceReviewViewResult(OutputSchema):
    """JSON envelope for ``aeat app ledger evidence review view``.

    Everything the review gate requires a person to have in front of them for
    one document: every field with its value, origin, verbatim anchor, grounding
    outcome and any competing candidates; every deterministic finding; the
    direction the reading path SUGGESTS with the basis it read that from; and
    the blocking findings that must each be answered before confirm.

    The typed lists are the contract. The flat ``fields`` view is for
    readability and is never the thing a consumer should parse for provenance.
    """

    bucket_id: BucketId
    evidence_reference: str
    extractor: str
    drafted_at: str
    transcription_sha256: str | None = None
    suggested_kind: str | None = None
    suggested_kind_basis: str = ""
    fields: list[EvidenceReviewFieldPayload] = []
    discrepancies: list[EvidenceDraftDiscrepancyPayload] = []
    blockers: list[EvidenceReviewBlockerPayload] = []
