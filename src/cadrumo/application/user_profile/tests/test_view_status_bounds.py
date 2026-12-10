"""The status page's growing lists hold to their bounds at the widest entries they can carry."""

from uuid import uuid4

import pytest
from pydantic_core import to_json

from cadrumo.core.errors.severity import BaseSeverity
from cadrumo.core.json_contract import NoticeSeverity
from cadrumo.domain.user_profile.values import PROFILE_FACT_PATH_MAX_LENGTH, ProfileSetupState

from ...workflow.profile_health import ProfileHealthStatus
from ..commands import PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH, ProfileValidationIssue
from ..view_operation import (
    PROFILE_VIEW_MAX_RESULT_BYTES,
    PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT,
    PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
    ProfileViewFactItem,
    ProfileViewHealth,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
    ProfileViewStatusItem,
)
from ..view_reader import ProfileViewCommon, paginate_source

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: A control character, whose six-byte ``\\u0000`` escape is the widest JSON spelling of one character.
_WIDEST = "\x00"


def _widest_finding(index: int) -> ProfileValidationIssue:
    """A finding whose code and message reach their caps in the widest characters; the message elides."""
    code = f"{index:02d}" + _WIDEST * (PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH - 2)
    return ProfileValidationIssue(severity=BaseSeverity.ERROR, code=code, message=_WIDEST * 10_000)


def _json_bytes(items: tuple[object, ...]) -> int:
    return len(to_json(items))


def test_the_bounds_are_at_least_one_and_fill_no_more_than_their_shares() -> None:
    assert PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT >= 1
    assert PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT >= 1
    notices = tuple(
        ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code=finding.code, message=finding.message)
        for finding in map(_widest_finding, range(PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT + 1))
    )
    assert _json_bytes(notices[:-1]) <= PROFILE_VIEW_MAX_RESULT_BYTES // 2 < _json_bytes(notices)
    paths = ("a" * PROFILE_FACT_PATH_MAX_LENGTH,) * (PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT + 1)
    assert _json_bytes(paths[:-1]) <= PROFILE_VIEW_MAX_RESULT_BYTES // 4 < _json_bytes(paths)


def test_a_status_with_both_lists_full_at_their_widest_is_served_as_one_page() -> None:
    profile_id = uuid4()
    request = ProfileViewOperationRequest(profile_id=profile_id, page_kind=ProfileViewPageKind.STATUS)
    common: ProfileViewCommon = {
        "profile_id": profile_id,
        "page_kind": request.page_kind,
        "record_revision": 1,
        "content_digest": "a" * 64,
        "setup_state": ProfileSetupState.INCOMPLETE,
        "schema_version": 1,
        "valid": False,
        "cursor": 0,
    }
    status = ProfileViewStatusItem(
        display_name="ñ" * 256,
        health=ProfileViewHealth(
            active_profile=str(profile_id),
            status=ProfileHealthStatus.INCOMPLETE,
            missing_required=("a" * PROFILE_FACT_PATH_MAX_LENGTH,) * PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
            missing_required_count=10_000,
            missing_required_listed_on=ProfileViewPageKind.ISSUES,
        ),
        baseline_ready=False,
        projection_valid=False,
        facts=(
            ProfileViewFactItem(path="activities.description", value="Actividad de consultoría " * 20),
            ProfileViewFactItem(path="identity.tax_id", value="12345678Z"),
        ),
        notices=tuple(
            ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code=finding.code, message=finding.message)
            for finding in map(_widest_finding, range(PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT))
        ),
        blocking_count=10_000,
        blocking_listed_on=ProfileViewPageKind.ISSUES,
    )
    page = paginate_source(request, common, (status,))
    assert page.outcome == "page", page.refusal_code
    assert page.items == (status,)
    assert len(page.model_dump_json().encode("utf-8")) <= PROFILE_VIEW_MAX_RESULT_BYTES


def test_a_status_naming_more_than_its_bound_is_refused_by_the_contract() -> None:
    profile_id = uuid4()
    health = ProfileViewHealth(
        active_profile=str(profile_id),
        status=ProfileHealthStatus.INCOMPLETE,
        missing_required=(),
        missing_required_count=0,
        missing_required_listed_on=None,
    )
    notice = ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code="c", message="m")
    with pytest.raises(ValueError, match="first blocking findings"):
        ProfileViewStatusItem(
            display_name="p",
            health=health,
            baseline_ready=False,
            projection_valid=False,
            facts=(),
            notices=(notice,) * (PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT + 1),
            blocking_count=PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT + 1,
            blocking_listed_on=ProfileViewPageKind.ISSUES,
        )
    with pytest.raises(ValueError, match="first missing details"):
        ProfileViewHealth(
            active_profile=str(profile_id),
            status=ProfileHealthStatus.INCOMPLETE,
            missing_required=("a.b",) * (PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT + 1),
            missing_required_count=PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT + 1,
            missing_required_listed_on=ProfileViewPageKind.ISSUES,
        )
