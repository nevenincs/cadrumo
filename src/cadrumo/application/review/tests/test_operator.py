"""Tests for operator-facing review queue projections."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ....core.config import Settings, override_settings
from ....core.errors.error_codes import get_registered_error_code, resolve_error_message
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.tests.payment_matching_support import build_movement
from ....domain.transactions.models import TransactionCatalogue
from .. import operator as operator_module
from ..aggregator import ReviewQueue
from ..enums import ReviewSeverity, ReviewState
from ..errors import ReviewItemNotFoundError, UnknownReviewKindError
from ..models import FindingReviewItem
from ..operator import (
    ACCEPTED_KINDS,
    ReviewQueueRow,
    project_review_item,
    project_review_queue,
    resolve_internal_kinds,
    row_matches,
    to_row,
)
from .draft_review_test_support import draft_review_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "70707070-7070-4070-8070-707070707070"


def test_unknown_review_kind_error_omits_raw_operator_value() -> None:
    sensitive_kind = "client-tax-id-12345678Z-private-note"

    with pytest.raises(UnknownReviewKindError) as exc_info:
        resolve_internal_kinds([sensitive_kind])

    assert exc_info.value.translated_message == "review.operator.errors.unknown_kind"
    assert get_registered_error_code(exc_info.value).code == "REFUSED_REVIEW_UNKNOWN_KIND"
    assert sensitive_kind not in str(exc_info.value)
    assert sensitive_kind not in repr(exc_info.value.context)
    assert exc_info.value.context is not None
    # The accepted set rides on the context as a pre-joined string so the i18n
    # interpolation renders it without a Python repr; the rendered refusal then
    # names every accepted token (CLI-instructive-gate mandate).
    accepted_kinds = exc_info.value.context["accepted_kinds"]
    assert isinstance(accepted_kinds, str)
    assert accepted_kinds == ", ".join(ACCEPTED_KINDS)
    for accepted in ACCEPTED_KINDS:
        assert accepted in accepted_kinds
    rendered = resolve_error_message(exc_info.value)
    for accepted in ACCEPTED_KINDS:
        assert accepted in rendered


def test_review_queue_row_rejects_blank_legal_refs() -> None:
    """Review rows keep finding grounding on the typed registry legal-ref contract."""

    with pytest.raises(ValidationError, match="legal_refs"):
        ReviewQueueRow(
            item_id="review-001",
            kind="modelo_finding",
            affected_object_id="draft-abc",
            bucket_id="b" * 32,
            modelo="303",
            period=None,
            severity=ReviewSeverity.HIGH,
            state=ReviewState.PENDING,
            blocking=True,
            current_owner_surface="app modelo",
            canonical_next_command="aeat app modelo work verify draft-abc",
            since=datetime(2026, 4, 20, 12, 0, tzinfo=UTC),
            summary="modelo 303 finding",
            legal_refs=(" ",),
        )


def test_project_review_item_not_found_error_omits_raw_item_id(
    operation: PinnedAuthorityOperation,
) -> None:
    sensitive_item_id = "review-client-tax-id-12345678Z-private-note"

    bucket_id = "23232323-2323-4232-8232-232323232323"
    with override_settings(cadrumo_active_profile=bucket_id), pytest.raises(ReviewItemNotFoundError) as exc_info:
        project_review_item(
            sensitive_item_id,
            bucket_id=bucket_id,
            operation=operation,
            settings=Settings(),
            ports=draft_review_ports(),
        )

    assert exc_info.value.translated_message == "review.operator.errors.item_not_found"
    assert get_registered_error_code(exc_info.value).code == "REFUSED_REVIEW_ITEM_NOT_FOUND"
    assert exc_info.value.context is None
    assert sensitive_item_id not in str(exc_info.value)


def _finding_item() -> FindingReviewItem:
    return FindingReviewItem(
        item_id="finding-1",
        modelo="303",
        severity=ReviewSeverity.HIGH,
        summary=tr("review.operator.tests.finding_summary"),
        drill_command="aeat app modelo verify",
        since=datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
        source=None,
        draft_id="draft-1",
        draft_path="db://filing/drafts/draft-1",
    )


def test_finding_row_carries_the_advertised_token_on_both_filter_axes() -> None:
    """``modelo_finding`` is advertised for --kind and --source-kind, so both must match.

    ``_row_matches`` requires a non-None ``source_kind`` for a source filter.
    Emitting the finding row with ``source_kind=None`` therefore made the same
    advertised token select the row as ``--kind`` and silently drop it as
    ``--source-kind`` -- no refusal, no diagnostic, one fewer finding.
    """
    row = to_row(_finding_item(), state=ReviewState.PENDING, bucket_id=_BUCKET_ID)

    assert row.kind == "modelo_finding"
    assert row.source_kind == "modelo_finding"
    assert row_matches(row, frozenset({"modelo_finding"}), frozenset()) is True
    assert row_matches(row, frozenset(), frozenset({"modelo_finding"})) is True
    assert row_matches(row, frozenset({"modelo_finding"}), frozenset({"modelo_finding"})) is True


def test_finding_row_still_refuses_a_foreign_source_filter() -> None:
    """The parity fix must not make the row match every source filter."""
    row = to_row(_finding_item(), state=ReviewState.PENDING, bucket_id=_BUCKET_ID)

    assert row_matches(row, frozenset(), frozenset({"ledger_transaction"})) is False


def test_every_advertised_kind_is_selectable_on_both_axes() -> None:
    """No advertised token may select on one filter axis and not the other.

    Locks the class of defect rather than the one branch: a future row type
    that advertises a kind but leaves ``source_kind`` unset fails here.
    """
    row = to_row(_finding_item(), state=ReviewState.PENDING, bucket_id=_BUCKET_ID)
    assert row.kind in ACCEPTED_KINDS
    assert row.source_kind is not None
    assert row.source_kind == row.kind


def _row_fields(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "item_id": "finding-1",
        "kind": "modelo_finding",
        "source_kind": "modelo_finding",
        "affected_object_id": "draft-1",
        "bucket_id": _BUCKET_ID,
        "severity": ReviewSeverity.HIGH,
        "state": ReviewState.PENDING,
        "blocking": True,
        "current_owner_surface": "app modelo",
        "canonical_next_command": "aeat app modelo verify",
        "since": datetime(2026, 4, 6, 12, 0, tzinfo=UTC),
        "summary": "s",
    }
    base.update(overrides)
    return base


def test_queue_row_accepts_a_utc_aware_instant() -> None:
    row = ReviewQueueRow.model_validate(_row_fields())

    assert row.since.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "instant",
    [
        datetime(2026, 4, 6, 12, 0),
        datetime(2026, 4, 6, 12, 0, tzinfo=timezone(timedelta(hours=1))),
    ],
    ids=["naive", "offset-plus-one"],
)
def test_queue_row_refuses_a_naive_or_non_utc_instant(instant: datetime) -> None:
    """The projection must not re-admit what the canonical review item refuses.

    ``ReviewItem.since`` validates UTC-awareness; the operator row redeclared
    it as a bare ``datetime``, so a naive or ``+01:00`` instant entered the
    projection and cross-source sorting stopped being deterministic.
    """
    with pytest.raises(ValidationError):
        ReviewQueueRow.model_validate(_row_fields(since=instant))


def test_the_queue_renders_each_summary_key_once_and_serves_the_rows_each_item_renders_alone(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket_id = "45454545-4545-4545-8545-454545454545"
    movements = tuple(build_movement(f"pending-{index}", amount=f"{10 + index}.00") for index in range(5))
    ports = draft_review_ports(transactions=TransactionCatalogue.from_transactions(movements, authority=operation))
    settings = Settings()
    rendered_keys: list[str] = []

    def counted(key: str) -> str:
        rendered_keys.append(key)
        return tr(key)

    with override_settings(cadrumo_active_profile=bucket_id):
        items = ReviewQueue.collect(settings, bucket_id=bucket_id, ports=ports, operation=operation)
        # Each row rendered on its own, before the render is counted, is the expected result.
        expected = tuple(to_row(item, state=ReviewState.PENDING, bucket_id=bucket_id) for item in items)
        monkeypatch.setattr(operator_module, "tr", counted)
        report = project_review_queue(bucket_id=bucket_id, operation=operation, settings=settings, ports=ports)

    assert len(items) == len(movements)
    assert report.rows == expected
    assert sorted(rendered_keys) == sorted({item.summary for item in items})
    assert len(rendered_keys) < len(items)
