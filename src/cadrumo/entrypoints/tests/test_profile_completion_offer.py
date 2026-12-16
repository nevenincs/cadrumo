"""What the profile overview and status pages say about finishing an undeclared setup, against a real profile.

The page the desktop window reads serves either the details still missing or,
once none is, the one act that is left: declaring the setup complete. A profile
that still misses a detail is never offered that act, because the completion
would refuse it. The status page, the one a read that names no page gets,
serves the same offer, naming the registered operation that performs it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...application.user_profile.profile_operation_contracts import PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID
from ...application.user_profile.validation import COMPLETENESS_ISSUE_CODES
from ...application.user_profile.view_operation import (
    PROFILE_VIEW_MAX_RESULT_BYTES,
    PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT,
    PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES,
    PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
    ProfileViewFactItem,
    ProfileViewIssueItem,
    ProfileViewItem,
    ProfileViewMissingItem,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
    ProfileViewStatusFactPointer,
    ProfileViewStatusItem,
)
from ...application.user_profile.view_reader import (
    PROFILE_COMPLETE_SETUP_ACTION,
    SETUP_READY_TO_DECLARE_NOTICE_CODE,
    read_profile_view_page,
)
from ...core.errors.severity import BaseSeverity
from ...core.json_contract import NoticeSeverity
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ...domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from ...domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...domain.user_profile.values import UserProfileFact, UserProfileFactValue
from .profile_view_support import overview_items, registered_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


_NIF_NUMBER = 12345678


def _offers(items: tuple[ProfileViewItem, ...]) -> list[ProfileViewNoticeItem]:
    return [
        item
        for item in items
        if isinstance(item, ProfileViewNoticeItem) and item.code == SETUP_READY_TO_DECLARE_NOTICE_CODE
    ]


def _status(profile_id: UUID, operation: PinnedAuthorityOperation) -> ProfileViewStatusItem:
    """The status page a read naming no page receives."""
    request = ProfileViewOperationRequest.model_validate({"profile_id": profile_id})
    assert request.page_kind is ProfileViewPageKind.STATUS
    page = read_profile_view_page(request, authority_operation=operation)
    assert page.outcome == "page", page.refusal_code
    assert page.page_kind is ProfileViewPageKind.STATUS
    (status,) = page.items
    assert isinstance(status, ProfileViewStatusItem)
    return status


def test_a_profile_missing_a_detail_is_shown_the_detail_and_not_offered_the_completion(tmp_path: Path) -> None:
    with registered_profile(tmp_path, {}) as (profile_id, operation):
        items = overview_items(profile_id, operation)
        assert [item for item in items if isinstance(item, ProfileViewMissingItem)]
        assert _offers(items) == []
        assert _offers(_status(profile_id, operation).notices) == []


def test_a_filled_profile_is_offered_the_completion_it_then_takes_and_stops_offering(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        nif = f"{_NIF_NUMBER:08d}{runtime_nif_check_letter(_NIF_NUMBER, authority=operation)}"
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    with registered_profile(tmp_path, {**facts, "identity.tax_id": nif}) as (profile_id, operation):
        items = overview_items(profile_id, operation)
        assert not [item for item in items if isinstance(item, ProfileViewMissingItem)]
        offers = _offers(items)
        assert [offer.action for offer in offers] == [PROFILE_COMPLETE_SETUP_ACTION]
        assert offers[0].message

        # The status page serves the same offer, naming the operation an agent submits.
        assert _offers(_status(profile_id, operation).notices) == offers
        action = offers[0].action
        assert action is not None
        assert action.operation_id == PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID

        # The offer is one the completion takes; once declared, it is gone.
        with bound_test_profile_record(profile_id) as repository:
            current = repository.load(profile_id)
            repository.complete_setup(
                profile_id,
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
                authority=pinned_operation_for_tests(),
            )
        assert _offers(overview_items(profile_id, operation)) == []
        assert _status(profile_id, operation).notices == ()


#: Socio rows whose country Modelo 184 forbids under clave 1: each is one blocking finding.
_FORBIDDEN_COUNTRY_SOCIOS = 80
#: Socio rows stating only their NIF: each misses every other required socio detail.
_UNFINISHED_SOCIOS = 120


def _nif(offset: int, *, authority: GovernedFactSource) -> str:
    number = _NIF_NUMBER + offset
    return f"{number:08d}{runtime_nif_check_letter(number, authority=authority)}"


def _under_authority[T](build: Callable[[GovernedFactSource], T]) -> T:
    """Build test facts under the bundled authority, which a NIF check letter reads."""
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        return build(operation)


def _filled_facts(authority: GovernedFactSource) -> dict[str, UserProfileFactValue]:
    """Every required placeholder and a valid taxpayer NIF."""
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    return {**facts, "identity.tax_id": _nif(0, authority=authority)}


def _store_rows(profile_id: UUID, rows: dict[str, UserProfileFactValue]) -> None:
    """Store ``rows`` through the record repository, past the findings the registration door refuses.

    A stored record can hold findings a rule judges after it was written; the
    repository's fact replacement publishes the record without re-judging it.
    """
    with bound_test_profile_record(profile_id) as repository:
        current = repository.load(profile_id)
        repository.apply_fact_changes(
            profile_id,
            facts=(*current.facts, *(UserProfileFact(path=path, value=value) for path, value in rows.items())),
            expected_revision=current.record_revision,
            expected_content_digest=current.content_digest,
            event_type=BucketEventType.PROFILE_VALUES_UPDATED,
            event_payload={},
        )


def _issue_items(profile_id: UUID, operation: PinnedAuthorityOperation) -> tuple[ProfileViewIssueItem, ...]:
    """Every finding the issues page serves, read page by page."""
    items: list[ProfileViewIssueItem] = []
    cursor, pin = 0, {}
    while True:
        page = read_profile_view_page(
            ProfileViewOperationRequest.model_validate(
                {"profile_id": profile_id, "page_kind": ProfileViewPageKind.ISSUES, "cursor": cursor, **pin}
            ),
            authority_operation=operation,
        )
        assert page.outcome == "page", page.refusal_code
        items.extend(item for item in page.items if isinstance(item, ProfileViewIssueItem))
        if page.next_cursor is None:
            return tuple(items)
        cursor = page.next_cursor
        pin = {"expected_revision": page.record_revision, "expected_content_digest": page.content_digest}


def _json_bytes(status: ProfileViewStatusItem) -> int:
    return len(status.model_dump_json().encode("utf-8"))


def _forbidden_country_socios(authority: GovernedFactSource) -> dict[str, UserProfileFactValue]:
    rows: dict[str, UserProfileFactValue] = {}
    for index in range(_FORBIDDEN_COUNTRY_SOCIOS):
        row = f"attribution_entity_socios.{index}"
        rows |= {
            f"{row}.nif": _nif(index + 1, authority=authority),
            f"{row}.name": f"Socio {index}",
            f"{row}.share_pct": "1",
            f"{row}.base_imponible_assigned": "100.00",
            f"{row}.participe_clave": "1",
            f"{row}.clave": "A",
            f"{row}.country_of_residence": "FR",
        }
    return rows


def test_a_profile_with_many_blocking_findings_is_served_its_status_with_the_first_and_the_count(
    tmp_path: Path,
) -> None:
    with registered_profile(tmp_path, _under_authority(_filled_facts)) as (profile_id, operation):
        _store_rows(profile_id, _under_authority(_forbidden_country_socios))
        blocking = [issue for issue in _issue_items(profile_id, operation) if issue.severity is BaseSeverity.ERROR]
        assert len(blocking) >= _FORBIDDEN_COUNTRY_SOCIOS

        status = _status(profile_id, operation)
        assert status.blocking_count == len(blocking)
        assert status.blocking_listed_on is ProfileViewPageKind.ISSUES
        assert len(status.notices) == PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT
        assert [(notice.severity, notice.code, notice.message) for notice in status.notices] == [
            (NoticeSeverity.WARNING, issue.code, issue.message)
            for issue in blocking[:PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT]
        ]
        assert _offers(status.notices) == []

        # Naming every finding in the one status item would not fit a page.
        every_finding = tuple(
            ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code=issue.code, message=issue.message)
            for issue in blocking
        )
        assert _json_bytes(status.model_copy(update={"notices": every_finding})) > PROFILE_VIEW_MAX_RESULT_BYTES

        # The paged overview still names each one.
        codes = {issue.code for issue in blocking}
        named = [
            (item.code, item.message)
            for item in overview_items(profile_id, operation)
            if isinstance(item, ProfileViewNoticeItem) and item.code in codes
        ]
        assert named == [(issue.code, issue.message) for issue in blocking]


def test_a_profile_missing_many_details_is_served_its_status_with_the_first_and_the_count(tmp_path: Path) -> None:
    def unfinished_socios(*, authority: GovernedFactSource) -> dict[str, UserProfileFactValue]:
        return {
            f"attribution_entity_socios.{index}.nif": _nif(index + 1, authority=authority)
            for index in range(_UNFINISHED_SOCIOS)
        }

    with registered_profile(
        tmp_path,
        _under_authority(lambda authority: {**_filled_facts(authority), **unfinished_socios(authority=authority)}),
    ) as (
        profile_id,
        operation,
    ):
        missing = [
            issue.path
            for issue in _issue_items(profile_id, operation)
            if issue.code in COMPLETENESS_ISSUE_CODES and issue.path is not None
        ]
        assert len(missing) > PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT

        health = _status(profile_id, operation).health
        assert health.missing_required_count == len(missing)
        assert health.missing_required == tuple(missing[:PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT])
        assert health.missing_required_listed_on is ProfileViewPageKind.ISSUES

        # Naming every missing detail in the one status item would not fit a page.
        every_path = health.model_copy(update={"missing_required": tuple(missing)})
        assert len(every_path.model_dump_json().encode("utf-8")) > PROFILE_VIEW_MAX_RESULT_BYTES


def _fact_items(profile_id: UUID, operation: PinnedAuthorityOperation) -> tuple[ProfileViewFactItem, ...]:
    """Every fact the facts page serves, read page by page."""
    items: list[ProfileViewFactItem] = []
    cursor, pin = 0, {}
    while True:
        page = read_profile_view_page(
            ProfileViewOperationRequest.model_validate(
                {"profile_id": profile_id, "page_kind": ProfileViewPageKind.FACTS, "cursor": cursor, **pin}
            ),
            authority_operation=operation,
        )
        assert page.outcome == "page", page.refusal_code
        items.extend(item for item in page.items if isinstance(item, ProfileViewFactItem))
        if page.next_cursor is None:
            return tuple(items)
        cursor = page.next_cursor
        pin = {"expected_revision": page.record_revision, "expected_content_digest": page.content_digest}


def test_a_stored_description_too_wide_for_the_status_is_named_there_and_served_whole_on_the_facts_page(
    tmp_path: Path,
) -> None:
    # Written before the entry rule refused control characters: each escapes to six JSON bytes.
    stored = "Consultoría" + "\x00" * PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES
    with registered_profile(tmp_path, _under_authority(_filled_facts)) as (profile_id, operation):
        _store_rows(profile_id, {"activities.description": stored})

        status = _status(profile_id, operation)
        assert "activities.description" not in {fact.path for fact in status.facts}
        assert status.facts_listed_on == (ProfileViewStatusFactPointer(path="activities.description"),)
        assert status.facts_listed_on[0].listed_on is ProfileViewPageKind.FACTS
        assert "identity.tax_id" in {fact.path for fact in status.facts}

        served = {fact.path: fact.value for fact in _fact_items(profile_id, operation)}
        assert served["activities.description"] == stored
