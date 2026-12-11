"""Closed request, result, and profile capability contracts for evidence follow-up reads.

Core type: :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.

The review view is a person's projection: it carries the draft's text as the
document prints it. The review summary serves the same review to an automation with
every finding, status and amount, and with that text left out.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from ...core.config import Settings
from ...core.confirmation_gate import ConfirmationBlockReason, ReviewAdvisoryKind
from ...core.country_code import COUNTRY_CODE_ALPHA2_PATTERN
from ...core.draft_discrepancy import DraftDiscrepancyKind
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.hex import Hex16Str
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import validate_utc_aware
from ...domain.attachments.models import Attachment
from ...domain.attachments.protocols import AttachmentStoreProtocol
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.party_limits import INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
from ...domain.iva.schema import InvoiceKind
from ..operations.error_detail import MAX_OPERATION_ERROR_WORDS_LENGTH
from ..operations.next_step import OperationNextStepV1
from ..operations.page_contract import PageRequest, PageResult
from .attachment_review import AttachmentReviewItem
from .confirmation_record_repository import ConfirmationRecordRepositoryFactory
from .consent_withdrawal import CloudDerivedArtefact, ConsentedDispatch
from .evidence import PurchaseInvoiceEvidence
from .evidence_draft import UnreadConfirmField
from .evidence_followup_types import EvidenceFollowupReference, EvidenceFollowupText
from .evidence_review_advisories import (
    CountryVocabularyAdvisoryProjection,
    PartyAttributionAdvisoryProjection,
)
from .evidence_review_summaries import (
    LedgerEvidenceReviewSummaryProjection,
)
from .extraction_draft_repository import ExtractionDraftRepositoryFactory
from .invoice_evidence_operation_dtos import (
    ConfirmationBlockerProjectionV1,
    InvoiceDraftProjectionV1,
    LabelReadingFallbackProjectionV1,
)
from .preconditions import LedgerPreconditionCondition

LEDGER_EVIDENCE_ATTACHMENT_QUEUE_OPERATION_DEFINITION_ID = "ledger.evidence.attachment_queue"


LEDGER_EVIDENCE_ATTACHMENT_VIEW_OPERATION_DEFINITION_ID = "ledger.evidence.attachment_view"


LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID = "ledger.evidence.consent.list"


LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID = "ledger.evidence.review.list"


LEDGER_EVIDENCE_REVIEW_VIEW_OPERATION_DEFINITION_ID = "ledger.evidence.review.view"


LEDGER_EVIDENCE_REVIEW_SUMMARY_OPERATION_DEFINITION_ID = "ledger.evidence.review.summary"


MAX_EVIDENCE_FOLLOWUP_READ_ROWS = 4_096


_AttachmentId = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]


_AttachmentRows = Annotated[tuple[AttachmentReviewItem, ...], Field(max_length=MAX_EVIDENCE_FOLLOWUP_READ_ROWS)]


_BlockerRows = Annotated[tuple[ConfirmationBlockerProjectionV1, ...], Field(max_length=128)]


class EvidenceAttachmentStoreProtocol(AttachmentStoreProtocol, Protocol):
    """The attachment store of the evidence follow-ups, which also reads a page's manifests by key."""

    def manifests_many(self, attachment_ids: Collection[str]) -> Mapping[str, Attachment]:
        """Return the stored manifests among ``attachment_ids``, one keyed read per batch; absent ids are left out."""
        ...


class AttachmentStoreFactory(Protocol):
    """Compose the encrypted attachment capability for one active profile."""

    def __call__(self, bucket_id: str, /) -> AttachmentStoreProtocol:
        """Return the attachment store bound to ``bucket_id``."""
        ...


class EvidenceAttachmentStoreFactory(Protocol):
    """Compose the encrypted attachment capability, with batched manifest reads, for one active profile."""

    def __call__(self, bucket_id: str, /) -> EvidenceAttachmentStoreProtocol:
        """Return the attachment store bound to ``bucket_id``."""
        ...


class ConsentDispatchPageReader(Protocol):
    """Read one run of the consent ledger, newest stored first, by row id."""

    def __call__(
        self, bucket_id: str, *, before_row_id: int | None, limit: int
    ) -> tuple[tuple[int, ConsentedDispatch | None], ...]:
        """Return at most ``limit`` entries stored before ``before_row_id``, each with its row id.

        An entry that records no dispatch, a grant or a revocation, is
        ``None``: it transmitted nothing. Only the rows returned are read.
        """
        ...


class OffHostReadAskable(Protocol):
    """Whether the exact profile may be asked to acknowledge an off-host read."""

    def __call__(self, *, bucket_id: str) -> bool:
        """Answer the deployment and profile bars for ``bucket_id``; the acknowledgement stays per call."""
        ...


class LedgerHeldReferencesReader(Protocol):
    """Which evidence a ledger movement of one active profile holds, found by key."""

    def __call__(self, bucket_id: str, references: Collection[str], /) -> frozenset[str]:
        """Return the ids among ``references`` a stored movement holds as its evidence or one of its attachments."""
        ...


class EvidenceRecordsReader(Protocol):
    """Read purchase-invoice evidence records of one active profile by key, a batch at a time."""

    def by_ids(self, bucket_id: str, evidence_ids: Collection[str], /) -> Mapping[str, PurchaseInvoiceEvidence]:
        """Return the stored records among ``evidence_ids``; absent ids are left out."""
        ...

    def by_documents(self, bucket_id: str, digests: Collection[str], /) -> Mapping[str, PurchaseInvoiceEvidence]:
        """Return, for each of ``digests`` some record keeps the bytes of, the oldest such record."""
        ...


class InvoiceCatalogueFactory(Protocol):
    """Read the invoice catalogue of one active profile, for the parties it already names."""

    def __call__(self, bucket_id: str, /) -> InvoiceCatalogue:
        """Return the invoice catalogue kept for ``bucket_id``."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerEvidenceFollowupOperationPorts:
    """Explicit capabilities needed by the evidence follow-up reads."""

    settings: Settings
    attachment_store_factory: EvidenceAttachmentStoreFactory
    extraction_draft_repository_factory: ExtractionDraftRepositoryFactory
    confirmation_record_repository_factory: ConfirmationRecordRepositoryFactory
    consent_dispatch_pages: ConsentDispatchPageReader
    off_host_read_askable: OffHostReadAskable
    ledger_held_references: LedgerHeldReferencesReader
    evidence_records_reader: EvidenceRecordsReader
    invoice_catalogue_factory: InvoiceCatalogueFactory


class LedgerEvidenceAttachmentQueueRequest(BaseModel):
    """Private request for all pending attachments in one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID


class LedgerEvidenceAttachmentViewRequest(BaseModel):
    """Private request for one exact attachment manifest."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    attachment_id: _AttachmentId


class ConsentHistoryPart(StrEnum):
    """Which half of the consent history a page lists.

    ``DISPATCHES`` are the documents sent off this computer to be read;
    ``ARTEFACTS`` are the stored readings an off-host read made, or whose
    reader cannot be established.
    """

    DISPATCHES = "dispatches"
    ARTEFACTS = "artefacts"


class LedgerEvidenceConsentListRequest(PageRequest):
    """Private request for one page of one half of a profile's consent history, newest first."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    part: ConsentHistoryPart = ConsentHistoryPart.DISPATCHES


class LedgerEvidenceReviewListRequest(PageRequest):
    """Private request for one page of a profile's pending-review queue, newest draft first, optionally narrowed.

    ``evidence_reference`` narrows the queue to the one document's draft,
    read by its key: the page then holds that draft while it still waits for
    review and matches the other narrowings, or nothing.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    evidence_reference: EvidenceFollowupReference | None = None
    reason: ConfirmationBlockReason | None = None
    finding: DraftDiscrepancyKind | None = None
    advisory: ReviewAdvisoryKind | None = None
    blocking_only: bool = False


class LedgerEvidenceReviewViewRequest(BaseModel):
    """Private request for one pending extraction draft."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    evidence_reference: EvidenceFollowupReference


class LedgerEvidenceAttachmentQueueProjection(BaseModel):
    """Complete bounded pending-attachment projection for one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    count: NonNegativeInt
    rows: _AttachmentRows = ()

    @model_validator(mode="after")
    def _correlate_count_and_pending_rows(self) -> LedgerEvidenceAttachmentQueueProjection:
        if self.count != len(self.rows) or any(not row.pending_review for row in self.rows):
            raise ValueError("attachment queue count or pending status is inconsistent")
        attachment_ids = tuple(row.attachment_id for row in self.rows)
        if len(set(attachment_ids)) != len(self.rows) or attachment_ids != tuple(sorted(attachment_ids)):
            raise ValueError("attachment queue identities or order are inconsistent")
        return self


class LedgerEvidenceAttachmentViewProjection(BaseModel):
    """One review-safe attachment manifest for the exact profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    item: AttachmentReviewItem


class EvidenceReferenceKind(StrEnum):
    """What a draft's evidence reference names: an evidence record, or an attachment no record keeps."""

    EVIDENCE = "evidence"
    ATTACHMENT = "attachment"


#: A document's file name as a row names it.
_RowFileName = Annotated[str, Field(min_length=1, max_length=4_096)]


class ConsentedDispatchProjection(BaseModel):
    """One document sent off this computer to be read, and what its address names."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["dispatch"] = "dispatch"
    profile_bucket_id: str
    evidence_content_address: str
    reference_kind: EvidenceReferenceKind
    source_file_name: _RowFileName | None = None
    provider: str
    model: str
    surface: str
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    @pydantic_validation_boundary
    def _recorded_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @classmethod
    def from_dispatch(
        cls, value: ConsentedDispatch, *, reference_kind: EvidenceReferenceKind, source_file_name: str | None
    ) -> ConsentedDispatchProjection:
        """Copy every canonical consent fact into the schema-safe DTO, with what its address names."""
        return cls(**value.model_dump(), reference_kind=reference_kind, source_file_name=source_file_name)


class CloudDerivedArtefactProjection(BaseModel):
    """One stored reading an off-host read made, and what its reference names."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["artefact"] = "artefact"
    evidence_reference: str
    reference_kind: EvidenceReferenceKind
    source_file_name: _RowFileName | None = None
    provenance_stamp: str
    transport: str | None = None
    drafted_at: datetime

    @field_validator("drafted_at")
    @classmethod
    @pydantic_validation_boundary
    def _drafted_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @classmethod
    def from_artefact(
        cls, value: CloudDerivedArtefact, *, reference_kind: EvidenceReferenceKind, source_file_name: str | None
    ) -> CloudDerivedArtefactProjection:
        """Copy every canonical derived-artifact fact into the schema-safe DTO, with what its reference names."""
        return cls(**value.model_dump(), reference_kind=reference_kind, source_file_name=source_file_name)


#: One row of the consent history: a dispatch or a derived reading, told apart by ``kind``.
ConsentHistoryRowProjection = Annotated[
    ConsentedDispatchProjection | CloudDerivedArtefactProjection, Field(discriminator="kind")
]


class LedgerEvidenceConsentListProjection(PageResult[ConsentHistoryRowProjection]):
    """One page of one half of a profile's consent history, newest first.

    A page reads a bounded run of stored rows, so it can hold fewer rows than
    asked for, even none, while ``next_cursor`` names where reading continues.
    ``transmitted_bytes_are_unrecallable`` is always ``True``: a withdrawal
    stops later reads but cannot recall what was sent.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    part: ConsentHistoryPart
    transmitted_bytes_are_unrecallable: Literal[True] = True

    @model_validator(mode="after")
    def _rows_belong_to_the_part_and_profile(self) -> LedgerEvidenceConsentListProjection:
        wanted = (
            ConsentedDispatchProjection
            if self.part is ConsentHistoryPart.DISPATCHES
            else CloudDerivedArtefactProjection
        )
        if any(not isinstance(row, wanted) for row in self.items):
            raise ValueError("a consent history page holds rows of another part")
        if any(
            isinstance(row, ConsentedDispatchProjection) and row.profile_bucket_id != str(self.profile_id)
            for row in self.items
        ):
            raise ValueError("consent history contains a dispatch from another profile")
        return self


#: The most blocker reasons one review-queue row carries; its served sentences follow one per reason.
_MAX_ROW_REASONS = 64

KNOWN_PARTY_NAME_SAMPLE_SIZE = 4
"""How many of the catalogue's names for one party identifier a review proposes."""

ServedReasonSentence = Annotated[str, Field(min_length=1, max_length=MAX_OPERATION_ERROR_WORDS_LENGTH)]
#: Wire form of a review-queue row's served reason sentences, capped like the reasons they describe.
EvidenceReviewReasonWordsWire = Annotated[list[ServedReasonSentence], Field(max_length=_MAX_ROW_REASONS)]


class EvidenceReviewQueueRowProjection(BaseModel):
    """One pending draft with its complete blocker/advisory summary.

    ``reference_kind`` says what ``evidence_reference`` names, and
    ``source_file_name`` is the file name of the document as its evidence
    record keeps it, or ``None`` when no record keeps one, so a list can name
    the document without reading the evidence records.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    evidence_reference: EvidenceFollowupReference
    reference_kind: EvidenceReferenceKind
    source_file_name: Annotated[str, Field(min_length=1, max_length=4_096)] | None = None
    extractor: EvidenceFollowupText
    drafted_at: datetime
    blocking_count: NonNegativeInt
    reasons: Annotated[tuple[ConfirmationBlockReason, ...], Field(max_length=_MAX_ROW_REASONS)] = ()
    #: The sentence served for each reason, in the order of ``reasons``, and the language they are in.
    reason_words: Annotated[tuple[ServedReasonSentence, ...], Field(max_length=_MAX_ROW_REASONS)] = ()
    reason_words_language: OutputLanguage | None = None
    advisory_count: NonNegativeInt
    advisories: Annotated[tuple[ReviewAdvisoryKind, ...], Field(max_length=16)] = ()
    #: The fields a confirm needs that the reading left empty, for the side the review opens on.
    #: A row is ready to confirm only when it names none and has no blocker.
    unread_fields: Annotated[tuple[UnreadConfirmField, ...], Field(max_length=16)] = ()

    @field_validator("drafted_at")
    @classmethod
    @pydantic_validation_boundary
    def _drafted_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @model_validator(mode="after")
    def _correlate_counts_and_unique_summaries(self) -> EvidenceReviewQueueRowProjection:
        if self.advisory_count != len(self.advisories):
            raise ValueError("review queue advisory count does not match its kinds")
        if (
            len(set(self.reasons)) != len(self.reasons)
            or len(set(self.advisories)) != len(self.advisories)
            or len(set(self.unread_fields)) != len(self.unread_fields)
        ):
            raise ValueError("review queue row repeats a kind")
        if self.blocking_count < len(self.reasons):
            raise ValueError("review queue blocker summary exceeds its blocker count")
        if bool(self.reason_words) != (self.reason_words_language is not None) or (
            self.reason_words and len(self.reason_words) != len(self.reasons)
        ):
            raise ValueError("review queue reason words do not match its reasons")
        return self


class EvidenceConfirmPreconditionProjection(BaseModel):
    """A profile fact every confirm needs and this profile does not state.

    It belongs to the profile, not to any one draft: no draft in the queue can
    be confirmed until it is supplied, so the queue says so before a person
    works through a review, with the sentence and the step that supplies it.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    condition: LedgerPreconditionCondition
    words: ServedReasonSentence
    words_language: OutputLanguage
    next_step: OperationNextStepV1


class LedgerEvidenceReviewListProjection(PageResult[EvidenceReviewQueueRowProjection]):
    """One page of the pending-review queue, newest draft first, and the request's displayed filters.

    A page reads a bounded number of drafts, so when most of them are
    already settled or filtered out it can hold fewer rows than asked for,
    even none, while ``next_cursor`` names where reading continues; the
    queue has no more rows only when ``next_cursor`` is ``None``.
    ``confirm_precondition`` names the profile fact that stops every confirm,
    or is ``None`` when the profile states what a confirm reads from it.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    filters: Annotated[tuple[str, ...], Field(max_length=16)] = ()
    confirm_precondition: EvidenceConfirmPreconditionProjection | None = None

    @model_validator(mode="after")
    def _unique_rows(self) -> LedgerEvidenceReviewListProjection:
        references = tuple(row.evidence_reference for row in self.items)
        if len(set(references)) != len(references):
            raise ValueError("review queue rows name each reference once")
        return self


_CountryAlpha2 = Annotated[str, Field(pattern=f"^{COUNTRY_CODE_ALPHA2_PATTERN}$")]


class EvidenceReviewDirectionProjection(BaseModel):
    """What the operator and the reading each say about which side of the invoice the filer is on.

    ``declared_kind`` is the direction the operator stated when they imported
    the document; ``suggested_kind`` is what the reading proposed from the
    document's layout. Both are served as they are. ``preselected_kind`` is the
    one kind every statement present agrees on, so a review can open on it; it is
    ``None`` while nothing was said and while the two disagree, and ``disagree``
    says which of those it is. Neither statement overwrites the other, and
    neither is the decision: the operator states the kind when they confirm.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    declared_kind: InvoiceKind | None = None
    suggested_kind: InvoiceKind | None = None
    preselected_kind: InvoiceKind | None = None
    disagree: bool = False

    @classmethod
    def of(
        cls, *, declared_kind: InvoiceKind | None, suggested_kind: InvoiceKind | None
    ) -> EvidenceReviewDirectionProjection | None:
        """Combine the two statements, or return ``None`` when neither was made."""
        if declared_kind is None and suggested_kind is None:
            return None
        preselected_kind, disagree = _agreed_kind(declared_kind, suggested_kind)
        return cls(
            declared_kind=declared_kind,
            suggested_kind=suggested_kind,
            preselected_kind=preselected_kind,
            disagree=disagree,
        )

    @model_validator(mode="after")
    def _derived_from_the_two_statements(self) -> EvidenceReviewDirectionProjection:
        if self.declared_kind is None and self.suggested_kind is None:
            raise ValueError("a direction states the operator's kind or the reading's")
        if (self.preselected_kind, self.disagree) != _agreed_kind(self.declared_kind, self.suggested_kind):
            raise ValueError("a direction's preselection derives from the two statements it carries")
        return self


def _agreed_kind(
    declared_kind: InvoiceKind | None, suggested_kind: InvoiceKind | None
) -> tuple[InvoiceKind | None, bool]:
    """Return the kind every statement present agrees on, and whether two statements disagree."""
    if declared_kind is not None and suggested_kind is not None and declared_kind is not suggested_kind:
        return None, True
    return (declared_kind if declared_kind is not None else suggested_kind), False


class EvidenceReviewNifIvaPrefixCountryProjection(BaseModel):
    """The Member State whose NIF-IVA prefix each party's identification number carries.

    A suggestion for the person to accept as the counterparty's country, derived
    from the number's prefix alone (Directive 2006/112/EC art. 215). It says
    which State issued the identification, not where the party is established,
    and it is never written to the draft. A side is ``None`` when its number
    carries no recognised prefix, including a bare Spanish identifier.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    supplier: _CountryAlpha2 | None = None
    customer: _CountryAlpha2 | None = None

    @model_validator(mode="after")
    def _states_something(self) -> EvidenceReviewNifIvaPrefixCountryProjection:
        if self.supplier is None and self.customer is None:
            raise ValueError("a NIF-IVA prefix suggestion names at least one party's country")
        return self


_KnownPartyName = Annotated[str, Field(min_length=1, max_length=INVOICE_COUNTERPARTY_NAME_MAX_LENGTH)]
_KnownPartyNames = Annotated[tuple[_KnownPartyName, ...], Field(max_length=KNOWN_PARTY_NAME_SAMPLE_SIZE)]


class EvidenceReviewKnownPartyNamesProjection(BaseModel):
    """The names the invoice catalogue already holds for each party's read identifier.

    A proposal for the person to accept as the party's name in review, newest
    invoice first. It is never written to the draft: the reading's own name
    stays what the document printed, and a name the person accepts is a
    correction they confirm like any other. A side is empty when the catalogue
    holds no invoice with that party's identifier.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    supplier: _KnownPartyNames = ()
    customer: _KnownPartyNames = ()

    @model_validator(mode="after")
    def _names_something(self) -> EvidenceReviewKnownPartyNamesProjection:
        if not self.supplier and not self.customer:
            raise ValueError("a known-party proposal names at least one party")
        return self


_UnreadFieldRows = Annotated[tuple[UnreadConfirmField, ...], Field(max_length=16)]


class EvidenceReviewUnreadFieldsProjection(BaseModel):
    """The fields the review names unread, for each side the person may choose.

    ``received`` and ``issued`` name them for that side of the invoice;
    ``undecided`` names those that do not depend on the side, for a review
    whose side is not chosen yet. Each holds the fields a confirm needs that the
    reading left empty, then the figures the reading reported it could not
    finish. The queue row serves the entry for the side the review opens on, so
    the queue and the review say the same.

    ``withheld`` names the figures the document prints but the reading kept
    out because they do not add up, whatever the side; ``withheld_by`` is the
    id of the served finding that says so. They are in none of the other lists.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    received: _UnreadFieldRows = ()
    issued: _UnreadFieldRows = ()
    undecided: _UnreadFieldRows = ()
    withheld: _UnreadFieldRows = ()
    withheld_by: Hex16Str | None = None

    @model_validator(mode="after")
    def _withheld_names_its_finding(self) -> EvidenceReviewUnreadFieldsProjection:
        if bool(self.withheld) != (self.withheld_by is not None):
            raise ValueError("withheld figures are named with the finding that withheld them")
        return self


class LedgerEvidenceReviewViewProjection(BaseModel):
    """Full canonical draft plus every finding and advisory needed for review.

    ``label_reading_fallback`` is read off the stored record, not the draft: the
    draft store moves it there when it writes, so the draft a review loads never
    carries it.

    ``direction`` carries the operator's import direction beside the reading's
    suggestion, and ``counterparty_nif_iva_prefix_country`` the country each party's
    NIF-IVA prefix names; both are suggestions to review, never draft facts.

    ``off_host_read_offered`` says whether the person may be asked to send this
    profile's documents off this computer to be read: the deployment permits it,
    the off-host bar is off and the profile is eligible. It never stands for the
    acknowledgement, which each read asks for again, and it is ``False`` unless
    the backend found every bar open.

    ``known_party_names`` proposes the names the invoice catalogue holds for a
    party whose identifier the reading read; it is a suggestion to review.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    evidence_reference: EvidenceFollowupReference
    extractor: EvidenceFollowupText
    drafted_at: datetime
    draft: InvoiceDraftProjectionV1
    label_reading_fallback: LabelReadingFallbackProjectionV1 | None = None
    blockers: _BlockerRows = ()
    party_attribution_advisory: PartyAttributionAdvisoryProjection | None = None
    country_vocabulary_advisory: CountryVocabularyAdvisoryProjection | None = None
    direction: EvidenceReviewDirectionProjection | None = None
    counterparty_nif_iva_prefix_country: EvidenceReviewNifIvaPrefixCountryProjection | None = None
    off_host_read_offered: bool = False
    unread_fields: EvidenceReviewUnreadFieldsProjection = EvidenceReviewUnreadFieldsProjection()
    known_party_names: EvidenceReviewKnownPartyNamesProjection | None = None

    @field_validator("drafted_at")
    @classmethod
    @pydantic_validation_boundary
    def _drafted_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @model_validator(mode="after")
    def _blocker_ids_are_unique(self) -> LedgerEvidenceReviewViewProjection:
        blocker_ids = tuple(blocker.blocker_id for blocker in self.blockers)
        if len(set(blocker_ids)) != len(blocker_ids):
            raise ValueError("review view repeats a blocker identity")
        return self


class LedgerEvidenceAttachmentQueueExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceAttachmentQueueProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceAttachmentQueueExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("attachment queue result belongs to another profile")
        return self


class LedgerEvidenceAttachmentViewExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceAttachmentViewProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceAttachmentViewExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("attachment view result belongs to another profile")
        return self


class LedgerEvidenceConsentListExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceConsentListProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceConsentListExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("consent list result belongs to another profile")
        return self


class LedgerEvidenceReviewListExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceReviewListProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceReviewListExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("review queue result belongs to another profile")
        return self


class LedgerEvidenceReviewViewExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceReviewViewProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceReviewViewExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("review view result belongs to another profile")
        return self


class LedgerEvidenceReviewSummaryExecutionResult(BaseModel):
    """Encrypted result wrapper correlated to one profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceReviewSummaryProjection

    @model_validator(mode="after")
    def _profile_matches_result(self) -> LedgerEvidenceReviewSummaryExecutionResult:
        if self.profile_id != self.result.profile_id:
            raise ValueError("review summary result belongs to another profile")
        return self


__all__ = [
    "KNOWN_PARTY_NAME_SAMPLE_SIZE",
    "LEDGER_EVIDENCE_ATTACHMENT_QUEUE_OPERATION_DEFINITION_ID",
    "LEDGER_EVIDENCE_ATTACHMENT_VIEW_OPERATION_DEFINITION_ID",
    "LEDGER_EVIDENCE_CONSENT_LIST_OPERATION_DEFINITION_ID",
    "LEDGER_EVIDENCE_REVIEW_LIST_OPERATION_DEFINITION_ID",
    "LEDGER_EVIDENCE_REVIEW_SUMMARY_OPERATION_DEFINITION_ID",
    "LEDGER_EVIDENCE_REVIEW_VIEW_OPERATION_DEFINITION_ID",
    "MAX_EVIDENCE_FOLLOWUP_READ_ROWS",
    "AttachmentStoreFactory",
    "CloudDerivedArtefactProjection",
    "ConsentDispatchPageReader",
    "ConsentHistoryPart",
    "ConsentHistoryRowProjection",
    "ConsentedDispatchProjection",
    "EvidenceAttachmentStoreFactory",
    "EvidenceAttachmentStoreProtocol",
    "EvidenceConfirmPreconditionProjection",
    "EvidenceRecordsReader",
    "EvidenceReferenceKind",
    "EvidenceReviewDirectionProjection",
    "EvidenceReviewKnownPartyNamesProjection",
    "EvidenceReviewNifIvaPrefixCountryProjection",
    "EvidenceReviewQueueRowProjection",
    "EvidenceReviewReasonWordsWire",
    "EvidenceReviewUnreadFieldsProjection",
    "InvoiceCatalogueFactory",
    "LedgerEvidenceAttachmentQueueExecutionResult",
    "LedgerEvidenceAttachmentQueueProjection",
    "LedgerEvidenceAttachmentQueueRequest",
    "LedgerEvidenceAttachmentViewExecutionResult",
    "LedgerEvidenceAttachmentViewProjection",
    "LedgerEvidenceAttachmentViewRequest",
    "LedgerEvidenceConsentListExecutionResult",
    "LedgerEvidenceConsentListProjection",
    "LedgerEvidenceConsentListRequest",
    "LedgerEvidenceFollowupOperationPorts",
    "LedgerEvidenceReviewListExecutionResult",
    "LedgerEvidenceReviewListProjection",
    "LedgerEvidenceReviewListRequest",
    "LedgerEvidenceReviewSummaryExecutionResult",
    "LedgerEvidenceReviewViewExecutionResult",
    "LedgerEvidenceReviewViewProjection",
    "LedgerEvidenceReviewViewRequest",
    "LedgerHeldReferencesReader",
    "OffHostReadAskable",
]
