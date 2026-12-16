"""Build bounded, revision-pinned pages from the current encrypted profile record.

Core types: :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict
from uuid import UUID

from pydantic import ValidationError

from ...core.config import override_settings
from ...core.i18n.render import tr
from ...core.identity.digest import ContentDigest
from ...core.json_contract import Notice, NoticeSeverity, ResolvedNoticeAction
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.cnae_classification import cnae_classification_names
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.renta_codes_catalogue import ue_eea_country_codes
from ...domain.iva.establishment import catalogued_country_codes
from ...domain.user_profile.schema import ProfileFieldCodeList, ProfileSchemaDefinition
from ...domain.user_profile.setup_answers import EJERCICIO_STATED_PROFILE_PATHS, PROFILE_OUTPUT_LANGUAGE_PATH
from ...domain.user_profile.values import ProfileSetupState, UserProfileRecord
from ..modelo.export_m202_profile import PRINCIPAL_CNAE_CLASSIFICATION_PATH
from ..modelo.profile_readiness_gate import (
    modelo_work_profile_baseline_missing_paths,
    modelo_work_profile_baseline_validation_issues,
)
from ..wizard.catalogue import build_setup_flow
from ..wizard.persistence import project_answers
from ..workflow.profile_bucket_scan import read_profile_bucket_by_id
from ..workflow.profile_health import ProfileHealthStatus, assess_profile_record_health
from .commands import ProfileValidationIssue, ProfileValidationReport
from .family_question import family_question_items
from .family_rows import family_draft_item, family_row_items
from .field_help import ejercicio_statements
from .overview import ProfileFieldChoice, ProfileOverview, build_profile_overview
from .password_kdf_notice import profile_kdf_floor_notice
from .profile_operation_contracts import PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID
from .profile_record_repository import ProfileRecordRepository
from .profile_repository import CommittedProfileRepository
from .projections import record_to_path_values
from .question_view import profile_question_items
from .validation import COMPLETENESS_ISSUE_CODES, ProfileValidationService
from .view_operation import (
    PROFILE_VIEW_MAX_RESULT_BYTES,
    PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT,
    PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
    ProfileViewFactItem,
    ProfileViewFieldItem,
    ProfileViewHeadingItem,
    ProfileViewHealth,
    ProfileViewIssueItem,
    ProfileViewItem,
    ProfileViewMissingItem,
    ProfileViewNoticeAction,
    ProfileViewNoticeContextEntry,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewOperationResult,
    ProfileViewPageKind,
    ProfileViewPreconditionVerdict,
    ProfileViewRefusalCode,
    ProfileViewSectionItem,
    ProfileViewStatusFactPointer,
    ProfileViewStatusItem,
    status_fact_fits,
)

_STATUS_FACT_PATHS = frozenset({"identity.tax_id", "activities.description", "iva.regime", "tax_residence.ccaa"})

#: The notice served while nothing is missing and the setup only waits for
#: the person to declare it complete.
SETUP_READY_TO_DECLARE_NOTICE_CODE = "profile.setup.ready_to_declare"
_SETUP_READY_TO_DECLARE_LOCALE_KEY = "application.user_profile.notices.setup_ready_to_declare"
#: The door that declares it: the profile's own completion act, and the
#: registered operation an agent submits for it.
PROFILE_COMPLETE_SETUP_ACTION = ProfileViewNoticeAction(
    action_id="operator.profile.complete_setup",
    target_command_key="config.profile.complete_setup",
    operation_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
)


class ProfileViewCommon(TypedDict):
    """The fields shared by every profile view page result."""

    profile_id: UUID
    page_kind: ProfileViewPageKind
    record_revision: int
    content_digest: ContentDigest
    setup_state: ProfileSetupState
    schema_version: int
    valid: bool
    cursor: int


def _refused_page(
    common: ProfileViewCommon,
    refusal_code: ProfileViewRefusalCode,
    *,
    total_items: int = 0,
) -> ProfileViewOperationResult:
    return ProfileViewOperationResult(
        **common,
        outcome="refused",
        refusal_code=refusal_code,
        total_items=total_items,
    )


def _is_profile_view_valid(record: UserProfileRecord, report: ProfileValidationReport) -> bool:
    setup_state = record.setup_state
    require_complete = setup_state is ProfileSetupState.COMPLETE
    return not any(
        issue.severity.value == "error" and (require_complete or issue.code not in COMPLETENESS_ISSUE_CODES)
        for issue in report.issues
    )


def _build_fact_source(record: UserProfileRecord) -> tuple[ProfileViewItem, ...]:
    return tuple(
        ProfileViewFactItem(
            path=path,
            value=value,
            statements=ejercicio_statements(path, record.facts) if path in EJERCICIO_STATED_PROFILE_PATHS else (),
        )
        for path, value in sorted(record_to_path_values(record).items())
    )


def _read_issue_rows(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    report: ProfileValidationReport,
    authority: GovernedFactSource,
) -> tuple[ProfileValidationIssue, ...]:
    if request.page_kind is not ProfileViewPageKind.READINESS_ISSUES:
        return report.issues
    seen: set[tuple[str, str | None]] = set()
    distinct: list[ProfileValidationIssue] = []
    for issue in (*report.issues, *modelo_work_profile_baseline_validation_issues(record, authority=authority)):
        key = (issue.code, issue.path)
        if key not in seen:
            seen.add(key)
            distinct.append(issue)
    return tuple(distinct)


def _build_issue_source(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    report: ProfileValidationReport,
    authority: GovernedFactSource,
) -> tuple[ProfileViewItem, ...]:
    return tuple(
        ProfileViewIssueItem(
            severity=issue.severity,
            code=issue.code,
            path=issue.path,
            message=issue.message,
        )
        for issue in _read_issue_rows(request, record, report, authority=authority)
    )


def _public_status_health(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    label: str,
    authority_operation: PinnedAuthorityOperation,
) -> ProfileViewHealth | None:
    health = assess_profile_record_health(
        record,
        source="env_override",
        label=label,
        operation=authority_operation,
    )
    if health.active_profile != str(request.profile_id):
        return None
    if health.status is ProfileHealthStatus.READY:
        status = ProfileHealthStatus.READY
    elif health.status is ProfileHealthStatus.INCOMPLETE:
        status = ProfileHealthStatus.INCOMPLETE
    else:
        return None
    try:
        public_verdict = (
            None
            if health.precondition_verdict is None
            else ProfileViewPreconditionVerdict.from_verdict(health.precondition_verdict)
        )
    except (ValueError, ValidationError):
        return None
    missing = health.missing_required
    return ProfileViewHealth(
        active_profile=str(request.profile_id),
        status=status,
        missing_required=missing[:PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT],
        missing_required_count=len(missing),
        missing_required_listed_on=ProfileViewPageKind.ISSUES if missing else None,
        precondition_verdict=public_verdict,
    )


def _status_projection_is_valid(
    authority_operation: PinnedAuthorityOperation,
    values: Mapping[str, str],
    health: ProfileViewHealth,
    baseline_ready: bool,
) -> bool:
    if health.status is not ProfileHealthStatus.READY or not baseline_ready:
        return False
    try:
        project_answers(build_setup_flow(authority_operation), values)
    except ValidationError:
        return False
    return True


def _build_status_source(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    report: ProfileValidationReport,
    authority_operation: PinnedAuthorityOperation,
    common: ProfileViewCommon,
    schema: ProfileSchemaDefinition,
) -> tuple[ProfileViewItem, ...] | ProfileViewOperationResult:
    committed = read_profile_bucket_by_id(str(request.profile_id))
    if committed is None or committed.bucket_id != str(request.profile_id):
        return _refused_page(common, ProfileViewRefusalCode.PROJECTION_UNAVAILABLE)
    values = record_to_path_values(record)
    health = _public_status_health(request, record, committed.label, authority_operation)
    if health is None:
        return _refused_page(common, ProfileViewRefusalCode.PROJECTION_UNAVAILABLE)
    baseline_ready = not modelo_work_profile_baseline_missing_paths(record, authority=authority_operation)
    projection_valid = _status_projection_is_valid(authority_operation, values, health, baseline_ready)
    # Only an undeclared setup has anything to say, so only it builds the overview.
    overview = (
        _profile_overview(record, committed.label, schema, authority_operation)
        if record.setup_state is ProfileSetupState.INCOMPLETE
        else None
    )
    blocking = () if overview is None else _completion_blocking_findings(record, report, overview)
    scoped_facts = tuple(
        ProfileViewFactItem(path=path, value=values[path]) for path in sorted(_STATUS_FACT_PATHS) if path in values
    )
    status_item = ProfileViewStatusItem(
        display_name=committed.label,
        health=health,
        baseline_ready=baseline_ready,
        projection_valid=projection_valid,
        facts=tuple(fact for fact in scoped_facts if status_fact_fits(fact)),
        # A value wider than its share is never cut: the facts page serves it whole.
        facts_listed_on=tuple(
            ProfileViewStatusFactPointer(path=fact.path) for fact in scoped_facts if not status_fact_fits(fact)
        ),
        # The status item is one indivisible page item, so it names only the
        # first blocking findings and points at the page that serves them all.
        notices=(
            ()
            if overview is None
            else _completion_notice_items(record, report, overview, limit=PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT)
        ),
        blocking_count=len(blocking),
        blocking_listed_on=ProfileViewPageKind.ISSUES if blocking else None,
    )
    return (status_item,)


def _overview_notice_item(notice: Notice) -> ProfileViewNoticeItem:
    """Project one overview notice, with its success action, onto the page item."""
    action = notice.action
    return ProfileViewNoticeItem(
        severity=notice.severity,
        code=notice.code,
        message=notice.message,
        context=(
            None
            if notice.context is None
            else tuple(
                ProfileViewNoticeContextEntry(key=key, value=value) for key, value in sorted(notice.context.items())
            )
        ),
        action=(
            ProfileViewNoticeAction(
                action_id=action.action.action_id, target_command_key=action.action.target_command_key
            )
            if isinstance(action, ResolvedNoticeAction)
            else None
        ),
    )


def _overview_section_items(overview: ProfileOverview) -> tuple[ProfileViewItem, ...]:
    """Flatten each overview section into its heading item followed by its field items."""
    return tuple(
        item
        for section in overview.sections
        for item in (
            ProfileViewSectionItem(
                key=section.key,
                title=section.title,
                summary=section.summary,
                repeatable=section.repeatable,
            ),
            *(ProfileViewFieldItem(section_key=section.key, field=field) for field in section.fields),
        )
    )


def _completion_blocking_findings(
    record: UserProfileRecord,
    report: ProfileValidationReport,
    overview: ProfileOverview,
) -> tuple[ProfileValidationIssue, ...]:
    """Every finding the completion would be refused for, once no missing row already says so.

    Every error refuses the completion, a missing fact no row shows among
    them, so each is named rather than the act offered to be refused.
    """
    if record.setup_state is not ProfileSetupState.INCOMPLETE or overview.missing_required:
        return ()
    return tuple(issue for issue in report.issues if issue.severity.value == "error")


def _completion_notice_items(
    record: UserProfileRecord,
    report: ProfileValidationReport,
    overview: ProfileOverview,
    *,
    limit: int | None = None,
) -> tuple[ProfileViewNoticeItem, ...]:
    """Say what still stands between an undeclared setup and its completion.

    One answer for the page: while a required detail is missing the missing
    rows say so; otherwise every blocking finding the completion would be
    refused for is named, and with none left the completion act itself is
    offered. The readiness is the one the completion judges by, every error
    of a ``require_complete`` validation and the modelo-work baseline the
    overview already folds into its missing rows, so a page offering the act
    is never refused for a reason it did not show. ``limit`` names only the
    first blocking findings, for a reader that points at the page serving
    the rest.
    """
    if record.setup_state is not ProfileSetupState.INCOMPLETE or overview.missing_required:
        return ()
    blocking = _completion_blocking_findings(record, report, overview)
    if blocking:
        return tuple(
            ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code=issue.code, message=issue.message)
            for issue in blocking[:limit]
        )
    return (
        ProfileViewNoticeItem(
            severity=NoticeSeverity.INFO,
            code=SETUP_READY_TO_DECLARE_NOTICE_CODE,
            message=tr(_SETUP_READY_TO_DECLARE_LOCALE_KEY),
            action=PROFILE_COMPLETE_SETUP_ACTION,
        ),
    )


def _profile_overview(
    record: UserProfileRecord,
    label: str,
    schema: ProfileSchemaDefinition,
    authority_operation: PinnedAuthorityOperation,
) -> ProfileOverview:
    """The canonical overview of the record, under the pinned authority's flow and code lists."""
    from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts

    with validating_governed_facts(authority_operation):
        return build_profile_overview(
            record,
            label=label,
            schema=schema,
            flow=build_setup_flow(authority_operation),
            code_lists={
                ProfileFieldCodeList.COUNTRIES: tuple(sorted(catalogued_country_codes(operation=authority_operation))),
                ProfileFieldCodeList.EU_EEA_COUNTRIES: tuple(
                    sorted(ue_eea_country_codes(authority=authority_operation))
                ),
            },
            registry_choices={
                PRINCIPAL_CNAE_CLASSIFICATION_PATH: tuple(
                    ProfileFieldChoice(value=identifier, label=name)
                    for identifier, name in cnae_classification_names(authority=authority_operation).items()
                ),
            },
            authority=authority_operation,
        )


def _build_overview_source(
    record: UserProfileRecord,
    report: ProfileValidationReport,
    common: ProfileViewCommon,
    schema: ProfileSchemaDefinition,
    authority_operation: PinnedAuthorityOperation,
) -> tuple[ProfileViewItem, ...] | ProfileViewOperationResult:
    overview = _profile_overview(
        record, CommittedProfileRepository().load(record.profile_id).label, schema, authority_operation
    )
    notices = overview.notices
    custody_notice = profile_kdf_floor_notice(UUID(str(record.profile_id)))
    # A page item carries only a success action; a precondition action has no wire shape here.
    if any(notice.action is not None and not isinstance(notice.action, ResolvedNoticeAction) for notice in notices):
        return _refused_page(common, ProfileViewRefusalCode.PROJECTION_UNAVAILABLE)
    missing_items = tuple(ProfileViewMissingItem(path=path) for path in overview.missing_required)
    notice_items = (
        *(_overview_notice_item(notice) for notice in notices),
        *_completion_notice_items(record, report, overview),
        *(() if custody_notice is None else (custody_notice,)),
    )
    return (
        ProfileViewHeadingItem(name=overview.heading_name),
        *_overview_section_items(overview),
        *missing_items,
        *notice_items,
    )


def _build_family_source(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    authority_operation: PinnedAuthorityOperation,
    common: ProfileViewCommon,
    schema: ProfileSchemaDefinition,
) -> tuple[ProfileViewItem, ...] | ProfileViewOperationResult:
    """The stored household, or the asks of one unsaved row when the request carries a draft."""
    draft = request.household_draft
    if draft is not None:
        answers = {fact.leaf: fact.value for fact in draft.facts}
        item = (
            family_draft_item(draft.group, answers, operation=authority_operation)
            if len(answers) == len(draft.facts)
            else None
        )
        if item is None:
            return _refused_page(common, ProfileViewRefusalCode.INVALID_HOUSEHOLD_DRAFT)
        return (item,)
    values = record_to_path_values(record)
    return (
        *family_row_items(values, schema=schema, operation=authority_operation),
        *family_question_items(values, operation=authority_operation),
    )


def _build_page_source(
    request: ProfileViewOperationRequest,
    record: UserProfileRecord,
    report: ProfileValidationReport,
    authority_operation: PinnedAuthorityOperation,
    common: ProfileViewCommon,
    schema: ProfileSchemaDefinition,
) -> tuple[ProfileViewItem, ...] | ProfileViewOperationResult:
    if request.page_kind is ProfileViewPageKind.FACTS:
        return _build_fact_source(record)
    if request.page_kind is ProfileViewPageKind.PREFERENCES:
        value = record_to_path_values(record).get(PROFILE_OUTPUT_LANGUAGE_PATH)
        return () if value is None else (ProfileViewFactItem(path=PROFILE_OUTPUT_LANGUAGE_PATH, value=value),)
    if request.page_kind is ProfileViewPageKind.QUESTIONS:
        return profile_question_items(
            build_setup_flow(authority_operation), record_to_path_values(record), record.facts
        )
    if request.page_kind is ProfileViewPageKind.FAMILY_ROWS:
        return _build_family_source(request, record, authority_operation, common, schema)
    if request.page_kind in {ProfileViewPageKind.ISSUES, ProfileViewPageKind.READINESS_ISSUES}:
        return _build_issue_source(request, record, report, authority_operation)
    if request.page_kind is ProfileViewPageKind.STATUS:
        return _build_status_source(request, record, report, authority_operation, common, schema)
    return _build_overview_source(record, report, common, schema, authority_operation)


def paginate_source(
    request: ProfileViewOperationRequest,
    common: ProfileViewCommon,
    source: tuple[ProfileViewItem, ...],
) -> ProfileViewOperationResult:
    """Return one page of the profile view items, refusing a cursor past the end."""
    if request.cursor > len(source):
        # An out-of-range cursor cannot masquerade as a completed page.
        return _refused_page(common, ProfileViewRefusalCode.STALE_REVISION, total_items=len(source))
    candidates = source[request.cursor : request.cursor + request.limit]

    def page_for(count: int) -> ProfileViewOperationResult:
        candidate = candidates[:count]
        next_cursor = request.cursor + len(candidate)
        return ProfileViewOperationResult(
            **common,
            outcome="page",
            total_items=len(source),
            items=candidate,
            next_cursor=next_cursor if next_cursor < len(source) else None,
        )

    # Normal pages fit: serialize once, not each increasingly long prefix.
    # For a byte-limited page, find the largest fitting prefix in logarithmic
    # probes. Items and order, the byte ceiling and indivisible refusal remain
    # identical to the sequential collector.
    page = page_for(len(candidates))
    if len(page.model_dump_json().encode("utf-8")) <= PROFILE_VIEW_MAX_RESULT_BYTES:
        return page
    low, high = 0, len(candidates) - 1
    best: ProfileViewOperationResult | None = None
    while low < high:
        count = (low + high + 1) // 2
        page = page_for(count)
        if len(page.model_dump_json().encode("utf-8")) <= PROFILE_VIEW_MAX_RESULT_BYTES:
            low, best = count, page
        else:
            high = count - 1
    if low == 0:
        return _refused_page(common, ProfileViewRefusalCode.ITEM_TOO_LARGE, total_items=len(source))
    return best if best is not None else page_for(low)


def read_profile_view_page(
    request: ProfileViewOperationRequest,
    *,
    authority_operation: PinnedAuthorityOperation,
) -> ProfileViewOperationResult:
    """Build one bounded page from the exact current encrypted record."""
    profile_decode_context = authority_operation.profile_decode_context()
    record = ProfileRecordRepository.for_current_session(
        str(request.profile_id),
        profile_decode_context=profile_decode_context,
    ).load(str(request.profile_id))
    with override_settings(cadrumo_output_language=request.output_language):
        report = ProfileValidationService(
            schema=profile_decode_context.schema,
            authority=authority_operation,
        ).validate_record(record)
        valid = _is_profile_view_valid(record, report)
        common: ProfileViewCommon = {
            "profile_id": request.profile_id,
            "page_kind": request.page_kind,
            "record_revision": record.record_revision,
            "content_digest": record.content_digest,
            "setup_state": record.setup_state,
            "schema_version": report.schema_version,
            "valid": valid,
            "cursor": request.cursor,
        }
        if request.expected_revision is not None and (
            request.expected_revision != record.record_revision
            or request.expected_content_digest != record.content_digest
        ):
            return _refused_page(common, ProfileViewRefusalCode.STALE_REVISION)
        source = _build_page_source(
            request,
            record,
            report,
            authority_operation,
            common,
            profile_decode_context.schema,
        )
        if isinstance(source, ProfileViewOperationResult):
            return source
        return paginate_source(request, common, source)
