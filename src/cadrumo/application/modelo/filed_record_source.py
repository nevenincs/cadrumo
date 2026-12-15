"""The figures and header facts a filed-record import reads from the file a person brings.

Two files are accepted. AEAT's fichero for the presentation, in the modelo's
official record design, states every box it filed and the header facts the
design keeps outside the boxes, such as the Modelo 303 tipo de declaración. A
casilla spreadsheet states boxes only. A modelo whose filed observation needs a
header fact therefore takes the fichero, and a spreadsheet brought for it is
refused naming the fichero and the statement of the figures as the ways on.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.casilla_value_kind import CasillaValueKind
from ...core.external_constants import XLSX_EXTENSION
from ...core.observed_header_fact import ObservedHeaderFact
from ...core.path_confinement import HostPathRefusal, opened_confined_file
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.modelos.filing_record import ExternalEvidenceKind
from .action_errors import M303FilingEvidenceError
from .external_import_actions import ExternalFilingBaselineSource, external_filing_source_casillas
from .filing_import_refusal_profiles import FilingImportRefusalCause
from .filing_import_refusals import external_import_refusal
from .local_observation_spreadsheet import parse_casilla_lexical_spreadsheet
from .m303_filing_evidence import m303_filing_evidence_failure, m303_filing_evidence_modelo
from .reconciliation_parsing import FiledFicheroObservation, reconciliation_evidence_parser

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
    from ...domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol
    from ...domain.modelos.work_unit import WorkUnit

__all__ = ["FiledRecordSource", "read_filed_record_source", "replayed_filing_instance_evidence"]

# The same ceiling the reconciliation import applies to a supplied evidence file.
_MAX_FICHERO_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class FiledRecordSource:
    """The boxes one filed-record source states, their printed spelling and its header facts."""

    casilla_values: dict[CasillaId, Decimal]
    source_lexicals: dict[CasillaId, str] | None
    headers: tuple[ObservedHeaderFact, ...]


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

    A file the modelo's record design reads is the fichero; any other file is
    read as a casilla spreadsheet.
    """
    door_arguments = {
        "evidence_kind": evidence_kind.value,
        "work_unit_id": work_unit.work_unit_id,
    }
    if path.suffix.lower() != XLSX_EXTENSION:
        reading = _filed_fichero_reading(path, work_unit=work_unit, operation=operation)
        if reading is not None:
            return _fichero_source(reading, work_unit=work_unit, door_arguments=door_arguments)
    lexicals = parse_casilla_lexical_spreadsheet(path)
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


def _filed_fichero_reading(
    path: Path,
    *,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> FiledFicheroObservation | None:
    """Read ``path`` through the work unit's record design, or ``None`` when the design cannot read it."""
    with opened_confined_file(path, max_bytes=_MAX_FICHERO_BYTES) as opened:
        content = opened if isinstance(opened, HostPathRefusal) else opened.read_bytes()
    if isinstance(content, HostPathRefusal):
        raise external_import_refusal(
            FilingImportRefusalCause.SOURCE_FILE,
            translated_message="application.modelo.errors.external_import_filed_header_requires_fichero",
            context={"reason": content.value},
        )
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


def replayed_filing_instance_evidence(
    work_unit: WorkUnit,
    *,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> FilingInstanceEvidence | None:
    """Return the filing facts the work unit's calculation recorded, for a filed return imported over it.

    A Modelo 303 is filed with the operator's answers about the declaration,
    such as the joint-return election, and its calculation records them. The
    filed return a person brings states the figures, not those answers, so the
    import carries the calculation's own. A 303 never calculated has none, and
    is refused naming the calculation that asks them. Every other modelo takes
    no filing answers.
    """
    if str(work_unit.modelo) != m303_filing_evidence_modelo(authority=operation):
        return None
    head = (
        None
        if work_unit.current_calculation_revision_id is None
        else calculation_repository.load(operation=operation).get(work_unit.current_calculation_revision_id)
    )
    if head is not None and head.filing_instance_evidence is not None:
        return head.filing_instance_evidence
    raise M303FilingEvidenceError(
        translated_message="application.modelo.errors.m303_filing_evidence_joint_return_unanswered",
        precondition_failure=m303_filing_evidence_failure(
            "joint_return_unanswered",
            {"modelo": str(work_unit.modelo), "evidence_present": False},
            action_argument_values={"work_unit_id": work_unit.work_unit_id},
            missing_action_arguments=("joint_return_elected",),
        ),
    )
