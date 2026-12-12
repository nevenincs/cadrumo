"""The status page's growing lists hold to their bounds at the widest entries they can carry."""

from uuid import UUID, uuid4

import pytest
from pydantic_core import to_json

from cadrumo.core.errors.severity import BaseSeverity
from cadrumo.core.json_contract import NoticeSeverity
from cadrumo.core.text_bounds import PROFILE_TEXT_MAX_LENGTH
from cadrumo.domain.user_profile.values import PROFILE_FACT_PATH_MAX_LENGTH, ProfileSetupState

from ...workflow.profile_health import ProfileHealthStatus
from ..commands import PROFILE_VALIDATION_ISSUE_CODE_MAX_LENGTH, ProfileValidationIssue
from ..view_operation import (
    PROFILE_VIEW_MAX_RESULT_BYTES,
    PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT,
    PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES,
    PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
    ProfileViewFactItem,
    ProfileViewHealth,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
    ProfileViewStatusFactPointer,
    ProfileViewStatusItem,
    status_fact_fits,
)
from ..view_reader import ProfileViewCommon, paginate_source

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: A control character, whose six-byte ``\\u0000`` escape is the widest JSON spelling of one character.
_WIDEST = "\x00"
#: A character outside the basic plane, the widest one admitted text spells in JSON: four UTF-8 bytes.
_WIDEST_ADMITTED = "\U0001f600"
#: The facts the status item scopes, each in its own share of the page.
_SCOPED_PATHS = ("activities.description", "identity.tax_id", "iva.regime", "tax_residence.ccaa")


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


def _widest_fitting_fact(path: str) -> ProfileViewFactItem:
    """The scoped fact at ``path`` whose value is the longest run of the widest character its share holds."""
    length = 0
    while status_fact_fits(ProfileViewFactItem(path=path, value=_WIDEST * (length + 1))):
        length += 1
    return ProfileViewFactItem(path=path, value=_WIDEST * length)


def _status_common(profile_id: UUID) -> ProfileViewCommon:
    return {
        "profile_id": profile_id,
        "page_kind": ProfileViewPageKind.STATUS,
        "record_revision": 1,
        "content_digest": "a" * 64,
        "setup_state": ProfileSetupState.INCOMPLETE,
        "schema_version": 1,
        "valid": False,
        "cursor": 0,
    }


def _full_status(
    profile_id: UUID,
    *,
    display_name: str,
    facts: tuple[ProfileViewFactItem, ...],
    facts_listed_on: tuple[ProfileViewStatusFactPointer, ...] = (),
) -> ProfileViewStatusItem:
    """A status whose blocking findings and missing details are both full at their widest."""
    return ProfileViewStatusItem(
        display_name=display_name,
        health=ProfileViewHealth(
            active_profile=str(profile_id),
            status=ProfileHealthStatus.INCOMPLETE,
            missing_required=("a" * PROFILE_FACT_PATH_MAX_LENGTH,) * PROFILE_VIEW_STATUS_MISSING_REQUIRED_LIMIT,
            missing_required_count=10_000,
            missing_required_listed_on=ProfileViewPageKind.ISSUES,
        ),
        baseline_ready=False,
        projection_valid=False,
        facts=facts,
        facts_listed_on=facts_listed_on,
        notices=tuple(
            ProfileViewNoticeItem(severity=NoticeSeverity.WARNING, code=finding.code, message=finding.message)
            for finding in map(_widest_finding, range(PROFILE_VIEW_STATUS_BLOCKING_NOTICE_LIMIT))
        ),
        blocking_count=10_000,
        blocking_listed_on=ProfileViewPageKind.ISSUES,
    )


def _assert_served_whole(status: ProfileViewStatusItem) -> None:
    request = ProfileViewOperationRequest(
        profile_id=UUID(status.health.active_profile), page_kind=ProfileViewPageKind.STATUS
    )
    page = paginate_source(request, _status_common(request.profile_id), (status,))
    assert page.outcome == "page", page.refusal_code
    assert page.items == (status,)
    assert len(page.model_dump_json().encode("utf-8")) <= PROFILE_VIEW_MAX_RESULT_BYTES


@pytest.mark.parametrize("display_name", [_WIDEST * 256, _WIDEST_ADMITTED * 256])
def test_a_status_with_both_lists_and_every_fact_at_their_widest_is_served_as_one_page(display_name: str) -> None:
    facts = tuple(map(_widest_fitting_fact, _SCOPED_PATHS))
    assert all(
        len(fact.model_dump_json().encode("utf-8")) > PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES - len("\\u0000")
        for fact in facts
    )
    _assert_served_whole(_full_status(uuid4(), display_name=display_name, facts=facts))


def test_the_widest_admitted_facts_are_named_on_the_facts_page_and_the_status_is_served() -> None:
    """Admitted text reaches four bytes a character, so no share of the page holds it whole."""
    widest = tuple(
        ProfileViewFactItem(path=path, value=_WIDEST_ADMITTED * PROFILE_TEXT_MAX_LENGTH) for path in _SCOPED_PATHS
    )
    assert not any(map(status_fact_fits, widest))
    assert sum(len(fact.model_dump_json().encode("utf-8")) for fact in widest) > PROFILE_VIEW_MAX_RESULT_BYTES
    pointers = tuple(ProfileViewStatusFactPointer(path=path) for path in _SCOPED_PATHS)
    assert all(pointer.listed_on is ProfileViewPageKind.FACTS for pointer in pointers)
    _assert_served_whole(_full_status(uuid4(), display_name=_WIDEST * 256, facts=(), facts_listed_on=pointers))


def test_a_status_carrying_a_fact_wider_than_its_share_is_refused_by_the_contract() -> None:
    wide = ProfileViewFactItem(path="activities.description", value="a" * PROFILE_VIEW_STATUS_FACT_MAX_JSON_BYTES)
    with pytest.raises(ValueError, match="wider than its share"):
        _full_status(uuid4(), display_name="p", facts=(wide,))
    with pytest.raises(ValueError, match="never both"):
        _full_status(
            uuid4(),
            display_name="p",
            facts=(ProfileViewFactItem(path="activities.description", value="a"),),
            facts_listed_on=(ProfileViewStatusFactPointer(path="activities.description"),),
        )


def test_a_status_with_both_lists_full_at_their_widest_is_served_as_one_page() -> None:
    profile_id = uuid4()
    request = ProfileViewOperationRequest(profile_id=profile_id, page_kind=ProfileViewPageKind.STATUS)
    common = _status_common(profile_id)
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
