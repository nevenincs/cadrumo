"""Bounded, revision-pinned pages of the active profile's canonical views."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.errors.severity import BaseSeverity
from ...core.external_constants import OutputLanguage
from ...core.identity.digest import ContentDigest
from ...core.json_contract import NoticeSeverity
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operator_action_enums import (
    ActionArgumentSource,
    ActionArgumentStatus,
    ActionConditionality,
    ActionEvidenceProvenance,
    NoRecoveryOutcome,
)
from ...domain.user_profile.values import PROFILE_FACT_PATH_MAX_LENGTH, ProfileSetupState
from ..operations.models import CredentialFreeOperationRequest
from ..operator_actions.models import ActionArgumentBinding, ActionReference, ConditionEvidence, PreconditionVerdict
from ..workflow.profile_health import ProfileHealthStatus
from .commands import PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH, PROFILE_VALIDATION_ISSUE_MESSAGE_MAX_LENGTH
from .family_question import ProfileViewFamilyQuestionItem
from .family_rows import ProfileViewFamilyDraftItem, ProfileViewFamilyGroupItem, ProfileViewFamilyRowItem
from .field_help import ProfileFieldEjercicioStatement
from .overview import ProfileFieldView
from .question_view import ProfileViewQuestionItem

PROFILE_VIEW_OPERATION_DEFINITION_ID = "user-profile.view"
PROFILE_VIEW_PHASES = ("user-profile.view.read", "user-profile.view.project")
# Let normal overview pages fill the byte budget instead of issuing extra
# operation round trips for small schema fields. Keep a separate item-count bound.
PROFILE_VIEW_MAX_ITEMS = 128
# The result is nested in a settled-operation response and then a runtime frame.
# Keep generous space beneath that frame's 64 KiB ceiling for both envelopes.
PROFILE_VIEW_MAX_RESULT_BYTES = 20_000
_STATUS_FACT_PATHS = frozenset({"identity.tax_id", "activities.description", "iva.regime", "tax_residence.ccaa"})
# The status page is one indivisible item, so each part of it that grows with
# the profile holds a fixed share of the page budget at its widest: half for the
# blocking findings, a quarter for the missing details, an eighth for the scoped
# facts, and the last eighth for its name, health verdict, counts and the page
# envelope. Each list is cut to the first entries its share holds, keeping its
# full count and naming the page that serves every entry. A scoped fact is text
# of up to PROFILE_TEXT_MAX_LENGTH characters, which JSON writes in up to four
# bytes each, so no share of the page holds every one at its widest: a fact
# wider than its equal part of the facts share is named by path instead, and the
# facts page serves its intact value.
_STATUS_BLOCKING_NOTICE_BUDGET_BYTES: Final = PROFILE_VIEW_MAX_RESULT_BYTES // 2
_STATUS_MISSING_PATH_BUDGET_BYTES: Final = PROFILE_VIEW_MAX_RESULT_BYTES // 4
_STATUS_FACT_BUDGET_BYTES: Final = PROFILE_VIEW_MAX_RESULT_BYTES // 8
#: The most JSON bytes one scoped fact takes in the status item; a wider one is named on the facts page.
PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES: Final = _STATUS_FACT_BUDGET_BYTES // len(_STATUS_FACT_PATHS)
#: The JSON bytes of one missing path at its longest, with its quotes and separator.
_MISSING_PATH_MAX_JSON_BYTES: Final = PROFILE_FACT_PATH_MAX_LENGTH + len('"",')
#: How many missing details the status health names; the issues page serves them all.
PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT: Final = _STATUS_MISSING_PATH_BUDGET_BYTES // _MISSING_PATH_MAX_JSON_BYTES


class ProfileViewPageKind(StrEnum):
    """One independent page stream over a single profile revision."""

    FACTS = "facts"
    PREFERENCES = "preferences"
    ISSUES = "issues"
    READINESS_ISSUES = "readiness_issues"
    OVERVIEW = "overview"
    STATUS = "status"
    QUESTIONS = "questions"
    FAMILY_ROWS = "family_rows"


class ProfileViewStatusFactPointer(BaseModel):
    """A scoped fact too wide for the status item, named by path; the facts page serves its intact value."""

    model_config = STRICT_FROZEN_CONFIG

    path: str
    listed_on: Literal[ProfileViewPageKind.FACTS] = ProfileViewPageKind.FACTS


class ProfileViewHouseholdDraftFact(BaseModel):
    """One answer an unsaved household row holds, by the leaf it answers."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    leaf: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    value: str = Field(max_length=256, repr=False)


class ProfileViewHouseholdDraft(BaseModel):
    """The answers of one household row the operator has typed and not saved."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    group: str = Field(min_length=1, max_length=64)
    facts: tuple[ProfileViewHouseholdDraftFact, ...] = Field(max_length=64, repr=False)


class ProfileViewOperationRequest(CredentialFreeOperationRequest):
    """Read one page; a later page echoes the first page's record_revision and content_digest.

    Pinning keeps every page of one read on the same profile state: a continuation sends
    them as ``expected_revision`` and ``expected_content_digest``.

    ``household_draft`` re-resolves which leaves one household row asks for answers that are
    not saved. It is read for that resolution alone: never stored, logged or echoed, and the
    result is the single ``family_draft`` item.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    page_kind: ProfileViewPageKind = Field(
        default=ProfileViewPageKind.STATUS,
        description="Which page to read; left out, the status page. facts reads saved taxpayer values; "
        "questions pairs saved setup answers with canonical prompts, "
        "help and choices (no defaults). questions covers scalar setup fields, not all profile facts or tax duties. "
        "status describes basic setup readiness and what stands between an undeclared setup and its completion. "
        "preferences reads only the saved output language. "
        "family_rows reads the stored descendant and ascendant rows with their wording, and the household questions "
        "setup asks of this profile with the answer each one states. "
        "Read actual facts before asking the user.",
    )
    cursor: NonNegativeInt = Field(
        default=0,
        description="Index of the first item to return. Leave it 0 for the first page. A continuation "
        "(cursor above 0) passes the previous page's next_cursor and must also pin the profile with "
        "expected_revision and expected_content_digest.",
    )
    limit: int = Field(
        default=PROFILE_VIEW_MAX_ITEMS,
        ge=1,
        le=PROFILE_VIEW_MAX_ITEMS,
        description="The most items one page may hold. A page is also cut at "
        f"{PROFILE_VIEW_MAX_RESULT_BYTES} bytes, so it can hold fewer than the limit (around 25 questions) "
        "whatever the limit is; a short page is the last one only when its next_cursor is null.",
    )
    expected_revision: int | None = Field(
        default=None,
        ge=1,
        description="Required when cursor is above 0: the record_revision the first page returned. "
        "A continuation over a changed profile is refused as stale; read from cursor 0 again.",
    )
    expected_content_digest: ContentDigest | None = Field(
        default=None,
        description="Required when cursor is above 0: the content_digest the first page returned, "
        "sent together with expected_revision.",
    )
    output_language: OutputLanguage = OutputLanguage.ES
    household_draft: ProfileViewHouseholdDraft | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_complete_pin(self) -> Self:
        if (self.expected_revision is None) != (self.expected_content_digest is None):
            raise ValueError("profile view revision and digest must be pinned together")
        if self.cursor and self.expected_revision is None:
            raise ValueError(
                "a continuation (cursor above 0) requires expected_revision and expected_content_digest "
                "from the first page's record_revision and content_digest"
            )
        if self.household_draft is not None and self.page_kind is not ProfileViewPageKind.FAMILY_ROWS:
            raise ValueError("a household draft is read through the family rows page")
        return self


class ProfileViewFactItem(BaseModel):
    """One exact stored profile fact."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["fact"] = "fact"
    path: str
    value: str
    statements: tuple[ProfileFieldEjercicioStatement, ...] = Field(
        default=(),
        exclude_if=lambda statements: not statements,
        description="What a fact stated per ejercicio says for each one, in ejercicio order; value is then only the "
        "latest of them. Omitted for a fact that states no ejercicio.",
    )


class ProfileViewEvidenceValue(BaseModel):
    """One supported canonical health evidence value on the public wire."""

    model_config = STRICT_FROZEN_CONFIG

    key: str
    value: str | int | bool


class ProfileViewEvidence(BaseModel):
    """Ordered facts from one canonical failed-condition evidence record."""

    model_config = STRICT_FROZEN_CONFIG

    condition_id: str
    evidence_id: str
    provenance: ActionEvidenceProvenance
    values: tuple[ProfileViewEvidenceValue, ...]

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_distinct_ordered_values(self) -> Self:
        keys = tuple(item.key for item in self.values)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("health evidence facts must be distinct and ordered")
        return self


class ProfileViewActionArgument(BaseModel):
    """One supported argument binding from the canonical health verdict."""

    model_config = STRICT_FROZEN_CONFIG

    argument_name: str
    status: ActionArgumentStatus
    value: str | int | bool | None = None
    source: ActionArgumentSource | None = None
    source_key: str | None = None
    source_evidence_id: str | None = None


class ProfileViewPreconditionVerdict(BaseModel):
    """Strict portable shape of the existing application verdict, not a policy evaluator."""

    model_config = STRICT_FROZEN_CONFIG

    failed_condition_id: str
    evidence: tuple[ProfileViewEvidence, ...]
    action: ActionReference | None = None
    argument_bindings: tuple[ProfileViewActionArgument, ...] = ()
    missing_argument_names: tuple[str, ...] = ()
    conditionality: ActionConditionality
    no_recovery_outcome: NoRecoveryOutcome | None = None

    @classmethod
    def from_verdict(cls, verdict: PreconditionVerdict) -> ProfileViewPreconditionVerdict:
        """Copy only supported actual facts, refusing an unrepresentable value."""

        def supported(value: object) -> str | int | bool:
            if not isinstance(value, str | int | bool) or type(value) not in {str, int, bool}:
                raise ValueError("health verdict carries an unsupported public value")
            return value

        if verdict.alternative_actions:
            raise ValueError("health verdict carries alternative actions this view does not represent")
        return cls(
            failed_condition_id=verdict.failed_condition_id,
            evidence=tuple(
                ProfileViewEvidence(
                    condition_id=item.condition_id,
                    evidence_id=item.evidence_id,
                    provenance=item.provenance,
                    values=tuple(
                        ProfileViewEvidenceValue(key=key, value=supported(value))
                        for key, value in sorted(item.values.items())
                    ),
                )
                for item in verdict.evidence
            ),
            action=verdict.action,
            argument_bindings=tuple(
                ProfileViewActionArgument(
                    argument_name=item.argument_name,
                    status=item.status,
                    value=None if item.value is None else supported(item.value),
                    source=item.source,
                    source_key=item.source_key,
                    source_evidence_id=item.source_evidence_id,
                )
                for item in verdict.argument_bindings
            ),
            missing_argument_names=verdict.missing_argument_names,
            conditionality=verdict.conditionality,
            no_recovery_outcome=verdict.no_recovery_outcome,
        )

    def to_verdict(self) -> PreconditionVerdict:
        """Revalidate the exact evidence and action through the canonical owner."""
        return PreconditionVerdict(
            failed_condition_id=self.failed_condition_id,
            evidence=tuple(
                ConditionEvidence(
                    condition_id=item.condition_id,
                    evidence_id=item.evidence_id,
                    provenance=item.provenance,
                    values={fact.key: fact.value for fact in item.values},
                )
                for item in self.evidence
            ),
            action=self.action,
            argument_bindings=tuple(
                ActionArgumentBinding(
                    argument_name=item.argument_name,
                    status=item.status,
                    value=item.value,
                    source=item.source,
                    source_key=item.source_key,
                    source_evidence_id=item.source_evidence_id,
                )
                for item in self.argument_bindings
            ),
            missing_argument_names=self.missing_argument_names,
            conditionality=self.conditionality,
            no_recovery_outcome=self.no_recovery_outcome,
        )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_canonical_verdict(self) -> Self:
        self.to_verdict()
        return self


class ProfileViewHealth(BaseModel):
    """Public subset of the canonical exact-record health verdict."""

    model_config = STRICT_FROZEN_CONFIG

    active_profile: str
    status: Literal[ProfileHealthStatus.READY, ProfileHealthStatus.INCOMPLETE]
    missing_required: tuple[str, ...] = Field(
        description="The first required details still missing, at most "
        f"{PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT}; missing_required_listed_on names the page serving all of them.",
    )
    missing_required_count: NonNegativeInt = Field(description="How many required details are missing in all.")
    missing_required_listed_on: Literal[ProfileViewPageKind.ISSUES] | None = Field(
        description="The page that serves every missing detail, each as a finding at its path, or null when "
        "none is missing.",
    )
    precondition_verdict: ProfileViewPreconditionVerdict | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_bounded_missing_details(self) -> Self:
        if len(self.missing_required) != min(self.missing_required_count, PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT):
            raise ValueError("status health names the first missing details up to its bound")
        if (self.missing_required_listed_on is None) != (self.missing_required_count == 0):
            raise ValueError("status health names the page of its missing details exactly when one is missing")
        return self


class ProfileViewNoticeContextEntry(BaseModel):
    """One deterministic non-action notice context pair."""

    model_config = STRICT_FROZEN_CONFIG
    key: str
    value: str


class ProfileViewNoticeAction(BaseModel):
    """The action a notice offers, resolved to its command before it is served."""

    model_config = STRICT_FROZEN_CONFIG
    action_id: str = Field(min_length=1)
    target_command_key: str = Field(min_length=1)
    operation_id: str | None = Field(
        default=None,
        min_length=1,
        description="The registered operation that performs this action, when one does: submit it by this id. "
        "Null when the action is a command with no registered operation.",
    )


class ProfileViewNoticeItem(BaseModel):
    """One notice from the canonical projector, served on the overview and status pages."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["notice"] = "notice"
    severity: NoticeSeverity
    code: str
    message: str
    context: tuple[ProfileViewNoticeContextEntry, ...] | None = None
    action: ProfileViewNoticeAction | None = None


def _widest_blocking_notice_json_bytes() -> int:
    """The JSON bytes of the largest notice one blocking finding becomes, with its separator.

    A finding's code and message are capped in characters, and the widest JSON
    spelling of one character is a control character's six-byte escape.
    """
    widest = "\x00"
    notice = ProfileViewNoticeItem(
        severity=NoticeSeverity.WARNING,
        code=widest * PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH,
        message=widest * PROFILE_VALIDATION_ISSUE_MESSAGE_MAX_LENGTH,
    )
    return len(notice.model_dump_json().encode("utf-8")) + len(",")


#: How many blocking findings the status item names; the issues page serves them all.
PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT: Final = (
    _STATUS_BLOCKING_NOTICE_BUDGET_BYTES // _widest_blocking_notice_json_bytes()
)


def status_fact_fits(fact: ProfileViewFactItem) -> bool:
    """Whether ``fact`` fits its share of the status item, measured as the page serializes it."""
    return len(fact.model_dump_json().encode("utf-8")) <= PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES


class ProfileViewStatusItem(BaseModel):
    """One exact-record health and readiness projection for operator status."""

    model_config = STRICT_FROZEN_CONFIG

    kind: Literal["status"] = "status"
    display_name: str = Field(min_length=1)
    health: ProfileViewHealth
    baseline_ready: bool
    projection_valid: bool
    facts: tuple[ProfileViewFactItem, ...] = Field(
        description="The scoped facts the status item carries, each at most "
        f"{PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES} JSON bytes; a wider one is in facts_listed_on.",
    )
    facts_listed_on: tuple[ProfileViewStatusFactPointer, ...] = Field(
        default=(),
        description="The scoped facts too wide for the status item, each named by path with the page that "
        "serves its intact value.",
    )
    notices: tuple[ProfileViewNoticeItem, ...] = Field(
        default=(),
        description="What stands between an undeclared setup and its completion, as the overview page says it: "
        f"the first blocking findings, at most {PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT}, or the offer to "
        "declare the setup complete.",
    )
    blocking_count: NonNegativeInt = Field(
        description="How many blocking findings refuse the completion in all; notices names the first of them.",
    )
    blocking_listed_on: Literal[ProfileViewPageKind.ISSUES] | None = Field(
        description="The page that serves every blocking finding, or null when none blocks the completion.",
    )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_scoped_facts(self) -> Self:
        for paths in (tuple(item.path for item in self.facts), tuple(item.path for item in self.facts_listed_on)):
            if paths != tuple(sorted(set(paths))) or any(path not in _STATUS_FACT_PATHS for path in paths):
                raise ValueError("status facts must be distinct, ordered, and scoped")
        if {item.path for item in self.facts} & {item.path for item in self.facts_listed_on}:
            raise ValueError("a status fact is carried or named on the facts page, never both")
        if not all(map(status_fact_fits, self.facts)):
            raise ValueError("a status fact wider than its share is named on the facts page")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_bounded_blocking_findings(self) -> Self:
        if (self.blocking_listed_on is None) != (self.blocking_count == 0):
            raise ValueError("status names the page of its blocking findings exactly when one blocks")
        if self.blocking_count and len(self.notices) != min(
            self.blocking_count, PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT
        ):
            raise ValueError("status names the first blocking findings up to its bound")
        return self


class ProfileViewIssueItem(BaseModel):
    """One issue from the canonical validation service."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["issue"] = "issue"
    severity: BaseSeverity
    code: str = Field(min_length=1, max_length=64)
    path: str | None = None
    message: str = Field(max_length=512)


class ProfileViewHeadingItem(BaseModel):
    """The name an overview is headed with, leading its stream."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["heading"] = "heading"
    name: str = Field(max_length=512)
    """The taxpayer's name the profile states, else the profile's own name; empty when it has neither."""


class ProfileViewSectionItem(BaseModel):
    """One overview section header in schema order."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["section"] = "section"
    key: str
    title: str
    summary: str
    repeatable: bool


class ProfileViewFieldItem(BaseModel):
    """One schema field from its overview section."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["field"] = "field"
    section_key: str
    field: ProfileFieldView


class ProfileViewMissingItem(BaseModel):
    """One required path still absent from the overview."""

    model_config = STRICT_FROZEN_CONFIG
    kind: Literal["missing"] = "missing"
    path: str


type ProfileViewItem = Annotated[
    ProfileViewFactItem
    | ProfileViewStatusItem
    | ProfileViewIssueItem
    | ProfileViewHeadingItem
    | ProfileViewSectionItem
    | ProfileViewFieldItem
    | ProfileViewMissingItem
    | ProfileViewQuestionItem
    | ProfileViewFamilyGroupItem
    | ProfileViewFamilyRowItem
    | ProfileViewFamilyDraftItem
    | ProfileViewFamilyQuestionItem
    | ProfileViewNoticeItem,
    Field(discriminator="kind"),
]


class ProfileViewRefusalCode(StrEnum):
    """A read that cannot truthfully yield a complete page stream."""

    STALE_REVISION = "stale_revision"
    ITEM_TOO_LARGE = "item_too_large"
    PROJECTION_UNAVAILABLE = "projection_unavailable"
    INVALID_HOUSEHOLD_DRAFT = "invalid_household_draft"


def _validate_refused_page(result: ProfileViewOperationResult) -> None:
    if result.refusal_code is None or result.items or result.next_cursor is not None:
        raise ValueError("refused profile view cannot carry page items or completion")


def _validate_page_item_kinds(result: ProfileViewOperationResult) -> None:
    allowed = {
        ProfileViewPageKind.FACTS: {"fact"},
        ProfileViewPageKind.PREFERENCES: {"fact"},
        ProfileViewPageKind.QUESTIONS: {"question"},
        ProfileViewPageKind.ISSUES: {"issue"},
        ProfileViewPageKind.READINESS_ISSUES: {"issue"},
        ProfileViewPageKind.OVERVIEW: {"heading", "section", "field", "missing", "notice"},
        ProfileViewPageKind.STATUS: {"status"},
        ProfileViewPageKind.FAMILY_ROWS: {"family_group", "family_row", "family_question", "family_draft"},
    }[result.page_kind]
    if any(item.kind not in allowed for item in result.items):
        raise ValueError("profile view page contains another stream's item")
    if result.page_kind is ProfileViewPageKind.PREFERENCES:
        from ...domain.user_profile.setup_answers import PROFILE_OUTPUT_LANGUAGE_PATH

        if result.total_items > 1 or any(
            not isinstance(item, ProfileViewFactItem) or item.path != PROFILE_OUTPUT_LANGUAGE_PATH
            for item in result.items
        ):
            raise ValueError("profile preferences may disclose only the saved output language")


def _validate_status_page(result: ProfileViewOperationResult) -> None:
    if result.total_items != 1 or result.cursor != 0 or len(result.items) != 1 or result.next_cursor is not None:
        raise ValueError("profile status must be one complete item")
    if any(
        not isinstance(item, ProfileViewStatusItem) or item.health.active_profile != str(result.profile_id)
        for item in result.items
    ):
        raise ValueError("profile status health must match the result profile")


def _validate_successful_page(result: ProfileViewOperationResult) -> None:
    if result.refusal_code is not None or result.cursor + len(result.items) > result.total_items:
        raise ValueError("invalid profile view page")
    if result.cursor < result.total_items and not result.items:
        raise ValueError("profile view cannot claim progress without an item")
    expected_next = result.cursor + len(result.items)
    if result.next_cursor != (expected_next if expected_next < result.total_items else None):
        raise ValueError("profile view continuation does not match page items")
    _validate_page_item_kinds(result)
    if result.page_kind is ProfileViewPageKind.STATUS:
        _validate_status_page(result)


class ProfileViewOperationResult(BaseModel):
    """An encrypted page or an explicit refusal; neither claims a profile effect."""

    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID
    page_kind: ProfileViewPageKind
    outcome: Literal["page", "refused"]
    refusal_code: ProfileViewRefusalCode | None = None
    record_revision: int = Field(
        ge=1,
        description="Profile revision this page was read at. Echo it as expected_revision when asking for "
        "the next page.",
    )
    content_digest: ContentDigest = Field(
        description="Profile content digest this page was read at. Echo it as expected_content_digest when "
        "asking for the next page."
    )
    setup_state: ProfileSetupState
    schema_version: int = Field(ge=1)
    valid: bool
    cursor: NonNegativeInt
    next_cursor: NonNegativeInt | None = Field(
        default=None,
        description="Cursor of the next page, or null when this is the last one. Pass it as cursor together "
        "with expected_revision and expected_content_digest.",
    )
    total_items: NonNegativeInt
    items: tuple[ProfileViewItem, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_page(self) -> Self:
        if self.outcome == "refused":
            _validate_refused_page(self)
        else:
            _validate_successful_page(self)
        return self


class ProfileViewOperationProjection(ProfileViewOperationResult):
    """The registered result released only after PROFILE_VALUES disclosure."""


def project_profile_view_result(result: BaseModel, receipt: object, /) -> BaseModel:
    """Release a page only for its exact settled profile subject."""
    from ...core.operations import profile_operation_subject
    from ..operations.models import OperationTerminalReceipt

    if not isinstance(result, ProfileViewOperationResult) or not isinstance(receipt, OperationTerminalReceipt):
        raise TypeError("unexpected profile view result or receipt")
    if (
        receipt.identity.definition_id != PROFILE_VIEW_OPERATION_DEFINITION_ID
        or receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id))
    ):
        raise ValueError("profile view result does not match its settled subject")
    return ProfileViewOperationProjection.model_validate(result.model_dump(mode="python"))
