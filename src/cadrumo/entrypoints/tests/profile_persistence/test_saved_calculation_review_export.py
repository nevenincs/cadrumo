"""Actual calculation-save custody and local review export with original form geometry."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from openpyxl import load_workbook
from pydantic import BaseModel, ValidationError

from ....adapters.outbound.google.artifact_admission import GoogleArtifactAdmission
from ....adapters.outbound.google.artifact_receipt_store import GoogleArtifactReceiptStore
from ....adapters.outbound.google.calc_sheets_apply import publish_review_plan
from ....adapters.outbound.google.managed_artifacts import ManagedGoogleArtifacts
from ....adapters.outbound.google.root_folder import ensure_root_folder
from ....adapters.outbound.google.tests.drive_files_server import drive_files_endpoint
from ....adapters.outbound.google.tests.review_sheets_server import review_sheets_endpoint
from ....adapters.persistence.profile.tests.modelo_export_support import isolated_backend
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.export.calculation_review_xlsx_operation import (
    CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
    CalculationReviewXlsxExecutionResult,
    CalculationReviewXlsxExecutor,
    CalculationReviewXlsxRequest,
    build_calculation_review_xlsx_definition,
    build_calculation_review_xlsx_registration,
)
from ....application.export.publication_receipt import PublicationReceipt, PublicationState
from ....application.export.review_snapshot import ReviewSnapshot
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.calculation_report import report_catalogue_text
from ....application.modelo.calculation_summary_presentation import (
    COLUMN_AMOUNT_LOCALE_KEY,
    COLUMN_CASILLA_LOCALE_KEY,
    COLUMN_CONCEPT_LOCALE_KEY,
    COLUMN_ORIGIN_LOCALE_KEY,
    COLUMN_SECTION_LOCALE_KEY,
    FACT_MODELO_LOCALE_KEY,
    FACT_PERIOD_LOCALE_KEY,
    FACT_REVISION_STATE_LOCALE_KEY,
    REVISION_STATE_LOCALE_KEYS,
)
from ....application.modelo.export_sink import ModeloExportOutputPathError
from ....application.operations.models import OperationIdentity, OperationRequest
from ....application.operations.owner import OperationExecutorContext
from ....application.operations.registry import OperationRegistry
from ....application.storage.calc_sheets.records import SheetExportPlan, SheetReviewMetadata, TabName
from ....application.storage.calc_sheets.review_labels import ReviewWorkbookLabels
from ....application.storage.calc_sheets.review_workbook import build_review_workbook
from ....application.user_profile.access_errors import ProfileAccessRefusedError
from ....core.external_constants import OutputLanguage
from ....core.hashing import content_hash_hex
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistrySnapshotError
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision import CalculationRevision
from ...calculation_review_snapshot_composition import load_calculation_review_snapshot
from ...calculation_review_xlsx_operation_composition import build_calculation_review_xlsx_ports
from .file_flow_test_support import (
    DEFAULT_130_BINDING_VALUES,
    T1,
    T2,
    Repos,
    calculation_ports_for_test,
    seed_m130_activity,
    seed_work_unit,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]
__all__ = ["isolated_backend"]

_PRINTED_BOX = re.compile(r"\d{1,4}[A-Z]?")
# A registry key a person cannot read: dotted or underscored identifiers, or "4pct" rates.
_REGISTRY_KEY = re.compile(r"[a-z]\.[a-z]|[a-z]_[a-z]|\dpct\b")


def _calculate(repos: Repos, *, income: str = "1000") -> CalculationRevision:
    units, calculations, _, _, events = repos
    unit = seed_work_unit(units)
    seed_m130_activity(unit, income=Decimal(income))
    with calculation_ports_for_test(
        bucket_id=unit.bucket_id,
        work_unit_repository=units,
        calculation_repository=calculations,
        bucket_event_repository=events,
    ) as ports:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            unit.work_unit_id,
            casilla_inputs={},
            binding_values=DEFAULT_130_BINDING_VALUES,
            ports=ports,
            clock=T1 if income == "1000" else T2,
        ).revision


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def phase(self, phase: str) -> None:
        assert phase == CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _Operands:
    value: BaseModel | None = None

    async def put(self, value: BaseModel, *, written_at: datetime) -> str:
        self.value = value
        assert written_at.tzinfo is not None
        return "d" * 64


class _Fence:
    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        yield


def _context(request: OperationRequest[BaseModel], operation: PinnedAuthorityOperation):
    events, operands = _Events(), _Operands()
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=OperationIdentity(
                operation_id="a" * 64,
                definition_id=request.definition_id,
                subject_ref=request.subject_ref,
            ),
            authority_operation=operation,
            events=events,
            operands=operands,
            cancellation=_Fence(),
        ),
    )
    return context, events, operands


def test_new_calculation_retains_original_rendering_and_exports_its_saved_form(
    repos: Repos, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = _calculate(repos)
    rendering = revision.rendering_snapshot
    assert rendering is not None
    assert rendering.registry_snapshot.snapshot_ref == revision.registry_snapshot_ref
    assert rendering.registry_digest == content_hash_hex(rendering.registry_snapshot.model_dump(mode="json"))
    with bundled_indexed_authority().operation() as operation:
        stored = repos[1].load(operation=operation).get(revision.calculation_revision_id)
        assert stored is not None and stored.rendering_snapshot is not None
        assert stored.rendering_snapshot.model_dump(mode="json") == rendering.model_dump(mode="json")

        # The staleness read asks for the snapshot the law in force selects. A
        # current template with no layout shows the saved form never renders from it.
        current_snapshot = PinnedAuthorityOperation.snapshot

        def current_template_without_layout(
            self: PinnedAuthorityOperation, *args: Any, **kwargs: Any
        ) -> RegistrySnapshot:
            selected = current_snapshot(self, *args, **kwargs)
            return selected.model_copy(update={"revision": selected.revision.model_copy(update={"form_layouts": ()})})

        monkeypatch.setattr(PinnedAuthorityOperation, "snapshot", current_template_without_layout)
        profile_id = UUID(repos[0].bucket_id)
        baseline = load_calculation_review_snapshot(
            revision.calculation_revision_id, profile_id=profile_id, operation=operation
        )
        assert baseline.saved_form is not None
        assert revision.screen_stamp is not None
        assert not [item for item in baseline.findings if item.code.endswith("calculation_screen_outdated")]
        with pytest.raises(ProfileAccessRefusedError):
            load_calculation_review_snapshot(
                revision.calculation_revision_id,
                profile_id=profile_id,
                operation=operation,
                filing_record_id="f" * 64,
            )
        assert ReviewSnapshot.model_validate_json(baseline.model_dump_json()).model_dump(
            mode="json"
        ) == baseline.model_dump(mode="json")
        payload = CalculationReviewXlsxRequest(
            profile_id=profile_id,
            calculation_revision_id=revision.calculation_revision_id,
            output_path=str(tmp_path / "borrador-130.xlsx"),
        )
        request = OperationRequest[BaseModel](
            definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile_id)),
            payload=payload,
        )
        context, events, operands = _context(request, operation)
        executor = CalculationReviewXlsxExecutor(build_calculation_review_xlsx_ports)
        asyncio.run(executor.execute(request, context))
        assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
        assert isinstance(operands.value, CalculationReviewXlsxExecutionResult)
        assert operands.value.result.snapshot_digest == baseline.snapshot_digest
        assert "Modelo 130 · " in operands.value.result.title
        assert re.search(r" · 1\.er trimestre \d{4} · Borrador", operands.value.result.title)
        assert revision.calculation_revision_id[:12] not in operands.value.result.title
        workbook = load_workbook(BytesIO(Path(payload.output_path).read_bytes()), data_only=False)
        assert TabName.FORM.value in workbook.sheetnames
        values = [cell.value for row in workbook[TabName.CALCULOS.value] for cell in row]
        assert 1000 in values
        assert not any(cell.data_type == "f" for sheet in workbook for row in sheet for cell in row)
        assert not any(finding.code == "review.saved_form_layout_unavailable" for finding in baseline.findings)
        assert 1000 in [cell.value for row in workbook[TabName.FORM.value] for cell in row]
        # The registered operation remains coherent; no provider is needed to enroll it.
        definition = build_calculation_review_xlsx_definition(build_calculation_review_xlsx_ports)
        OperationRegistry(
            definitions=(definition,), public_registrations=(build_calculation_review_xlsx_registration(definition),)
        )
        prior_bytes = Path(payload.output_path).read_bytes()
        with pytest.raises(ModeloExportOutputPathError):
            asyncio.run(executor.execute(request, context))
        assert Path(payload.output_path).read_bytes() == prior_bytes


def test_saved_form_review_reads_staleness_under_the_law_in_force_not_its_retained_snapshot(
    repos: Repos, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = _calculate(repos)
    assert revision.rendering_snapshot is not None

    def no_snapshot_selected(*args: object, **kwargs: object) -> None:
        raise RegistrySnapshotError("no revision selected")

    with bundled_indexed_authority().operation() as operation:
        monkeypatch.setattr(PinnedAuthorityOperation, "snapshot", no_snapshot_selected)
        baseline = load_calculation_review_snapshot(
            revision.calculation_revision_id, profile_id=UUID(repos[0].bucket_id), operation=operation
        )

    assert baseline.saved_form is not None
    assert [item for item in baseline.findings if item.code.endswith("calculation_screen_outdated")]


def test_new_current_calculation_does_not_replace_historical_export_values(repos: Repos) -> None:
    first = _calculate(repos)
    _calculate(repos, income="2000")
    with bundled_indexed_authority().operation() as operation:
        baseline = load_calculation_review_snapshot(
            first.calculation_revision_id, profile_id=UUID(repos[0].bucket_id), operation=operation
        )
        assert baseline.calculation_lifecycle is not None and not baseline.calculation_lifecycle.is_current_calculation
        plan = build_review_workbook(
            baseline,
            publication_id=UUID(int=1),
            exported_at=datetime(2026, 10, 7, tzinfo=UTC),
            label=ReviewWorkbookLabels(OutputLanguage.ES),
            language=OutputLanguage.ES,
            authority=operation,
        )
    form_values = [cell.value for cell in plan.value_cells if cell.address.tab is TabName.FORM]
    assert Decimal("1000") in form_values and Decimal("2000") not in form_values
    assert not plan.formula_cells


def test_real_saved_form_uses_same_native_transport_plan_and_preserves_notes(repos: Repos, tmp_path: Path) -> None:
    revision = _calculate(repos)
    profile_id = UUID(repos[0].bucket_id)
    with bundled_indexed_authority().operation() as operation:
        baseline = load_calculation_review_snapshot(
            revision.calculation_revision_id, profile_id=profile_id, operation=operation
        )
        plan = build_review_workbook(
            baseline,
            publication_id=UUID(int=123),
            exported_at=datetime(2026, 10, 7, 14, 30, tzinfo=UTC),
            label=ReviewWorkbookLabels(OutputLanguage.ES),
            language=OutputLanguage.ES,
            authority=operation,
        )
    assert baseline.saved_form is not None and not plan.formula_cells
    with (
        isolated_runtime_profile(tmp_path=tmp_path / "native-receipts", bucket_id=str(profile_id)) as profile,
        drive_files_endpoint() as drive,
        review_sheets_endpoint() as sheets,
    ):
        receipts = GoogleArtifactReceiptStore(profile.repository, profile_id=profile_id)
        root_id = ensure_root_folder(drive.service, name="Cadrumo", profile=str(profile_id), receipts=receipts)
        root = receipts.load(root_id)
        assert root is not None
        artifacts = ManagedGoogleArtifacts(
            GoogleArtifactAdmission(drive.service, profile_id=profile_id, root=root, receipts=receipts),
            receipts=receipts,
        )
        publication = PublicationReceipt(
            publication_id=plan.metadata.publication_id,
            profile_id=profile_id,
            root=root,
            snapshot_digest=baseline.snapshot_digest,
        )
        result = publish_review_plan(plan, publication=publication, artifacts=artifacts, sheets=sheets.service)
        assert result.state is PublicationState.PUBLISHED
        identifier = result.artifacts[0].artifact_id
        assert drive.created_bodies[-1]["mimeType"] == "application/vnd.google-apps.spreadsheet"
        assert drive.created_bodies[-1]["parents"] == [root_id]
        assert drive.created_bodies[-1]["name"] == plan.metadata.document_title
        assert TabName.FORM.value in sheets.tabs[identifier]
        source = next(
            cell for cell in plan.value_cells if cell.address.tab is TabName.FORM and cell.value == Decimal("1000")
        )
        assert sheets.cells[identifier][(source.address.tab.value, source.address.row, source.address.column)] == 1000
        sheets.cells[identifier][(TabName.ENTRADAS.value, 5, 2)] = "Review note"
        sheets.calls.clear()
        assert publish_review_plan(plan, publication=publication, artifacts=artifacts, sheets=sheets.service) == result
        assert not sheets.calls
        assert sheets.cells[identifier][(TabName.ENTRADAS.value, 5, 2)] == "Review note"


def _table(plan: SheetExportPlan[SheetReviewMetadata], tab: TabName) -> list[list[object]]:
    """The header and body rows of one review table, as the cells read."""
    cells = {
        (cell.address.row, cell.address.column): cell.value for cell in plan.value_cells if cell.address.tab is tab
    }
    last_row = max(row for row, _column in cells)
    last_column = max(column for _row, column in cells)
    return [[cells.get((row, column)) for column in range(1, last_column + 1)] for row in range(4, last_row + 1)]


def _saved_review_plan(repos: Repos) -> tuple[CalculationRevision, SheetExportPlan[SheetReviewMetadata]]:
    """A real saved 130 calculation and its Spanish review plan, as the export builds it."""
    revision = _calculate(repos)
    with bundled_indexed_authority().operation() as operation:
        baseline = load_calculation_review_snapshot(
            revision.calculation_revision_id, profile_id=UUID(repos[0].bucket_id), operation=operation
        )
        assert baseline.saved_form is not None
        plan = build_review_workbook(
            baseline,
            publication_id=UUID(int=9),
            exported_at=datetime(filing_year_envelope().horizon, 1, 1, tzinfo=UTC),
            label=ReviewWorkbookLabels(OutputLanguage.ES),
            language=OutputLanguage.ES,
            authority=operation,
        )
    return revision, plan


def test_saved_review_states_the_calculation_as_the_report_does(repos: Repos) -> None:
    """The guide gives the saved calculation's state in the report's words, and no second review state."""
    revision, plan = _saved_review_plan(repos)

    guide = {str(row[0]): row[1] for row in _table(plan, TabName.GUIDE)[1:]}
    state_label = report_catalogue_text(FACT_REVISION_STATE_LOCALE_KEY, OutputLanguage.ES)

    assert guide[state_label] == report_catalogue_text(REVISION_STATE_LOCALE_KEYS[revision.state], OutputLanguage.ES)
    assert "Incompleto" not in {str(value) for value in guide.values()}
    # The modelo and period read as the report reads them, never as a number and a token.
    assert str(guide[report_catalogue_text(FACT_MODELO_LOCALE_KEY, OutputLanguage.ES)]).startswith("Modelo 130 · ")
    assert re.fullmatch(
        r"\S+ trimestre \d{4}", str(guide[report_catalogue_text(FACT_PERIOD_LOCALE_KEY, OutputLanguage.ES)])
    )
    # No internal caveat about how the review copy was put together reaches the guide.
    shown = " ".join(str(value) for value in guide.values())
    for fragment in ("decimales guardados", "filas cercanas", "no se deducen"):
        assert fragment not in shown, fragment


def test_saved_review_names_boxes_as_the_calculation_report_does(repos: Repos) -> None:
    """The calculation and source tables use the report's headings, printed numbers and served labels, never keys."""
    _revision, plan = _saved_review_plan(repos)

    header, *rows = _table(plan, TabName.CALCULOS)
    # A return with no repeating rows has no row column, so no column stands empty.
    assert header[:4] == [
        report_catalogue_text(key, OutputLanguage.ES)
        for key in (
            COLUMN_SECTION_LOCALE_KEY,
            COLUMN_CASILLA_LOCALE_KEY,
            COLUMN_CONCEPT_LOCALE_KEY,
            COLUMN_AMOUNT_LOCALE_KEY,
        )
    ]
    assert header[4] == report_catalogue_text(COLUMN_ORIGIN_LOCALE_KEY, OutputLanguage.ES)
    assert rows
    printed = [row for row in rows if row[1]]
    assert printed and all(_PRINTED_BOX.fullmatch(str(row[1])) for row in printed)
    assert all(str(row[0]).strip() and str(row[2]).strip() for row in rows)
    # The printed boxes come first, in the form's own order, as the report lists them.
    assert rows[: len(printed)] == printed
    _source_header, *sources = _table(plan, TabName.PROVENANCE)
    named = [str(text) for row in sources for text in str(row[0]).split("\n")]
    words = [str(value) for row in (*rows, *sources) for value in row if isinstance(value, str)]
    assert not [text for text in words if _REGISTRY_KEY.search(text)]
    assert all(text.startswith("Casilla ") or not _REGISTRY_KEY.search(text) for text in named)


def test_original_rendering_is_identity_bound_and_legacy_revision_remains_readable(repos: Repos) -> None:
    revision = _calculate(repos)
    wire = revision.model_dump(mode="json", context={"secure_calculation_revision": True})
    changed = json.loads(json.dumps(wire))
    changed["rendering_snapshot"]["authority_generation"] = "f" * 64
    with pytest.raises(ValidationError, match=r"derived|identity"):
        CalculationRevision.model_validate_json(json.dumps(changed), context={"secure_calculation_revision": True})
    changed = json.loads(json.dumps(wire))
    changed["rendering_snapshot"]["registry_digest"] = "f" * 64
    with pytest.raises(ValidationError, match="digest"):
        CalculationRevision.model_validate_json(json.dumps(changed), context={"secure_calculation_revision": True})


def test_saved_review_speaks_plainly(repos: Repos) -> None:
    """The guide, headings and notices carry no internal capture, snapshot or package wording."""
    _revision, plan = _saved_review_plan(repos)

    shown = [
        str(cell.value)
        for cell in plan.value_cells
        if isinstance(cell.value, str)
        and cell.address.tab is not TabName.FORM
        and (cell.address.tab is TabName.GUIDE or cell.address.row <= 4)
    ]
    shown.extend(
        str(cell.value)
        for cell in plan.value_cells
        if cell.address.tab in (TabName.CALCULOS, TabName.PROVENANCE) and isinstance(cell.value, str)
    )

    for fragment in ("capturad", "instantánea", "paquete", "Hallazgo", "Fuente histórica", "registrad"):
        assert not [text for text in shown if fragment in text], fragment


def test_saved_review_workbook_writes_rates_as_percent_numbers(isolated_backend: None) -> None:
    """Every figure of a 303 review's Cálculos sheet is a number in the materialized workbook; a rate is a percentage.

    The rate cell holds the fraction and its format shows the same decimals the
    report's words write, so ``21 %`` is the number 0.21 shown as a percentage.
    """
    from ....adapters.outbound.workbook.calc_sheets_xlsx import materialize_export_plan
    from .modelo_303_export_support import build_verified_modelo_303_revision

    with bundled_indexed_authority().operation() as operation:
        _nif, bucket_id, verified, *_repositories = build_verified_modelo_303_revision(operation=operation)
        baseline = load_calculation_review_snapshot(
            verified.calculation_revision_id, profile_id=UUID(bucket_id), operation=operation
        )
        plan = build_review_workbook(
            baseline,
            publication_id=UUID(int=9),
            exported_at=datetime(filing_year_envelope().horizon, 1, 1, tzinfo=UTC),
            label=ReviewWorkbookLabels(OutputLanguage.ES),
            language=OutputLanguage.ES,
            authority=operation,
        )
    book = load_workbook(BytesIO(materialize_export_plan(plan)))
    sheet = book[TabName.CALCULOS.value]
    header = [cell.value for cell in sheet[4]]
    amount_column = header.index(report_catalogue_text(COLUMN_AMOUNT_LOCALE_KEY, OutputLanguage.ES)) + 1
    assert None not in header[: header.index(report_catalogue_text(COLUMN_ORIGIN_LOCALE_KEY, OutputLanguage.ES))]
    rows = {
        str(sheet.cell(row=row, column=2).value): sheet.cell(row=row, column=amount_column)
        for row in range(5, sheet.max_row + 1)
    }
    assert not [cell.value for cell in rows.values() if isinstance(cell.value, str)]
    # The general, reduced and super-reduced tipos the 303 design prints beside their bases (boxes 08, 05, 02).
    assert {box: (rows[box].value, rows[box].number_format) for box in ("02", "05", "08")} == {
        "02": (0.04, '[$-C0A]0"\N{NO-BREAK SPACE}"%'),
        "05": (0.1, '[$-C0A]0"\N{NO-BREAK SPACE}"%'),
        "08": (0.21, '[$-C0A]0"\N{NO-BREAK SPACE}"%'),
    }
    # A rate with decimals keeps exactly the decimals the report writes, such as 1,75 %.
    assert (rows["157"].value, rows["157"].number_format) == (0.0175, '[$-C0A]0.00"\N{NO-BREAK SPACE}"%')
    # A zero rate reads one way whatever scale it was saved with.
    zero_formats = {cell.number_format for cell in rows.values() if "%" in cell.number_format and cell.value == 0}
    assert zero_formats == {'[$-C0A]0"\N{NO-BREAK SPACE}"%'}
