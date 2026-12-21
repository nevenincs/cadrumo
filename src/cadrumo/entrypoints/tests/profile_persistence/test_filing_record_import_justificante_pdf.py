"""A filed return brought as its justificante PDF is recorded and its receipt held, over real encrypted storage.

The production ``modelo.filing_record.import`` executor reads a synthetic
justificante of the fixture corpus by ``source_path`` in an isolated profile
whose declared NIF is the one the receipt prints. Afterwards the stored filing
record names the receipt's CSV, modelo and period, and the held receipt keeps
the exact bytes' digest under that CSV. Every value is synthetic.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.justificante_capture_snapshots import justificante_capture_snapshot_repository
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.application.calculations.observations_repository import ObservationSourceKind
from cadrumo.application.live.justificante import derive_justificante_capture_snapshot_id
from cadrumo.application.modelo.filing_record_import_contracts import (
    MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
    ModeloFilingRecordImportOperationReport,
    ModeloFilingRecordImportRequest,
)
from cadrumo.application.modelo.filing_record_import_operation import ModeloFilingRecordImportExecutor
from cadrumo.application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from cadrumo.application.modelo.reconciliation_parsing import reconciliation_evidence_parser
from cadrumo.application.operations.models import OperationIdentity, OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.core.hashing import content_hash_hex, sha256_hex
from cadrumo.core.operations import OperationEffect, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.justificante.schema import Justificante
from cadrumo.domain.modelos.filing_record import AeatConfirmationState, ExternalEvidenceKind
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.adapter_composition_ports import build_attachment_store
from cadrumo.entrypoints.justificante_composition import build_held_justificante_custody
from cadrumo.tests.inventory import FIXTURES_DIR

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_RECEIPTS = FIXTURES_DIR / "justificantes"


@dataclass(slots=True)
class _Events:
    phases: list[str] = field(default_factory=list)
    effects: list[OperationEffect] = field(default_factory=list)

    async def phase(self, phase_code: str) -> None:
        self.phases.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _CommitSection:
    """The supervisor's irreversible section, which this direct executor run never cancels."""

    def irreversible_section(self) -> _CommitSection:
        return self

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


@dataclass(slots=True)
class _Operands:
    results: list[BaseModel] = field(default_factory=list)

    async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
        del written_at
        self.results.append(operand)
        return content_hash_hex({"operand": len(self.results)})


@dataclass(frozen=True, slots=True)
class _Context:
    identity: OperationIdentity
    authority_operation: object
    events: _Events = field(default_factory=_Events)
    cancellation: _CommitSection = field(default_factory=_CommitSection)
    operands: _Operands = field(default_factory=_Operands)


def _receipt(modelo: str, ejercicio: int, period_code: str) -> Path:
    path = _RECEIPTS / modelo / f"{ejercicio}-{period_code}.pdf"
    assert path.is_file(), path
    return path


def _brought_file(receipt: Path, tmp_path: Path) -> Path:
    """The taxpayer's copy of the receipt, somewhere on their disk."""
    brought = tmp_path / "brought" / f"justificante-{receipt.parent.name}-{receipt.name}"
    brought.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(receipt, brought)
    return brought


def _import(
    work: SeededOperatorWork,
    source: Path,
    *,
    csv: str,
    m303_answers: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None = None,
) -> tuple[_Context, ModeloFilingRecordImportOperationReport]:
    profile_id = UUID(work.work_unit.bucket_id)
    subject_ref = profile_operation_subject(str(profile_id))
    request = OperationRequest(
        definition_id=MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=subject_ref,
        payload=ModeloFilingRecordImportRequest(
            profile_id=profile_id,
            work_unit_id=work.work_unit_id,
            evidence_kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
            evidence_reference_id=csv,
            actor="operator:test",
            source_path=str(source),
            ordinary_m303_filing_evidence=m303_answers,
        ),
    )
    context = _Context(
        identity=OperationIdentity(
            operation_id=content_hash_hex({"import": work.work_unit_id}),
            definition_id=MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
            subject_ref=subject_ref,
        ),
        authority_operation=work.operation,
    )
    executor = ModeloFilingRecordImportExecutor(
        lambda **_: work.ports,
        justificante_custody_factory=build_held_justificante_custody,
        attachment_store_factory=build_attachment_store,
    )
    asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
    (report,) = context.operands.results
    assert isinstance(report, ModeloFilingRecordImportOperationReport)
    return context, report


def _assert_recorded_and_held(work: SeededOperatorWork, receipt: Path, printed: Justificante) -> None:
    pdf_bytes = receipt.read_bytes()
    bucket_id = work.work_unit.bucket_id
    objects = secure_object_repository_for_bucket(bucket_id)

    records = [
        record
        for record in work.ports.filing_repository.load(operation=work.operation).records.values()
        if record.work_unit_id == work.work_unit_id
    ]
    assert len(records) == 1, records
    (record,) = records
    assert str(record.modelo) == printed.modelo == str(work.work_unit.modelo)
    assert record.filing_year == printed.period.filing_year == work.work_unit.filing_year
    assert record.period == printed.period == work.work_unit.period
    assert record.confirmation is AeatConfirmationState.CONFIRMADA
    assert record.external_evidence is not None
    assert record.external_evidence.kind is ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF
    assert record.external_evidence.reference_id == printed.csv

    held = JustificanteRepository(bucket_id=bucket_id, objects=objects).load(printed.csv)
    assert held is not None
    assert held.csv == printed.csv
    assert held.modelo == printed.modelo
    assert held.period == printed.period
    assert held.tax_id == printed.tax_id
    assert held.source_pdf_sha256 == sha256_hex(pdf_bytes)

    snapshot = justificante_capture_snapshot_repository(bucket_id, objects=objects).load(
        derive_justificante_capture_snapshot_id(
            modelo=printed.modelo,
            filing_year=printed.period.filing_year,
            period=printed.period,
            pdf_sha256=printed.source_pdf_sha256,
            source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
        )
    )
    assert snapshot.csv == printed.csv
    assert snapshot.pdf_sha256 == sha256_hex(pdf_bytes)
    assert snapshot.source_kind is ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE


@pytest.mark.parametrize(
    ("modelo", "ejercicio", "period_code", "m303_answers"),
    [
        pytest.param("130", _HORIZON - 2, "1T", None, id="130"),
        # A receipt states no joint-return answer, so the filer's own answer comes with the request.
        pytest.param(
            "303",
            _HORIZON - 2,
            "1T",
            ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False),
            id="303",
        ),
    ],
)
def test_a_justificante_pdf_on_disk_is_recorded_and_its_receipt_held(
    tmp_path: Path,
    modelo: str,
    ejercicio: int,
    period_code: str,
    m303_answers: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None,
) -> None:
    receipt = _receipt(modelo, ejercicio, period_code)
    with bundled_indexed_authority().operation() as operation:
        printed = reconciliation_evidence_parser().parse_justificante_bytes(receipt.read_bytes(), operation=operation)
    assert printed.modelo == modelo

    with seeded_operator_work(
        tmp_path / "profile",
        modelo=modelo,
        filing_year=ejercicio,
        period_code=period_code,
        extra_facts=(UserProfileFact(path="identity.tax_id", value=printed.tax_id),),
    ) as work:
        context, report = _import(work, _brought_file(receipt, tmp_path), csv=printed.csv, m303_answers=m303_answers)

        assert report.local_write_performed is True
        assert context.events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
        assert report.projection.record.external_evidence is not None
        _assert_recorded_and_held(work, receipt, printed)
