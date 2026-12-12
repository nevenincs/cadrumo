"""Registered-executor conformance scenarios for the modelo spreadsheet family."""

from __future__ import annotations

import hashlib
import io
import zipfile

from openpyxl import load_workbook

from ...adapters.outbound.google import session_store
from ...application.modelo.modelo_spreadsheet_operation_contracts import (
    MODELO_SPREADSHEET_EXPORT_OPERATION_DEFINITION_ID,
    ModeloSpreadsheetExportOutcome,
    ModeloSpreadsheetExportRequest,
)
from ...application.modelo.modelo_spreadsheet_operation_projections import ModeloSpreadsheetExportProjection
from ...application.operations.public_period import PublicPeriod
from ...application.storage.calc_sheets.records import TabName
from ...application.workflow.persistence import workflow_state_repository
from ...core.hashing import sha256_hex
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .conformance_family_contract import (
    ConformanceFamily,
    ConformanceFamilyContext,
    ConformanceOutcome,
    ConformancePreparation,
    RegisteredExecutorConformanceCase,
)

_MODELO = "303"
_PERIOD = PublicPeriod(filing_year=2025, code="1T")
_LOCAL_WORKBOOK_TABS = ("Entradas", "Cálculos", "Procedencia", "Tarifas", "Detalle", "Evidencia", "Guía")


def _prepare_export(context: ConformanceFamilyContext) -> ConformancePreparation:
    profile_id = context.profile_id
    output = (context.input_root / "modelo-303-2025-1T.xlsx").resolve()
    revision = context.operation.snapshot(_MODELO, filing_year=_PERIOD.filing_year, period=_PERIOD.code).revision.id

    def verify(outcome: ConformanceOutcome) -> None:
        result = outcome.resolve_result(ModeloSpreadsheetExportOutcome)
        assert result.result is not None
        landed = output.read_bytes()
        with zipfile.ZipFile(output) as workbook:
            assert workbook.testzip() is None
        assert result.result.casilla_count > 0
        assert result == ModeloSpreadsheetExportOutcome(
            profile_id=profile_id,
            modelo=_MODELO,
            revision=revision,
            period=_PERIOD,
            outcome="succeeded",
            result=ModeloSpreadsheetExportProjection(
                profile_id=profile_id,
                modelo=_MODELO,
                revision=revision,
                period=_PERIOD,
                output_path=str(output),
                byte_size=len(landed),
                sha256=sha256_hex(landed),
                tab_names=_LOCAL_WORKBOOK_TABS,
                casilla_count=result.result.casilla_count,
                prefill_relations=False,
            ),
        )

    return ConformancePreparation(
        subject_ref=profile_operation_subject(str(profile_id)),
        request=ModeloSpreadsheetExportRequest(
            profile_id=profile_id, modelo=_MODELO, period=_PERIOD, output_path=str(output)
        ),
        verify=verify,
    )


def _prepare(context: ConformanceFamilyContext) -> ConformancePreparation:
    if context.definition.definition_id != MODELO_SPREADSHEET_EXPORT_OPERATION_DEFINITION_ID:
        raise AssertionError(f"no local spreadsheet conformance scenario for {context.definition.definition_id}")
    return _prepare_export(context)


MODELO_SPREADSHEET_CONFORMANCE_FAMILY = ConformanceFamily(
    cases=(
        RegisteredExecutorConformanceCase(
            MODELO_SPREADSHEET_EXPORT_OPERATION_DEFINITION_ID,
            OperationTerminalCondition.SUCCEEDED,
            OperationEffect.UPDATED,
            (MODELO_SPREADSHEET_EXPORT_OPERATION_DEFINITION_ID,),
        ),
    ),
    prepare=_prepare,
)
_RETAINED_MODELO_REPORTS_PERIOD = PublicPeriod(filing_year=2025, code="1T")


def _retained_modelo_reports_prepare_spreadsheet(context: ConformanceFamilyContext) -> ConformancePreparation:
    profile = str(context.profile_id)
    assert session_store.load_token(profile) is None
    assert session_store.load_drive_config(profile) is None
    output = context.input_root / "modelo-130.xlsx"
    request = ModeloSpreadsheetExportRequest(
        profile_id=context.profile_id, modelo="130", period=_RETAINED_MODELO_REPORTS_PERIOD, output_path=str(output)
    )
    before_drive = session_store.load_drive_config(profile)
    workflow = workflow_state_repository()
    seed_workflow = workflow.load()
    workflow.save(seed_workflow)
    before_workflow = workflow.load()
    assert before_workflow.model_copy(update={"updated_at": seed_workflow.updated_at}) == seed_workflow
    assert before_workflow.updated_at >= seed_workflow.updated_at
    snapshot = context.operation.snapshot("130", filing_year=2025, period="1T")

    def verify(outcome: ConformanceOutcome) -> None:
        assert session_store.load_token(profile) is None
        assert session_store.load_drive_config(profile) == before_drive
        assert workflow_state_repository().load() == before_workflow
        settled = outcome.resolve_result(ModeloSpreadsheetExportOutcome)
        assert settled.outcome == "succeeded"
        assert settled.refusal is None
        projection = settled.result
        assert projection is not None
        payload = output.read_bytes()
        assert projection.profile_id == context.profile_id
        assert projection.modelo == "130"
        assert projection.revision == snapshot.revision.id
        assert projection.period == _RETAINED_MODELO_REPORTS_PERIOD
        assert projection.output_path == str(output)
        assert projection.byte_size == len(payload)
        assert projection.sha256 == hashlib.sha256(payload).hexdigest()
        assert projection.prefill_relations is False
        assert projection.casilla_count > 0
        workbook = load_workbook(io.BytesIO(payload), read_only=True, data_only=False)
        try:
            assert tuple(workbook.sheetnames) == _LOCAL_WORKBOOK_TABS
            assert projection.tab_names == tuple(workbook.sheetnames)
            assert any(cell.data_type == "f" for row in workbook[TabName.CALCULOS.value] for cell in row)
            guide_values = {
                str(cell.value) for row in workbook[TabName.GUIDE.value] for cell in row if cell.value is not None
            }
            # The guide is written for a person: it names the modelo and its
            # period in words and carries no registry revision identifier.
            period = _RETAINED_MODELO_REPORTS_PERIOD
            assert f"Modelo 130 · {period.filing_year} · {period.code}" in guide_values
            assert not any(str(snapshot.revision.id) in value for value in guide_values)
            assert workbook[TabName.PROVENANCE.value].max_row > 1
        finally:
            workbook.close()

    return ConformancePreparation(subject_ref=profile_operation_subject(profile), request=request, verify=verify)


MODELO_REPORTS_MATERIAL_CONFORMANCE_FAMILY = ConformanceFamily(
    cases=(
        RegisteredExecutorConformanceCase(
            "modelo.spreadsheet.export",
            OperationTerminalCondition.SUCCEEDED,
            OperationEffect.UPDATED,
            ("modelo.spreadsheet.export",),
        ),
    ),
    prepare=_retained_modelo_reports_prepare_spreadsheet,
)
