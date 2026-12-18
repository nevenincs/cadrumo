"""A filed return comes in from its justificante PDF; every unreadable source is refused by the import itself."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ....core.filing_producer_key import FilingProducerKey
from ....core.observed_header_fact import ObservedHeaderFact
from ....core.period import Period
from ....domain.attachments.protocols import AttachmentStoreProtocol
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.justificante.schema import Justificante
from ....domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
from ....domain.modelos.filing_record import ExternalEvidenceKind
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....tests.inventory import FIXTURES_DIR
from ...calculations.tests.filing_evidence import general_m303_filing_evidence
from ...filing.export_producer_m303 import yes_no
from .. import filed_record_source
from ..action_errors import ExternalModeloImportError, M303FilingEvidenceError, ModeloLocalObservationError
from ..filed_record_source import import_filing_instance_evidence, read_filed_record_source
from ..m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from ..m303_filing_evidence import m303_filing_evidence_modelo
from ..reconciliation_parsing import reconciliation_evidence_parser

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_PROFILE = "5aa00000-0000-4000-8000-0000000000aa"
_NOW = datetime(1980, 4, 10, 9, 0, tzinfo=UTC)
_M130_RECEIPTS = FIXTURES_DIR / "justificantes" / "130"


def _receipt_path() -> Path:
    """One synthetic Modelo 130 justificante of the corpus, named ``<ejercicio>-<period>.pdf``."""
    return sorted(_M130_RECEIPTS.glob("*-*.pdf"))[-1]


def _unit(modelo: str, period: Period) -> WorkUnit:
    unit_id = derive_work_unit_id(
        bucket_id=_PROFILE, modelo=modelo, filing_year=period.filing_year, period=period, revision_id="revision"
    )
    return WorkUnit(
        work_unit_id=unit_id,
        bucket_id=_PROFILE,
        modelo=modelo,
        filing_year=period.filing_year,
        period=period,
        revision_id="revision",
        name="Synthetic filed return",
        created_at=_NOW,
        updated_at=_NOW,
        state=WorkUnitState.BORRADOR,
    )


def _receipt_unit(path: Path) -> WorkUnit:
    ejercicio, code = path.stem.split("-")
    return _unit("130", Period.from_year_and_code(int(ejercicio), code))


def _printed_receipt(path: Path, operation: PinnedAuthorityOperation) -> Justificante:
    return reconciliation_evidence_parser().parse_justificante_bytes(path.read_bytes(), operation=operation)


def _read(
    path: Path,
    unit: WorkUnit,
    *,
    reference: str,
    tax_id: str,
    operation: PinnedAuthorityOperation,
    kind: ExternalEvidenceKind = ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
) -> filed_record_source.FiledRecordSource:
    return read_filed_record_source(
        path,
        work_unit=unit,
        evidence_kind=kind,
        evidence_reference_id=reference,
        tax_id=tax_id,
        operation=operation,
    )


def test_a_justificante_pdf_yields_its_filed_boxes_and_the_receipt_to_keep(operation: PinnedAuthorityOperation) -> None:
    path = _receipt_path()
    printed = _printed_receipt(path, operation)

    source = _read(path, _receipt_unit(path), reference=printed.csv, tax_id=printed.tax_id, operation=operation)

    assert source.casilla_values
    assert source.headers == ()
    assert source.justificante is not None
    assert source.justificante.pdf_bytes == path.read_bytes()
    assert source.justificante.justificante.csv == printed.csv
    assert source.justificante.justificante.source_pdf_sha256 == printed.source_pdf_sha256


def test_a_receipt_for_another_period_is_refused_before_anything_is_kept(operation: PinnedAuthorityOperation) -> None:
    path = _receipt_path()
    printed = _printed_receipt(path, operation)
    other = _receipt_unit(path)
    other = _unit("130", Period.from_year_and_code(other.filing_year - 1, other.period.registry_token))

    with pytest.raises(ExternalModeloImportError) as refused:
        _read(path, other, reference=printed.csv, tax_id=printed.tax_id, operation=operation)

    assert refused.value.translated_message == "application.modelo.errors.external_import_justificante_mismatch"


def test_a_reference_other_than_the_printed_csv_is_refused_without_echoing_it(
    operation: PinnedAuthorityOperation,
) -> None:
    path = _receipt_path()
    printed = _printed_receipt(path, operation)

    with pytest.raises(ExternalModeloImportError) as refused:
        _read(path, _receipt_unit(path), reference="SYNTHETICOTHER1", tax_id=printed.tax_id, operation=operation)

    assert refused.value.translated_message == (
        "application.modelo.errors.external_import_justificante_reference_not_csv"
    )
    assert printed.csv not in str(refused.value.context)


def test_a_receipt_brought_as_register_evidence_names_the_receipt_kind(operation: PinnedAuthorityOperation) -> None:
    path = _receipt_path()
    printed = _printed_receipt(path, operation)

    with pytest.raises(ExternalModeloImportError) as refused:
        _read(
            path,
            _receipt_unit(path),
            reference=printed.csv,
            tax_id=printed.tax_id,
            operation=operation,
            kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
        )

    assert refused.value.translated_message == "application.modelo.errors.external_import_justificante_evidence_kind"


def test_a_missing_file_is_refused_by_the_import_naming_why(
    operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    path = _receipt_path()

    with pytest.raises(ExternalModeloImportError) as refused:
        _read(tmp_path / "absent.pdf", _receipt_unit(path), reference="X", tax_id="X", operation=operation)

    assert refused.value.translated_message == "application.modelo.errors.external_import_source_unreadable"
    assert refused.value.context == {"reason": "not_found"}


def test_an_unreadable_spreadsheet_is_refused_with_the_import_code_not_the_observation_code(
    operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    sheet = tmp_path / "filed.xlsx"
    sheet.write_bytes(b"not a workbook")

    with pytest.raises(ExternalModeloImportError) as refused:
        _read(
            sheet,
            _receipt_unit(_receipt_path()),
            reference="synthetic-register",
            tax_id="X",
            operation=operation,
            kind=ExternalEvidenceKind.AEAT_CSV_REGISTER,
        )

    assert not isinstance(refused.value, ModeloLocalObservationError)
    assert refused.value.translated_message == "application.modelo.errors.external_import_source_unreadable"
    assert refused.value.context is not None
    assert refused.value.context["reason"] == "spreadsheet_unreadable"


def _m303_unit(operation: PinnedAuthorityOperation) -> WorkUnit:
    year = _receipt_unit(_receipt_path()).filing_year
    return _unit(
        m303_filing_evidence_modelo(authority=operation),
        Period.from_year_and_code(year, "1T"),
    )


def _joint_header(answer: bool, operation: PinnedAuthorityOperation) -> tuple[ObservedHeaderFact, ...]:
    return (
        ObservedHeaderFact(
            header_key=FilingProducerKey.M303_JOINT_RETURN_ELECTED.value,
            value=yes_no(answer, authority=operation),
            source_artefact_kind="submitted_file",
            source_locator="m303:dp30301:f014:112:1",
        ),
    )


def _no_store(_bucket_id: str) -> AttachmentStoreProtocol:
    raise AssertionError("no attestation store is opened")


def _evidence(
    unit: WorkUnit,
    *,
    headers: tuple[ObservedHeaderFact, ...],
    supplied: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None,
    replayed: FilingInstanceEvidence | None = None,
    operation: PinnedAuthorityOperation,
) -> FilingInstanceEvidence | None:
    return import_filing_instance_evidence(
        unit,
        headers=headers,
        supplied=supplied,
        replayed=replayed,
        attachment_store_factory=_no_store,
        operation=operation,
    )


def test_the_joint_return_answer_the_fichero_states_is_the_answer_imported(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    authored: list[ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None] = []

    def author(*, supplied: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None, **_: object) -> None:
        authored.append(supplied)

    monkeypatch.setattr(filed_record_source, "resolve_ordinary_m303_filing_instance_evidence", author)
    unit = _m303_unit(operation)

    _evidence(unit, headers=_joint_header(True, operation), supplied=None, operation=operation)

    assert authored == [ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=True)]


def test_a_head_filed_with_the_same_joint_answer_is_replayed_whole(operation: PinnedAuthorityOperation) -> None:
    unit = _m303_unit(operation)
    head = general_m303_filing_evidence(unit.period, reference="synthetic-attestation", operation=operation)

    evidence = _evidence(
        unit,
        headers=_joint_header(head.m303.joint_return_elected, operation),
        supplied=None,
        replayed=head,
        operation=operation,
    )

    assert evidence is head


def test_an_answer_contradicting_the_filed_fichero_is_refused(operation: PinnedAuthorityOperation) -> None:
    unit = _m303_unit(operation)

    with pytest.raises(ExternalModeloImportError) as refused:
        _evidence(
            unit,
            headers=_joint_header(True, operation),
            supplied=ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False),
            operation=operation,
        )

    assert refused.value.translated_message == (
        "application.modelo.errors.external_import_joint_return_contradicts_file"
    )


def test_only_an_answer_no_source_holds_is_asked_by_name(operation: PinnedAuthorityOperation) -> None:
    unit = _m303_unit(operation)

    with pytest.raises(M303FilingEvidenceError) as refused:
        _evidence(unit, headers=(), supplied=None, operation=operation)

    failure = refused.value.precondition_failure
    assert failure is not None
    assert "joint_return_elected" in str(failure)


def test_a_modelo_without_filing_answers_takes_none(operation: PinnedAuthorityOperation) -> None:
    unit = _receipt_unit(_receipt_path())

    assert _evidence(unit, headers=(), supplied=None, operation=operation) is None
