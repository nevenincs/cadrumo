"""Exact selection and disclosure correlation before a review can be published."""

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from ....core.config import override_settings
from ....core.errors.hierarchy import InternalInvariantError
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...modelo.value_presentation import date_words
from ...storage.calc_sheets.records import SheetExportPlan, SheetReviewMetadata, TabName
from ...storage.calc_sheets.tests.review_fixture import review_label, review_snapshot
from .. import google_operation
from ..google_operation import (
    GoogleSheetsExportActiveProfileRequiredError,
    GoogleSheetsExportSubjectMismatchError,
    prepare_google_review_plan,
    publish_google_review,
)
from ..managed_artifact_ports import ArtifactCreationReceipt, ManagedArtifactKind
from ..publication_receipt import (
    PublicationFailure,
    PublicationReceipt,
    PublicationState,
    ReadableExportAuthorization,
    ReadablePayloadCategory,
)
from ..review_snapshot import ReviewSnapshotContent, seal_review_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_EXPORTED_AT = datetime(filing_year_envelope().horizon, 10, 5, tzinfo=UTC)


def _publication(digest: str) -> PublicationReceipt:
    return PublicationReceipt(
        publication_id=UUID(int=2),
        profile_id=UUID(int=1),
        snapshot_digest=digest,
        root=ArtifactCreationReceipt(
            profile_id=UUID(int=1),
            root_folder_id="managed-root",
            artifact_id="managed-root",
            creation_id=UUID(int=3),
            kind=ManagedArtifactKind.ROOT,
        ),
    )


def _authorization(publication: PublicationReceipt) -> ReadableExportAuthorization:
    return ReadableExportAuthorization(
        profile_id=publication.profile_id,
        publication_id=publication.publication_id,
        root_folder_id=publication.root.artifact_id,
        snapshot_digest=publication.snapshot_digest,
        payload_categories=(ReadablePayloadCategory.CALCULATION, ReadablePayloadCategory.LEDGER),
        disclosure_digest="e" * 64,
    )


@pytest.fixture(autouse=True)
def active_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google_operation, "require_active_bucket_id", lambda: str(UUID(int=1)))
    monkeypatch.setattr(
        google_operation, "resolve_active_capability", lambda *_args, **_kwargs: SimpleNamespace(enabled=True)
    )


def test_preparation_binds_sealed_baseline_and_publication(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    plan = prepare_google_review_plan(
        snapshot,
        selection=snapshot.selection,
        publication=receipt,
        authorization=_authorization(receipt),
        exported_at=_EXPORTED_AT,
        label=review_label,
        language=OutputLanguage.ES,
        invoice_names={},
        operation=operation,
    )
    assert plan.metadata.snapshot_digest == snapshot.snapshot_digest
    assert plan.metadata.publication_id == receipt.publication_id


def test_stale_saved_revision_is_refused(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    other = review_snapshot(amount="99.75")
    receipt = _publication(other.snapshot_digest)
    with pytest.raises(GoogleSheetsExportSubjectMismatchError):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_exact_active_profile_is_required(monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    monkeypatch.setattr(google_operation, "require_active_bucket_id", lambda: str(UUID(int=9)))
    with pytest.raises(GoogleSheetsExportActiveProfileRequiredError):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_uncertain_create_is_not_reprepared_for_population(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest).advance(
        PublicationState.UNCERTAIN, failure=PublicationFailure.CREATE_UNKNOWN
    )
    with pytest.raises(GoogleSheetsExportSubjectMismatchError, match="reconciliation"):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_ledger_disclosure_is_required_for_supporting_rows(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    authorization = ReadableExportAuthorization.model_validate(
        {**_authorization(receipt).model_dump(), "payload_categories": (ReadablePayloadCategory.CALCULATION,)}
    )
    with pytest.raises(GoogleSheetsExportSubjectMismatchError, match="disclosure"):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=authorization,
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_published_copy_cannot_be_reprepared_for_overwrite(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    child = ArtifactCreationReceipt(
        profile_id=receipt.profile_id,
        root_folder_id=receipt.root.artifact_id,
        artifact_id="review-sheet",
        parent_id=receipt.root.artifact_id,
        creation_id=UUID(int=4),
        publication_id=receipt.publication_id,
        kind=ManagedArtifactKind.REVIEW_SHEET,
    )
    receipt = receipt.advance(PublicationState.REMOTE_CREATED, artifacts=(child,))
    for state in (PublicationState.POPULATED, PublicationState.VERIFIED, PublicationState.PUBLISHED):
        receipt = receipt.advance(state)
    with pytest.raises(GoogleSheetsExportSubjectMismatchError, match="reconciliation"):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_wrong_root_disclosure_is_refused(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    authorization = ReadableExportAuthorization.model_validate(
        {**_authorization(receipt).model_dump(), "root_folder_id": "other-root"}
    )
    with pytest.raises(GoogleSheetsExportSubjectMismatchError):
        prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=authorization,
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


class _ReceiptPort:
    """Unit-test boundary: receipt validation is tested independently of Google."""

    def __init__(self, result: PublicationReceipt) -> None:
        self.result = result
        self.calls = 0

    def execute(
        self, plan: SheetExportPlan[SheetReviewMetadata], publication: PublicationReceipt
    ) -> PublicationReceipt:
        self.calls += 1
        assert plan.metadata.publication_id == publication.publication_id
        return self.result


def test_partial_transport_outcome_is_retained_as_partial(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    uncertain = receipt.advance(PublicationState.UNCERTAIN, failure=PublicationFailure.CREATE_UNKNOWN)
    port = _ReceiptPort(uncertain)
    result = publish_google_review(
        snapshot,
        selection=snapshot.selection,
        publication=receipt,
        authorization=_authorization(receipt),
        prepared=port,
        exported_at=_EXPORTED_AT,
        label=review_label,
        language=OutputLanguage.ES,
        invoice_names={},
        operation=operation,
    )
    assert result == uncertain
    assert port.calls == 1


def test_unrelated_transport_receipt_cannot_be_settled_as_this_export(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    port = _ReceiptPort(_publication("f" * 64))
    with pytest.raises(InternalInvariantError, match="unrelated"):
        publish_google_review(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            prepared=port,
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_allocated_id_alone_is_not_a_completed_publication(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    child = ArtifactCreationReceipt(
        profile_id=receipt.profile_id,
        root_folder_id=receipt.root.artifact_id,
        artifact_id="empty-sheet",
        parent_id=receipt.root.artifact_id,
        creation_id=UUID(int=4),
        publication_id=receipt.publication_id,
        kind=ManagedArtifactKind.REVIEW_SHEET,
    )
    port = _ReceiptPort(receipt.advance(PublicationState.REMOTE_CREATED, artifacts=(child,)))
    with pytest.raises(InternalInvariantError, match="unfinished"):
        publish_google_review(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            prepared=port,
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )


def test_prepared_label_cannot_hide_existing_artifact_effects(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    child = ArtifactCreationReceipt(
        profile_id=receipt.profile_id,
        root_folder_id=receipt.root.artifact_id,
        artifact_id="already-created-sheet",
        parent_id=receipt.root.artifact_id,
        creation_id=UUID(int=4),
        publication_id=receipt.publication_id,
        kind=ManagedArtifactKind.REVIEW_SHEET,
    )
    receipt = PublicationReceipt.model_validate({**receipt.model_dump(), "artifacts": (child,)})
    port = _ReceiptPort(receipt)
    with pytest.raises(GoogleSheetsExportSubjectMismatchError, match="reconciliation"):
        publish_google_review(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            prepared=port,
            exported_at=_EXPORTED_AT,
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )
    assert port.calls == 0


def test_a_linked_invoice_reaches_the_google_review_by_its_name(operation: PinnedAuthorityOperation) -> None:
    snapshot = review_snapshot()
    original = snapshot.ledger_rows[0]
    ledger = type(original).model_validate({**original.model_dump(), "invoice_id": "invoice-1"})
    sealed = seal_review_snapshot(
        ReviewSnapshotContent.model_validate(
            {**snapshot.model_dump(exclude={"snapshot_digest"}), "ledger_rows": (ledger,)}
        )
    )
    receipt = _publication(sealed.snapshot_digest)
    name = "F-12 · Proveedora SL"
    plan = prepare_google_review_plan(
        sealed,
        selection=sealed.selection,
        publication=receipt,
        authorization=_authorization(receipt),
        exported_at=_EXPORTED_AT,
        label=review_label,
        language=OutputLanguage.ES,
        invoice_names={"invoice-1": name},
        operation=operation,
    )
    detail = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.DETALLE]
    assert name in detail
    assert "invoice-1" not in detail


def test_the_google_review_title_says_the_copy_date_and_time_in_words_without_an_identifier(
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = review_snapshot()
    receipt = _publication(snapshot.snapshot_digest)
    with override_settings(cadrumo_output_language="es"):
        plan = prepare_google_review_plan(
            snapshot,
            selection=snapshot.selection,
            publication=receipt,
            authorization=_authorization(receipt),
            exported_at=_EXPORTED_AT.replace(hour=12),
            label=review_label,
            language=OutputLanguage.ES,
            invoice_names={},
            operation=operation,
        )
        title = plan.metadata.document_title
        local = plan.metadata.exported_at.astimezone(ZoneInfo("Europe/Madrid"))
        copied = f"{date_words(local.date(), OutputLanguage.ES)}, {local:%H:%M} (hora peninsular)"

    # Two copies published on one day differ by their time of day.
    assert title == f"{plan.metadata.title} · {copied}"
    assert receipt.publication_id.hex[:8] not in title
    assert "UTC" not in title
    assert not re.search(r"\b[0-9a-f]{8,}\b", title)
