"""The figures, header facts and receipt a filed-record import reads from the file a person brings.

Three files are accepted. AEAT's justificante de presentación, the PDF it issues
for a presented return, prints the receipt (CSV, taxpayer, modelo, ejercicio and
period) and the filed declaration's boxes; the receipt is kept in encrypted
custody and the boxes are imported bound to it. AEAT's fichero for the
presentation, in the modelo's official record design, states every box it filed
and the header facts the design keeps outside the boxes, such as the Modelo 303
tipo de declaración and autoliquidación conjunta. A casilla spreadsheet states
boxes only. A modelo whose filed observation needs a header fact therefore takes
the fichero or the justificante, and a spreadsheet brought for it is refused
naming those and the statement of the figures as the ways on.

Every file that cannot be read is refused with the import's own code and the
cause it was refused for.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.casilla_value_kind import CasillaValueKind
from ...core.external_constants import XLSX_EXTENSION
from ...core.filing_producer_key import FilingProducerKey
from ...core.observed_header_fact import ObservedHeaderFact
from ...core.path_confinement import HostPathRefusal, opened_confined_file
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.filing.reconciliation.errors import ReconciliationDeclaracionParseError
from ...domain.justificante.errors import JustificanteParseError
from ...domain.modelos.filing_record import ExternalEvidenceKind
from ..filing.export_producer_m303 import yes_no
from .action_errors import M303FilingEvidenceError, ModeloLocalObservationError
from .external_import_actions import ExternalFilingBaselineSource, external_filing_source_casillas
from .filing_import_refusal_profiles import FilingImportRefusalCause
from .filing_import_refusals import external_import_refusal
from .filing_record_import_justificante import HeldJustificante
from .local_observation_spreadsheet import parse_casilla_lexical_spreadsheet
from .m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from .m303_filing_evidence import m303_filing_evidence_failure, m303_filing_evidence_modelo
from .m303_ordinary_filing_evidence_authoring import resolve_ordinary_m303_filing_instance_evidence
from .reconciliation_parsing import FiledFicheroObservation, reconciliation_evidence_parser

if TYPE_CHECKING:
    from collections.abc import Callable

    from ...domain.attachments.protocols import AttachmentStoreProtocol
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.justificante.schema import Justificante
    from ...domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
    from ...domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol
    from ...domain.modelos.work_unit import WorkUnit

__all__ = [
    "FiledRecordSource",
    "head_filing_instance_evidence",
    "import_filing_instance_evidence",
    "read_filed_record_source",
]

# The same ceiling the reconciliation import applies to a supplied evidence file.
_MAX_SOURCE_BYTES = 64 * 1024 * 1024

# Every PDF begins with this header (ISO 32000-1, 7.5.2).
_PDF_MAGIC = b"%PDF-"

_SOURCE_UNREADABLE = "application.modelo.errors.external_import_source_unreadable"


@dataclass(frozen=True, slots=True)
class FiledRecordSource:
    """The boxes one filed-record source states, their printed spelling, its header facts and its receipt."""

    casilla_values: dict[CasillaId, Decimal]
    source_lexicals: dict[CasillaId, str] | None
    headers: tuple[ObservedHeaderFact, ...]
    justificante: HeldJustificante | None = None


def read_filed_record_source(
    path: Path,
    *,
    work_unit: WorkUnit,
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    tax_id: str,
    operation: PinnedAuthorityOperation,
) -> FiledRecordSource:
    """Read the filed figures ``path`` states for ``work_unit``.

    A PDF is read as AEAT's justificante; any other file the modelo's record
    design reads is the fichero; the rest is read as a casilla spreadsheet.
    """
    door_arguments = {
        "evidence_kind": evidence_kind.value,
        "work_unit_id": work_unit.work_unit_id,
    }
    is_spreadsheet = path.suffix.lower() == XLSX_EXTENSION
    if not is_spreadsheet:
        content = _source_bytes(path)
        if content.startswith(_PDF_MAGIC):
            return _justificante_source(
                content,
                work_unit=work_unit,
                evidence_kind=evidence_kind,
                evidence_reference_id=evidence_reference_id,
                tax_id=tax_id,
                operation=operation,
                door_arguments=door_arguments,
            )
        reading = _filed_fichero_reading(content, work_unit=work_unit, operation=operation)
        if reading is not None:
            return _fichero_source(reading, work_unit=work_unit, door_arguments=door_arguments)
    lexicals = _spreadsheet_lexicals(path)
    if str(work_unit.modelo) == m303_filing_evidence_modelo(authority=operation):
        raise external_import_refusal(
            FilingImportRefusalCause.FILED_HEADER,
            translated_message="application.modelo.errors.external_import_filed_header_requires_fichero",
            context={"modelo": str(work_unit.modelo), "period": work_unit.period.registry_token},
            action_arguments=door_arguments,
        )
    source_lexicals, casilla_values = external_filing_source_casillas(
        ExternalFilingBaselineSource(
            modelo=str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            evidence_kind=evidence_kind,
            evidence_reference_id=evidence_reference_id,
            tax_id=tax_id,
            casilla_lexicals=lexicals,
            registry_revision_id=work_unit.revision_id,
        ),
        operation=operation,
    )
    return FiledRecordSource(casilla_values=casilla_values, source_lexicals=source_lexicals, headers=())


def _source_bytes(path: Path) -> bytes:
    """Read the brought file inside the host's confinement, refusing one that cannot be opened by why."""
    with opened_confined_file(path, max_bytes=_MAX_SOURCE_BYTES) as opened:
        content = opened if isinstance(opened, HostPathRefusal) else opened.read_bytes()
    if isinstance(content, HostPathRefusal):
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_FILE,
            translated_message=_SOURCE_UNREADABLE,
            context={"reason": content.value},
        )
    return content


def _spreadsheet_lexicals(path: Path) -> dict[str, str]:
    """Read a casilla spreadsheet, refusing an unreadable one with the import's own code and its cause."""
    try:
        return parse_casilla_lexical_spreadsheet(path)
    except ModeloLocalObservationError as exc:
        refused = exc.context or {}
        context: dict[str, object] = {"reason": "spreadsheet_unreadable"}
        for key in ("malformed_rows", "malformed_row_count"):
            if key in refused:
                context[key] = refused[key]
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_FILE,
            translated_message=_SOURCE_UNREADABLE,
            context=context,
        ) from exc


def _justificante_source(
    content: bytes,
    *,
    work_unit: WorkUnit,
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    tax_id: str,
    operation: PinnedAuthorityOperation,
    door_arguments: dict[str, str],
) -> FiledRecordSource:
    """Read the receipt and the filed boxes a justificante PDF prints, bound to ``work_unit``.

    The receipt must be the one AEAT issued for this work unit's modelo,
    ejercicio and period, for the profile's taxpayer, and the evidence
    reference must be the CSV it prints: that CSV is the key the receipt is
    kept under and the filing record's evidence names.
    """
    if evidence_kind is not ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_CONSISTENCY,
            translated_message="application.modelo.errors.external_import_justificante_evidence_kind",
            context={"evidence_kind": evidence_kind.value},
            action_arguments={"evidence_kind": ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF.value},
        )
    parser = reconciliation_evidence_parser()
    try:
        justificante = parser.parse_justificante_bytes(content, operation=operation)
    except JustificanteParseError as exc:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_FILE,
            translated_message=_SOURCE_UNREADABLE,
            context={"reason": "justificante_unreadable"},
        ) from exc
    _require_justificante_for_work_unit(
        justificante, work_unit=work_unit, evidence_reference_id=evidence_reference_id, tax_id=tax_id
    )
    try:
        declaracion = parser.parse_declaracion_bytes(
            content,
            modelo=str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
            registry_snapshot=None,
            operation=operation,
        )
    except ReconciliationDeclaracionParseError as exc:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_VALUES,
            translated_message="application.modelo.errors.external_import_justificante_boxes_unreadable",
            context={"modelo": str(work_unit.modelo), "period": work_unit.period.registry_token},
            action_arguments=door_arguments,
        ) from exc
    values: dict[CasillaId, Decimal] = {}
    for casilla in declaracion.values:
        printed = casilla.printed_value
        if isinstance(printed, bool) or not isinstance(printed, Decimal | int):
            continue
        values[validated_casilla_id(casilla.casilla_id, surface="filed justificante")] = Decimal(printed)
    if not values:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_VALUES,
            translated_message="application.modelo.errors.external_import_justificante_boxes_unreadable",
            context={"modelo": str(work_unit.modelo), "period": work_unit.period.registry_token},
            action_arguments=door_arguments,
        )
    return FiledRecordSource(
        casilla_values=values,
        source_lexicals=None,
        headers=(),
        justificante=HeldJustificante(justificante=justificante, pdf_bytes=content),
    )


def _require_justificante_for_work_unit(
    justificante: Justificante,
    *,
    work_unit: WorkUnit,
    evidence_reference_id: str,
    tax_id: str,
) -> None:
    """Refuse a receipt issued for another declaration or taxpayer, or named by another reference."""
    if not tax_id.strip():
        raise external_import_refusal(
            FilingImportRefusalCause.TAXPAYER_TAX_ID,
            translated_message="application.modelo.errors.external_import_tax_id_missing",
            context={"evidence_kind": ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF.value},
        )
    if not justificante.matches_filing_target(
        modelo=str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        tax_id=tax_id,
    ):
        raise external_import_refusal(
            FilingImportRefusalCause.JUSTIFICANTE_TARGET,
            translated_message="application.modelo.errors.external_import_justificante_mismatch",
            context={
                "modelo": str(work_unit.modelo),
                "filing_year": str(work_unit.filing_year),
                "period": work_unit.period.registry_token,
            },
            action_arguments={"evidence_kind": ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF.value},
        )
    if evidence_reference_id.strip() != justificante.csv:
        # The CSV itself is not echoed: it opens the document on AEAT's cotejo service.
        raise external_import_refusal(
            FilingImportRefusalCause.EVIDENCE_REFERENCE,
            translated_message="application.modelo.errors.external_import_justificante_reference_not_csv",
            context={"evidence_kind": ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF.value},
        )


def _filed_fichero_reading(
    content: bytes,
    *,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> FiledFicheroObservation | None:
    """Read ``content`` through the work unit's record design, or ``None`` when the design cannot read it."""
    snapshot = operation.snapshot(
        str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )
    try:
        return reconciliation_evidence_parser().read_filed_fichero_bytes(
            content,
            registry_snapshot=snapshot,
            operation=operation,
        )
    except RegistryValidationError:
        return None


def _fichero_source(
    reading: FiledFicheroObservation,
    *,
    work_unit: WorkUnit,
    door_arguments: dict[str, str],
) -> FiledRecordSource:
    """Take the amounts a fichero filed for ``work_unit``, refusing one filed for another declaration."""
    expected = {
        "modelo": str(work_unit.modelo),
        "filing_year": str(work_unit.filing_year),
        "period_code": work_unit.period.registry_token,
    }
    printed = {attribute: value for attribute, value in reading.draft_values.items() if attribute in expected}
    if any(value != expected[attribute] for attribute, value in printed.items()):
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_CONSISTENCY,
            translated_message="application.modelo.errors.external_import_fichero_other_declaration",
            context={
                "modelo": printed.get("modelo", ""),
                "filing_year": printed.get("filing_year", ""),
                "period": printed.get("period_code", ""),
            },
        )
    values: dict[CasillaId, Decimal] = {}
    for casilla in reading.casillas:
        value = casilla.value
        if casilla.value_kind is not CasillaValueKind.NUMERIC or not isinstance(value, Decimal | int):
            continue
        values[validated_casilla_id(casilla.casilla_id, surface="filed fichero")] = Decimal(value)
    if not values:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_VALUES,
            translated_message="application.modelo.errors.external_filing_no_casilla_values",
            action_arguments=door_arguments,
        )
    return FiledRecordSource(casilla_values=values, source_lexicals=None, headers=tuple(reading.headers))


def _stated_joint_return(
    headers: tuple[ObservedHeaderFact, ...], *, operation: PinnedAuthorityOperation
) -> bool | None:
    """Return the autoliquidación conjunta the filed fichero states, or ``None`` when it states none.

    Modelo 303's record design (DP30301, Orden EHA/3786/2008 art. 1) carries the
    election as a header field, the one the export writes from the same answer,
    so the filed file is the answer the return was presented with.
    """
    key = FilingProducerKey.M303_JOINT_RETURN_ELECTED.value
    tokens = {fact.value for fact in headers if fact.header_key == key}
    if len(tokens) != 1:
        return None
    (token,) = tokens
    if token == yes_no(True, authority=operation):
        return True
    if token == yes_no(False, authority=operation):
        return False
    return None


def head_filing_instance_evidence(
    work_unit: WorkUnit,
    *,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> FilingInstanceEvidence | None:
    """Return the filing facts the work unit's current calculation recorded, if it recorded any."""
    if work_unit.current_calculation_revision_id is None:
        return None
    head = calculation_repository.load(operation=operation).get(work_unit.current_calculation_revision_id)
    return None if head is None else head.filing_instance_evidence


def import_filing_instance_evidence(
    work_unit: WorkUnit,
    *,
    headers: tuple[ObservedHeaderFact, ...],
    supplied: ModeloWorkCalculateOrdinaryM303EvidenceRequestV2 | None,
    replayed: FilingInstanceEvidence | None,
    attachment_store_factory: Callable[[str], AttachmentStoreProtocol],
    operation: PinnedAuthorityOperation,
) -> FilingInstanceEvidence | None:
    """Return the filing facts a filed Modelo 303 is imported with.

    A Modelo 303 revision records the answers the declaration was filed with
    (the joint-return election, and in the last period the Modelo 390
    exemption), as the Modelo 390 summary and an amendment read them. The
    filed fichero states the joint-return election in its header, so that
    answer is taken from the document; a justificante PDF or the boxes alone
    do not state it, so it is taken from the request's answers, and failing
    those from the work unit's own calculation (``replayed``). Only an answer none of them
    holds is asked, by name. An answer the request gives that contradicts the
    document is refused. Every other modelo takes no filing answers.
    """
    if str(work_unit.modelo) != m303_filing_evidence_modelo(authority=operation):
        return resolve_ordinary_m303_filing_instance_evidence(
            supplied=supplied,
            work_unit=work_unit,
            operation=operation,
            attachment_store_factory=attachment_store_factory,
        )
    stated = _stated_joint_return(headers, operation=operation)
    if stated is not None and supplied is not None and supplied.joint_return_elected is not stated:
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_CONSISTENCY,
            translated_message="application.modelo.errors.external_import_joint_return_contradicts_file",
            context={"modelo": str(work_unit.modelo), "period": work_unit.period.registry_token},
        )
    if supplied is None and stated is not None:
        if replayed is not None and replayed.m303.joint_return_elected is stated:
            return replayed
        supplied = ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=stated)
    if supplied is None and replayed is None:
        raise M303FilingEvidenceError(
            translated_message="application.modelo.errors.m303_filing_evidence_joint_return_unanswered",
            precondition_failure=m303_filing_evidence_failure(
                "joint_return_unanswered",
                {"modelo": str(work_unit.modelo), "evidence_present": False},
                action_argument_values={"work_unit_id": work_unit.work_unit_id},
                missing_action_arguments=("joint_return_elected",),
            ),
        )
    return resolve_ordinary_m303_filing_instance_evidence(
        supplied=supplied,
        work_unit=work_unit,
        operation=operation,
        attachment_store_factory=attachment_store_factory,
        replayed=replayed,
    )
