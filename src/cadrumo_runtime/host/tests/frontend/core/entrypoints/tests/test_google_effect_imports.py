"""Local startup excludes Google export effects; callbacks retain their owners."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from cadrumo.adapters.outbound.storage.errors import OutboundStorageValidationError
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.google_operation import GoogleSheetsReviewPreparedPort
from cadrumo.application.export.publication_receipt import PublicationReceipt, ReadableExportAuthorization
from cadrumo.application.export.review_snapshot import ReviewSelection, ReviewSnapshot
from cadrumo.application.export.tests.review_publication_fixture import (
    EXPORTED_AT,
    PROFILE_ID,
    acceptance_authorization,
    acceptance_publication,
    acceptance_snapshot,
    completed_acceptance_receipt,
)
from cadrumo.application.operations.tests.authority_test_support import unread_authority_operation
from cadrumo.application.storage.calc_sheets.records import (
    SheetExportMetadata,
    SheetExportPlan,
    SheetGuideContent,
    SheetReviewMetadata,
)
from cadrumo.application.storage.calc_sheets.review_workbook import ReviewLabelResolver
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.entrypoints import google_export_operation_composition as export_composition
from cadrumo.entrypoints import google_review_operation_composition as review_composition

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _plan() -> SheetExportPlan:
    return SheetExportPlan(
        metadata=SheetExportMetadata(
            modelo_id="303",
            revision_id="2026",
            filing_year=2026,
            period=Period.from_year_and_code(2026, "1T"),
            engine_version="test",
            registry_sha="a" * 64,
            exported_at=EXPORTED_AT,
        ),
        guide=SheetGuideContent(title="Fixture export", paragraphs=("Synthetic forwarding fixture",)),
    )


def test_local_runtime_defers_missing_export_implementation_until_owning_callback(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[7]
    script = """
import importlib.abc
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

class MissingExportDependencies(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname in {
            'cadrumo.adapters.outbound.google.calc_sheets_apply',
            'cadrumo.adapters.outbound.google.managed_artifacts',
        } or fullname == 'googleapiclient' or fullname.startswith('googleapiclient.'):
            raise ModuleNotFoundError('fixture: export implementation unavailable', name=fullname)

import platform

# Resolve the host identity before the effects guard goes in: on Windows the first
# uname() asks WMI and, when that query fails under load, launches cmd for `ver`.
platform.uname()

def refuse_actions(event, args):
    if event in {'socket.connect', 'socket.bind', 'subprocess.Popen', 'os.system'}:
        raise AssertionError('import-only test attempted an active effect')

sys.addaudithook(refuse_actions)
sys.meta_path.insert(0, MissingExportDependencies())
import cadrumo_runtime.host.bootstrap

for name in (
    'cadrumo.adapters.outbound.google.calc_sheets_apply',
    'cadrumo.adapters.outbound.google.calc_sheets_apply_values',
    'cadrumo.adapters.outbound.google.calc_sheets_apply_formatting',
    'cadrumo.adapters.outbound.google.managed_artifacts',
):
    assert name not in sys.modules, name
assert not any(name == 'googleapiclient' or name.startswith('googleapiclient.') for name in sys.modules)

from datetime import UTC, datetime
from cadrumo.application.storage.calc_sheets.records import SheetExportMetadata, SheetExportPlan, SheetGuideContent
from cadrumo.core.period import Period
from cadrumo.entrypoints import google_export_operation_composition as export_composition

export_composition.resolve_drive_root_folder_id = lambda **kwargs: 'fixture-root'
export_composition.build_google_credentials = lambda **kwargs: object()
prepared = export_composition.build_google_sheets_export_prepare_port()('fixture-profile')
plan = SheetExportPlan(
    metadata=SheetExportMetadata(
        modelo_id='303', revision_id='2026', filing_year=2026,
        period=Period.from_year_and_code(2026, '1T'), engine_version='test', registry_sha='a' * 64,
        exported_at=datetime(2026, 10, 5, 14, tzinfo=UTC),
    ),
    guide=SheetGuideContent(title='Fixture export', paragraphs=('Synthetic dependency fixture',)),
)
try:
    prepared.preview(plan)
except ModuleNotFoundError as error:
    assert error.name == 'cadrumo.adapters.outbound.google.calc_sheets_apply'
else:
    raise AssertionError('missing export implementation was reported as success')
assert not Path(sys.argv[2]).exists()
"""
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "COMSPEC"}
    environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    environment.update(
        {
            "CADRUMO_STORAGE_ROOT": str(tmp_path / "storage"),
            "PYDANTIC_DISABLE_PLUGINS": "__all__",
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "APPDATA": str(tmp_path),
            "LOCALAPPDATA": str(tmp_path),
        }
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and repository-owned finite import-only fixture
        [sys.executable, "-I", "-B", "-c", script, str(source), str(tmp_path / "storage")],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=None,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_prepared_export_previews_through_the_current_adapter_and_normalizes_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cadrumo.adapters.outbound.google import calc_sheets_apply

    credentials = object()
    plan = _plan()
    calls: list[str] = []
    monkeypatch.setattr(export_composition, "resolve_drive_root_folder_id", lambda **kwargs: "fixture-root")
    monkeypatch.setattr(export_composition, "build_google_credentials", lambda **kwargs: credentials)

    def preview(actual_plan: SheetExportPlan, *, credentials: object, root_folder_id: str):
        assert actual_plan is plan
        assert credentials is credential_marker
        assert root_folder_id == "fixture-root"
        calls.append("preview")
        return calc_sheets_apply.CalcSheetsExportPreview(
            spreadsheet_exists=False,
            value_cells_changed=7,
            value_cells_unchanged=3,
            formula_cells_to_write=2,
        )

    credential_marker = credentials
    monkeypatch.setattr(calc_sheets_apply, "preview_export_plan", preview)
    prepared = export_composition.build_google_sheets_export_prepare_port()(str(PROFILE_ID))
    result = prepared.preview(plan)
    assert calls == ["preview"]
    assert result.dry_run is True
    assert result.root_folder_id == "fixture-root"
    assert result.value_cells_changed == 7
    assert result.value_cells_unchanged == 3
    assert result.formula_cells_to_write == 2
    assert result.value_cells_written == len(plan.value_cells)


def test_prepared_export_preserves_a_preview_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    from cadrumo.adapters.outbound.google import calc_sheets_apply

    marker = OutboundStorageValidationError("fixture refusal")
    monkeypatch.setattr(export_composition, "resolve_drive_root_folder_id", lambda **kwargs: "fixture-root")
    monkeypatch.setattr(export_composition, "build_google_credentials", lambda **kwargs: object())

    def refuse(*args: object, **kwargs: object) -> None:
        raise marker

    monkeypatch.setattr(calc_sheets_apply, "preview_export_plan", refuse)
    prepared = export_composition.build_google_sheets_export_prepare_port()(str(PROFILE_ID))
    with pytest.raises(OutboundStorageValidationError) as caught:
        prepared.preview(_plan())
    assert caught.value is marker


def test_review_publish_forwards_canonical_transport_and_custody_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    from cadrumo.adapters.outbound.google import api, calc_sheets_apply, root_folder
    from cadrumo.adapters.outbound.google.artifact_admission import GoogleArtifactAdmission
    from cadrumo.adapters.outbound.google.managed_artifacts import ManagedGoogleArtifacts

    snapshot = acceptance_snapshot()
    publication = acceptance_publication(snapshot)
    authorization = acceptance_authorization(publication)
    completed = completed_acceptance_receipt(publication)
    credentials, drive, sheets = object(), object(), object()
    repository = SecureObjectRepository.__new__(SecureObjectRepository)
    pinned = unread_authority_operation()
    calls: list[str] = []

    def handoff(action: str, *, writes: bool = False) -> None:
        raise AssertionError("forwarding should not perform a provider handoff")

    def acknowledged(action: str, *, writes: bool = False) -> None:
        raise AssertionError("forwarding should not report a provider acknowledgement")

    def commit[ResultT](save: Callable[[], ResultT], *, changed: Callable[[ResultT], bool]) -> ResultT:
        raise AssertionError("forwarding should not write receipt custody")

    def publish_plan(
        plan: SheetExportPlan[SheetReviewMetadata],
        *,
        publication: PublicationReceipt,
        artifacts: ManagedGoogleArtifacts,
        sheets: object,
    ) -> PublicationReceipt:
        assert plan.metadata.publication_id == publication.publication_id
        assert artifacts.admission.profile_id == PROFILE_ID
        assert artifacts.admission.root is publication.root
        assert artifacts.admission.drive is drive
        assert artifacts.admission.before_handoff is handoff
        assert artifacts.admission.acknowledged is acknowledged
        assert artifacts.receipts._commit is commit
        assert artifacts.receipts._repository is repository
        assert sheets is sheet_marker
        calls.append("publish_plan")
        return completed

    def publish_review(
        actual_snapshot: ReviewSnapshot,
        *,
        selection: ReviewSelection,
        publication: PublicationReceipt,
        authorization: ReadableExportAuthorization,
        prepared: GoogleSheetsReviewPreparedPort,
        exported_at: datetime,
        label: ReviewLabelResolver,
        language: OutputLanguage,
        invoice_names: Mapping[str, str],
        operation: PinnedAuthorityOperation,
    ) -> PublicationReceipt:
        assert actual_snapshot is snapshot
        assert operation is pinned
        assert language is OutputLanguage.HU
        assert selection is snapshot.selection
        assert invoice_names == {"invoice-captured": "named invoice-captured"}
        assert authorization is authorization_marker
        assert exported_at == EXPORTED_AT
        plan = SheetExportPlan[SheetReviewMetadata](
            metadata=SheetReviewMetadata(
                kind="calculation",
                snapshot_digest=snapshot.snapshot_digest,
                publication_id=publication.publication_id,
                title="Fixture review",
                exported_at=exported_at,
            ),
            guide=SheetGuideContent(title="Fixture review", paragraphs=("Synthetic forwarding fixture",)),
        )
        return prepared.execute(plan, publication)

    sheet_marker, authorization_marker = sheets, authorization
    monkeypatch.setattr(review_composition, "build_google_credentials", lambda **kwargs: credentials)
    monkeypatch.setattr(review_composition, "secure_object_repository_for_bucket", lambda profile: repository)
    monkeypatch.setattr(review_composition, "now", lambda: EXPORTED_AT)
    monkeypatch.setattr(review_composition, "output_language", lambda: "hu")
    monkeypatch.setattr(api, "drive_v3_service", lambda *args, **kwargs: drive)
    monkeypatch.setattr(api, "sheets_v4_service", lambda *args, **kwargs: sheets)
    monkeypatch.setattr(calc_sheets_apply, "publish_review_plan", publish_plan)

    def settle(admission: GoogleArtifactAdmission, *, receipts: object, name: str) -> None:
        assert admission.root is publication.root
        assert admission.drive is drive
        assert admission.before_handoff is handoff
        assert admission.acknowledged is acknowledged
        assert receipts is admission.receipts
        assert name == "Cadrumo - Ana"
        calls.append("settle")

    monkeypatch.setattr(root_folder, "settle_known_root", settle)
    monkeypatch.setattr(review_composition, "publish_google_review", publish_review)

    class _Catalogue:
        def __init__(self, *, bucket_id: str, objects: object) -> None:
            assert bucket_id == str(PROFILE_ID)
            assert objects is repository

        def load(self, *, operation: PinnedAuthorityOperation) -> object:
            return SimpleNamespace(invoices={"invoice-captured": "invoice-captured", "unlinked": "unlinked"})

    monkeypatch.setattr(review_composition, "InvoiceCatalogueRepository", _Catalogue)
    monkeypatch.setattr(review_composition, "review_invoice_name", lambda invoice: f"named {invoice}")
    ports = review_composition.build_google_review_ports(profile_id=PROFILE_ID, operation=pinned)
    result = ports.publish(
        snapshot,
        publication,
        authorization,
        root_folder_name="Cadrumo - Ana",
        commit=commit,
        before_handoff=handoff,
        acknowledged=acknowledged,
    )
    assert result is completed
    assert calls == ["settle", "publish_plan"]
