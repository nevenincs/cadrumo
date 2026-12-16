"""Calculation report assembly, CSV serialisation and publication over real state.

Every assertion here runs against the published registry authority, encrypted
SQLite storage and the real formula engine: the revisions are calculated and
verified through the same application services an operator drives, and the report
is assembled from their persisted observations rather than from a fixture table.

The three value states are the subject rather than a detail. Modelo 130 at 1T is
chosen because it realises all three at once: measured figures, explicit zeros,
and one carry-forward casilla the registry proves does not apply to a first
quarter.
"""

from __future__ import annotations

import csv
import hashlib
import io
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.outbound.calculation_summary_pdf.summary_container import write_calculation_summary_pdf
from cadrumo.adapters.outbound.calculation_summary_pdf.summary_reading import read_calculation_summary_pdf
from cadrumo.adapters.persistence.profile.profile_signing_key import (
    build_profile_signing_keypair_capability,
    build_profile_signing_keypair_reader,
)
from cadrumo.adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from cadrumo.adapters.persistence.profile.tests.modelo_export_support import isolated_backend
from cadrumo.adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from cadrumo.application.export.review_snapshot_loader import CALCULATION_NOTE_FINDING_PREFIX
from cadrumo.application.modelo.action_errors import CalculationRevisionStateError
from cadrumo.application.modelo.calculation_note_gate import ModeloCalculationBlockedError
from cadrumo.application.modelo.calculation_notes import (
    CALCULATION_SCREEN_OUTDATED_REASON,
    FILED_BEFORE_GRADE_CAP_REASON,
)
from cadrumo.application.modelo.calculation_report import (
    VALUE_NOT_APPLICABLE_LOCALE_KEY,
    CalculationReportRowRole,
    CalculationReportValueState,
    ModeloCalculationReport,
    ModeloCalculationReportResolution,
    ModeloCalculationReportResolutionSource,
    local_calculation_report_notice,
    report_catalogue_text,
)
from cadrumo.application.modelo.calculation_report_document import (
    DOCUMENT_SERIALIZERS,
    CalculationSummaryPdfRendering,
    serialize_calculation_report,
)
from cadrumo.application.modelo.calculation_report_export import (
    ModeloCalculationReportCommand,
    ModeloCalculationReportResult,
    build_modelo_calculation_report_for_revision,
    export_modelo_calculation_report,
)
from cadrumo.application.modelo.calculation_report_verification import (
    CalculationSummaryStoreContext,
    CalculationSummaryVerificationOutcome,
    verify_calculation_summary,
)
from cadrumo.application.modelo.calculation_screen import calculation_screen_outdated_message_key
from cadrumo.application.modelo.calculation_summary_presentation import (
    FIXED_BY_DESIGN_LOCALE_KEY,
    INPUT_ORIGIN_LOCALE_KEYS,
    ROW_ORIGIN_LOCALE_KEYS,
    calculation_summary_document_facts,
    calculation_summary_row_origin,
)
from cadrumo.application.modelo.export_ports import ModeloExportPorts
from cadrumo.application.modelo.export_sink import ModeloExportOutputPathError
from cadrumo.application.modelo.profile_signing_key import ensure_profile_signing_keypair
from cadrumo.core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from cadrumo.core.calculation_report_format import CalculationReportDocumentFormat
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.tests.grade_cap_support import recapped_operation
from cadrumo.domain.filing.software_identity import AeatSoftwareIdentityGrade
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id_from_revision,
)
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.entrypoints.calculation_review_snapshot_composition import load_calculation_review_snapshot
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import (
    DEFAULT_130_BASELINE_INPUTS,
    DEFAULT_130_BINDING_VALUES,
    M130_INCOME_CASILLA,
    T1,
    T2,
    Repos,
    calculation_ports_for_test,
    file_revision,
    seed_work_unit,
    verify_revision,
)
from cadrumo.entrypoints.tests.profile_persistence.modelo_303_export_support import (
    build_verified_modelo_303_revision,
)
from cadrumo.entrypoints.tests.profile_persistence.registered_calculate_support import calculate_as_filer_enters

__all__ = ["isolated_backend"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_EXPORTED_AT = T1

#: The quarter ``build_verified_modelo_303_revision`` calculates and verifies.
_M303_PERIOD_CODE = "2T"

#: Modelo 130 casilla 05 carries the same-ejercicio prior-quarter pagos
#: fraccionados through a previous-filing binding whose expanding span is empty at
#: 1T. Leaving it out of the operator's inputs is the ordinary first-quarter case,
#: and the registry then materialises its zero absent by design -- the state this
#: module needs a live example of.
_PRIOR_QUARTER_CARRY_CASILLA = "05"
_BASELINE_INPUTS = {
    casilla_id: value
    for casilla_id, value in DEFAULT_130_BASELINE_INPUTS.items()
    if casilla_id != _PRIOR_QUARTER_CARRY_CASILLA
}


def _calculate_130(
    repos: Repos, *, inputs: dict[CasillaId, Decimal] | None = None
) -> tuple[WorkUnit, CalculationRevision]:
    """Calculate the shared Modelo 130 1T baseline, or ``inputs`` over it, through the real engine."""
    work_repo, calculation_repo, _, _, event_repo = repos
    work_unit = seed_work_unit(work_repo)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=work_repo,
        calculation_repository=calculation_repo,
        bucket_event_repository=event_repo,
    ) as ports:
        revision = calculate_as_filer_enters(
            work_unit.work_unit_id,
            actor="operator-A",
            casilla_inputs={**_BASELINE_INPUTS, **(inputs or {})},
            binding_values=dict(DEFAULT_130_BINDING_VALUES),
            ports=ports,
            clock=T1,
        ).revision
    return work_unit, revision


def _verified_130(
    repos: Repos, *, inputs: dict[CasillaId, Decimal] | None = None, operation: PinnedAuthorityOperation
) -> tuple[WorkUnit, CalculationRevision]:
    """Calculate and verify the Modelo 130 1T baseline, returning the sealed revision."""
    work_repo, calculation_repo, filing_repo, verification_repo, event_repo = repos
    work_unit, revision = _calculate_130(repos, inputs=inputs)
    report = verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        work_unit_repository=work_repo,
        calculation_repository=calculation_repo,
        verification_repository=verification_repo,
        bucket_event_repository=event_repo,
        filing_repository=filing_repo,
        clock=T1,
    )
    assert report.granted_verificado_completo is True
    sealed = calculation_repo.load(operation=operation).revisions[revision.calculation_revision_id]
    assert sealed.state is CalculationRevisionState.VERIFICADO_COMPLETO
    return work_unit, sealed


def _stored_unstamped(
    repos: Repos, revision: CalculationRevision, operation: PinnedAuthorityOperation
) -> CalculationRevision:
    """Store a copy of ``revision`` that was never screened, as one verified before the cap is."""
    _, calculation_repo, _, _, _ = repos
    unstamped = revision.model_copy(update={"screen_stamp": None})
    unstamped = unstamped.model_copy(
        update={"calculation_revision_id": derive_calculation_revision_id_from_revision(unstamped)}
    )
    calculation_repo.save(
        upsert_calculation_revision(calculation_repo.load(operation=operation), unstamped, authority=operation),
        operation=operation,
    )
    return calculation_repo.load(operation=operation).revisions[unstamped.calculation_revision_id]


def _export_ports(repos: Repos, work_unit: WorkUnit) -> ModeloExportPorts:
    work_repo, calculation_repo, filing_repo, verification_repo, event_repo = repos
    return modelo_export_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit=work_repo,
        calculation=calculation_repo,
        filing=filing_repo,
        verification=verification_repo,
        bucket_event=event_repo,
    )


def _report(
    repos: Repos,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    *,
    report_language: OutputLanguage = OutputLanguage.ES,
    operation: PinnedAuthorityOperation | None = None,
) -> ModeloCalculationReport:
    return build_modelo_calculation_report_for_revision(
        revision.calculation_revision_id,
        active_bucket_id=work_unit.bucket_id,
        export_ports=_export_ports(repos, work_unit),
        signing_keypair=build_profile_signing_keypair_capability(bucket_id=work_unit.bucket_id),
        operation=published_authority_operation() if operation is None else operation,
        report_language=report_language,
        exported_at=_EXPORTED_AT,
    )


def _publish_csv(
    repos: Repos,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    output_path: Path,
    *,
    replace_existing: bool = False,
) -> ModeloCalculationReportResult:
    return export_modelo_calculation_report(
        ModeloCalculationReportCommand(
            calculation_revision_id=revision.calculation_revision_id,
            document_format=CalculationReportDocumentFormat.CSV,
            report_language=OutputLanguage.ES,
            output_path=output_path,
            replace_existing=replace_existing,
        ),
        export_ports=_export_ports(repos, work_unit),
        signing_keypair=build_profile_signing_keypair_capability(bucket_id=work_unit.bucket_id),
        operation=published_authority_operation(),
        clock=_EXPORTED_AT,
    )


def _csv_blocks(payload: str) -> list[list[list[str]]]:
    """Split the published CSV into its blank-line separated blocks of cells."""
    blocks: list[list[list[str]]] = [[]]
    for cells in csv.reader(io.StringIO(payload.removeprefix("\ufeff")), delimiter=";"):
        if cells:
            blocks[-1].append(cells)
        else:
            blocks.append([])
    return [block for block in blocks if block]


def _table_rows(payload: str) -> tuple[list[str], ...]:
    """The casilla block's rows (part, casilla, concept, value, origin), header dropped."""
    return tuple(_csv_blocks(payload)[1][1:])


def _origin_words(language: OutputLanguage) -> set[str]:
    return {
        report_catalogue_text(key, language)
        for key in (*ROW_ORIGIN_LOCALE_KEYS.values(), *INPUT_ORIGIN_LOCALE_KEYS, FIXED_BY_DESIGN_LOCALE_KEY)
    }


def test_report_header_carries_every_traceability_coordinate(repos: Repos, operation: PinnedAuthorityOperation) -> None:
    """The header names the revision, its verification and the authority behind it."""
    work_unit, revision = _verified_130(repos, operation=operation)
    _, _, _, verification_repo, _ = repos
    header = _report(repos, work_unit, revision).header

    assert str(header.modelo) == "130"
    assert int(header.filing_year) == work_unit.filing_year
    assert header.period == work_unit.period
    assert header.calculation_revision_id == revision.calculation_revision_id
    assert header.calculation_revision_state is CalculationRevisionState.VERIFICADO_COMPLETO
    assert header.work_unit_id == work_unit.work_unit_id
    assert header.registry_snapshot_ref == revision.registry_snapshot_ref
    assert header.authority_logical_generation == published_authority_operation().generation.logical_generation
    assert header.exported_at == _EXPORTED_AT
    assert header.local_calculation_notice == local_calculation_report_notice(OutputLanguage.ES)
    assert header.report_language is OutputLanguage.ES
    assert header.taxpayer_tax_id
    assert header.taxpayer_name
    assert header.filing_record_id is None

    verified = verification_repo.load().for_calculation_revision(revision.calculation_revision_id)
    assert header.verification_report_id == verified[-1].verification_report_id
    assert header.verification_outcome is verified[-1].completeness_status


def test_a_sealed_revision_screened_by_an_earlier_calculation_is_refused_as_export_refuses_it(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """A sealed revision with no screen stamp is stale, so no signed report is built from it."""
    work_unit, revision = _verified_130(repos, operation=operation)
    stale = _stored_unstamped(repos, revision, operation=operation)

    with pytest.raises(ModeloCalculationBlockedError) as refused:
        _report(repos, work_unit, stale)

    assert (refused.value.context or {}).get("reason") == CALCULATION_SCREEN_OUTDATED_REASON
    assert refused.value.translated_message == calculation_screen_outdated_message_key()
    assert _report(repos, work_unit, revision).header.calculation_revision_id == revision.calculation_revision_id


def test_a_filed_revision_without_a_screen_stamp_keeps_its_report(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """A revision already recorded as filed is never stale, whatever it was screened against."""
    work_unit, revision = _verified_130(repos, operation=operation)
    work_repo, calculation_repo, filing_repo, _, event_repo = repos
    file_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        work_unit_repository=work_repo,
        calculation_repository=calculation_repo,
        filing_repository=filing_repo,
        bucket_event_repository=event_repo,
        clock=T2,
    )
    filed = calculation_repo.load(operation=operation).revisions[revision.calculation_revision_id]
    assert filed.state is CalculationRevisionState.PRESENTADO
    unstamped = _stored_unstamped(repos, filed, operation=operation)

    report = _report(repos, work_unit, unstamped)

    assert report.header.calculation_revision_id == unstamped.calculation_revision_id
    assert report.header.calculation_revision_state is CalculationRevisionState.PRESENTADO


# Hand-derived: the 150,00 and 360,00 retenciones of two invoiced receipts, as casilla 06 held them
# when filed before a capped binding's figure was withheld.
_FILED_CAPPED_FIGURE = Decimal("510.00")
_CAPPED_BOX = "06"
# The published registry caps no binding, so the filed-before-cap screen is exercised against an
# operation whose Modelo 130 snapshots declare the cap in memory on the binding that feeds casilla 06.
_CAPPED_BINDING = "modelo-130-actividad-economica-retenciones-cumulative"


def _capping_operation() -> PinnedAuthorityOperation:
    return recapped_operation(published_authority_operation(), "130", _CAPPED_BINDING)


def _filed_with_box(
    repos: Repos, *, value: Decimal, stamped: bool, operation: PinnedAuthorityOperation
) -> tuple[WorkUnit, CalculationRevision]:
    """File the verified baseline, then store it as recorded before screens with ``value`` in casilla 06."""
    work_repo, calculation_repo, filing_repo, _, event_repo = repos
    work_unit, revision = _verified_130(repos, operation=operation)
    file_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        work_unit_repository=work_repo,
        calculation_repository=calculation_repo,
        filing_repository=filing_repo,
        bucket_event_repository=event_repo,
        clock=T2,
    )
    filed = calculation_repo.load(operation=operation).revisions[revision.calculation_revision_id]
    assert filed.state is CalculationRevisionState.PRESENTADO and filed.screen_stamp is not None
    changed = filed.model_copy(
        update={
            "casilla_values": {**filed.casilla_values, _CAPPED_BOX: value},
            "observations": tuple(
                item.model_copy(update={"value": value}) if item.casilla_id == _CAPPED_BOX else item
                for item in filed.observations
            ),
            "screen_stamp": filed.screen_stamp if stamped else None,
        }
    )
    changed = changed.model_copy(
        update={"calculation_revision_id": derive_calculation_revision_id_from_revision(changed)}
    )
    calculation_repo.save(
        upsert_calculation_revision(calculation_repo.load(operation=operation), changed, authority=operation),
        operation=operation,
    )
    return work_unit, calculation_repo.load(operation=operation).revisions[changed.calculation_revision_id]


def _review_finding_reasons(
    work_unit: WorkUnit, revision: CalculationRevision, operation: PinnedAuthorityOperation
) -> set[str]:
    snapshot = load_calculation_review_snapshot(
        revision.calculation_revision_id,
        profile_id=UUID(work_unit.bucket_id),
        operation=operation,
    )
    return {
        item.code.removeprefix(CALCULATION_NOTE_FINDING_PREFIX)
        for item in snapshot.findings
        if item.code.startswith(CALCULATION_NOTE_FINDING_PREFIX)
    }


def test_a_revision_filed_before_screens_with_a_capped_figure_gets_no_signed_report(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """Export refuses such a revision, so a signed report must not certify the figure either."""
    work_unit, revision = _filed_with_box(repos, value=_FILED_CAPPED_FIGURE, stamped=False, operation=operation)

    with pytest.raises(ModeloCalculationBlockedError) as refused:
        _report(repos, work_unit, revision, operation=_capping_operation())

    context = refused.value.context or {}
    assert context["reason"] == FILED_BEFORE_GRADE_CAP_REASON
    assert context["action"] == "report"
    assert context["box"] == _CAPPED_BOX


_ALLOWED_FILED = pytest.mark.parametrize(
    ("value", "stamped"), [(Decimal("0"), False), (_FILED_CAPPED_FIGURE, True)], ids=["proven_zero", "stamped"]
)


@_ALLOWED_FILED
def test_a_revision_filed_before_screens_with_a_proven_zero_or_a_stamp_keeps_its_report(
    repos: Repos, value: Decimal, stamped: bool, operation: PinnedAuthorityOperation
) -> None:
    work_unit, revision = _filed_with_box(repos, value=value, stamped=stamped, operation=operation)

    report = _report(repos, work_unit, revision, operation=_capping_operation())

    assert report.header.calculation_revision_id == revision.calculation_revision_id


def test_the_review_workbook_flags_a_revision_filed_before_screens_with_a_capped_figure(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    work_unit, revision = _filed_with_box(repos, value=_FILED_CAPPED_FIGURE, stamped=False, operation=operation)

    assert FILED_BEFORE_GRADE_CAP_REASON in _review_finding_reasons(work_unit, revision, _capping_operation())


@_ALLOWED_FILED
def test_the_review_workbook_does_not_flag_a_proven_zero_or_a_stamped_filed_revision(
    repos: Repos, value: Decimal, stamped: bool, operation: PinnedAuthorityOperation
) -> None:
    work_unit, revision = _filed_with_box(repos, value=value, stamped=stamped, operation=operation)

    assert FILED_BEFORE_GRADE_CAP_REASON not in _review_finding_reasons(work_unit, revision, _capping_operation())


def test_report_rows_follow_the_printed_order_of_the_pinned_snapshot(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """Every casilla appears once, the printed ones first in the official form's order."""
    work_unit, revision = _verified_130(repos, operation=operation)
    report = _report(repos, work_unit, revision)

    operation = published_authority_operation()
    selected = operation.revision_for_context(
        str(work_unit.modelo),
        filing_year=work_unit.period.filing_year,
        period=work_unit.period.registry_token,
    )
    snapshot = operation.snapshot(
        str(work_unit.modelo),
        filing_year=work_unit.period.filing_year,
        period=work_unit.period.registry_token,
        revision_id=selected.id,
        grade=selected.effective_authority_grade,
    )
    layout = operation.form_layout(str(work_unit.modelo), selected.id)
    assert layout is not None
    printed = tuple(layout.casilla_sections())
    placed = [row.casilla_id for row in report.rows if row.casilla_id in printed]
    assert report.rows
    assert sorted(row.casilla_id for row in report.rows) == sorted(casilla.id for casilla in snapshot.revision.casillas)
    assert placed == [casilla_id for casilla_id in printed if casilla_id in set(placed)]
    assert [row.casilla_id for row in report.rows[: len(placed)]] == placed
    assert report.header.row_count == len(report.rows)


_HOME_DEDUCTION_CASILLA = validated_casilla_id("16")
# Hand-derived: the baseline's zero prior-year income earns the box 13 minoración of 100,00, leaving
# box 14 at -100,00, so a typed box 16
# of 40,00 leaves box 17 = -100,00 - 0 - 40,00 and box 19 = box 17 - 0.
_TYPED_MEASURED = {
    _HOME_DEDUCTION_CASILLA: Decimal("40.00"),
    validated_casilla_id("17"): Decimal("-140.00"),
    validated_casilla_id("19"): Decimal("-140.00"),
}


def test_measured_zero_absent_and_not_applicable_stay_three_states(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """A proven zero, an unrealised casilla and a non-applicable one never merge."""
    work_unit, revision = _verified_130(repos, inputs={_HOME_DEDUCTION_CASILLA: Decimal("40.00")}, operation=operation)
    report = _report(repos, work_unit, revision)

    measured = {row.casilla_id: row for row in report.rows if row.casilla_id in _TYPED_MEASURED}
    assert {row.value_state for row in measured.values()} == {CalculationReportValueState.VALUE}
    values = {casilla_id: Decimal(str(row.value)) for casilla_id, row in measured.items()}
    assert values == _TYPED_MEASURED, values

    income = next(row for row in report.rows if row.casilla_id == M130_INCOME_CASILLA)
    assert income.value_state is CalculationReportValueState.VALUE
    assert Decimal(str(income.value)) == Decimal("0")

    zeros = [
        row
        for row in report.rows
        if row.value_state is CalculationReportValueState.VALUE and Decimal(str(row.value)) == Decimal("0")
    ]
    assert zeros, "the baseline supplies explicit zeros, which are values rather than absences"

    prior_quarter_carry = next(row for row in report.rows if row.casilla_id == _PRIOR_QUARTER_CARRY_CASILLA)
    assert prior_quarter_carry.value_state is CalculationReportValueState.NOT_APPLICABLE
    assert prior_quarter_carry.value is None

    # A verificado-completo Modelo 130 realises every casilla its revision
    # declares, so there is nothing absent to report here. The absent state is
    # exercised where it actually arises, over a revision that realises only part
    # of its schema, in the report builder's own tests.
    assert [row for row in report.rows if row.value_state is CalculationReportValueState.ABSENT] == []


def test_report_digest_describes_its_own_canonical_form(repos: Repos, operation: PinnedAuthorityOperation) -> None:
    """The digest is recomputable from the canonical bytes the report defines."""
    work_unit, revision = _verified_130(repos, operation=operation)
    report = _report(repos, work_unit, revision)

    assert report.report_sha256 == hashlib.sha256(report.canonical_bytes()).hexdigest()

    with pytest.raises(ValueError, match="row_count"):
        ModeloCalculationReport(header=report.header, rows=report.rows[:-1])


def test_csv_rows_parse_back_to_the_builder_rows(repos: Repos, operation: PinnedAuthorityOperation) -> None:
    """Every published CSV data row reads back as the row the builder produced."""
    work_unit, revision = _verified_130(repos, operation=operation)
    report = _report(repos, work_unit, revision)
    document = serialize_calculation_report(report, document_format=CalculationReportDocumentFormat.CSV)

    text = document.payload.decode("utf-8")
    language = report.header.report_language
    parsed = _table_rows(text)

    assert parsed == tuple(
        [
            row.section_heading,
            row.printed_number or "",
            row.label,
            row.value_text,
            calculation_summary_row_origin(row, language, entered=row.casilla_id in report.entered_casilla_ids),
        ]
        for row in report.rows
    )
    # A working figure the form does not print shows its label, never a registry key, in the number column.
    assert {cells[1] for cells in parsed} - {row.printed_number for row in report.rows} == {""}
    assert document.row_count == len(report.rows)
    assert _csv_blocks(text)[0][1:] == [[fact.label, fact.value] for fact in calculation_summary_document_facts(report)]
    for token in (report.report_sha256, report.header.calculation_revision_id, report.header.work_unit_id):
        assert token not in text


def test_csv_distinguishes_absent_from_zero_in_the_published_bytes(
    repos: Repos, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The published table spells a zero and an absence differently."""
    work_unit, revision = _verified_130(repos, operation=operation)
    output_path = tmp_path / "modelo-130-report.csv"
    result = _publish_csv(repos, work_unit, revision, output_path)

    parsed = _table_rows(output_path.read_text(encoding="utf-8"))
    rows = {cells[1]: cells for cells in parsed if cells[1]}
    not_applicable = report_catalogue_text(VALUE_NOT_APPLICABLE_LOCALE_KEY, OutputLanguage.ES)
    assert rows[_PRIOR_QUARTER_CARRY_CASILLA][3] == not_applicable

    zero_rows = [cells for cells in rows.values() if cells[3] == "0,00\u00a0€"]
    assert zero_rows
    assert not_applicable not in {cells[3] for cells in zero_rows}
    assert result.row_count == len(parsed)


def test_publication_reports_the_landed_file_and_the_report_identity(
    repos: Repos, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The receipt measures the file on disk and carries the report's own digest."""
    work_unit, revision = _verified_130(repos, operation=operation)
    output_path = tmp_path / "modelo-130-report.csv"
    result = _publish_csv(repos, work_unit, revision, output_path)

    landed = output_path.read_bytes()
    assert result.output_path == output_path
    assert result.byte_size == len(landed)
    assert result.file_sha256 == hashlib.sha256(landed).hexdigest()
    assert result.report_sha256 == _report(repos, work_unit, revision).report_sha256
    assert result.document_format is CalculationReportDocumentFormat.CSV
    assert result.local_calculation_notice == local_calculation_report_notice(OutputLanguage.ES)
    assert result.software_identity_grade in (None, *tuple(AeatSoftwareIdentityGrade))


def test_existing_file_is_refused_until_the_operator_chooses_to_replace(
    repos: Repos, tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A path already holding a file is a refusal, and the replace choice is the way past."""
    work_unit, revision = _verified_130(repos, operation=operation)
    output_path = tmp_path / "modelo-130-report.csv"
    first = _publish_csv(repos, work_unit, revision, output_path)

    with pytest.raises(ModeloExportOutputPathError):
        _publish_csv(repos, work_unit, revision, output_path)
    assert output_path.read_bytes()

    replaced = _publish_csv(repos, work_unit, revision, output_path, replace_existing=True)
    assert replaced.file_sha256 == first.file_sha256


def test_draft_revision_is_refused_before_any_report_exists(repos: Repos, tmp_path: Path) -> None:
    """An unverified revision states nothing settled, so no report is produced."""
    work_unit, revision = _calculate_130(repos)
    assert revision.state is CalculationRevisionState.BORRADOR
    output_path = tmp_path / "modelo-130-draft.csv"

    with pytest.raises(CalculationRevisionStateError):
        _publish_csv(repos, work_unit, revision, output_path)
    assert not output_path.exists()


def test_every_declared_document_format_has_a_serialiser() -> None:
    """A format an operator can ask for cannot be one with no serialiser enrolled."""
    assert set(DOCUMENT_SERIALIZERS) == set(CalculationReportDocumentFormat)


def test_report_rows_ground_every_casilla_without_inventing_a_source_trace(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """Grounding is the registry's own, and the only trace is one the registry justifies.

    The Modelo 130 baseline resolves its figures from operator inputs and a
    previous-filing binding rather than from the ledger mesh. Its one resolver
    trace is the profile's: each binding the registry declares as profile-sourced
    and the calculation consumed carries a primary profile reference, and nothing
    else does. A profile fact feeds no single casilla at resolution time, so the
    report attaches that trace to no row; a row with no trace is not given one,
    and the keyed-provenance path is exercised where casilla-linked traces exist,
    on the Modelo 303 case below.
    """
    work_unit, revision = _verified_130(repos, operation=operation)
    report = _report(repos, work_unit, revision)
    registry_revision = published_authority_operation().revision(
        str(work_unit.modelo), revision.registry_snapshot_ref.revision_id
    )
    consumed_profile_bindings = {
        binding.id
        for binding in registry_revision.bindings
        if binding.source is BindingSourceKind.PROFILE and binding.id in revision.binding_overrides
    }

    assert consumed_profile_bindings
    # Box 06 (retenciones) is handed to the calculation by the ledger renta resolver, so the
    # revision records that resolver for it; every other trace is a consumed profile binding.
    (supplied,) = [ref for ref in revision.source_provenance if ref.source_casilla_ids]
    assert supplied.source_ref == "bound_input:06"
    assert supplied.source_casilla_ids == ("06",)
    assert supplied.resolved_binding_source is BindingSourceKind.LEDGER_RENTA_INCOME_AGGREGATION
    assert supplied.lineage_role is CalculationSourceLineageRole.PRIMARY
    profile_refs = [ref for ref in revision.source_provenance if ref is not supplied]
    assert {ref.source_ref for ref in profile_refs} == {
        f"profile:{work_unit.bucket_id}:binding:{binding_id}" for binding_id in consumed_profile_bindings
    }
    assert len(profile_refs) == len(consumed_profile_bindings)
    assert all(
        ref.resolved_binding_source is BindingSourceKind.PROFILE
        and ref.contributor_binding_source is BindingSourceKind.PROFILE
        and ref.lineage_role is CalculationSourceLineageRole.PRIMARY
        and ref.parent_source_ref is None
        and ref.source_casilla_ids == ()
        for ref in profile_refs
    )
    assert [
        (ref.resolved_binding_source, ref.lineage_role)
        for row in report.rows
        if row.casilla_id == "06"
        for ref in row.source_provenance
    ] == [(supplied.resolved_binding_source, supplied.lineage_role)]
    assert all(row.source_provenance == () for row in report.rows if row.casilla_id != "06")
    assert all(row.legal_refs and row.source_refs for row in report.rows)
    assert all(row.label and row.section_path and row.number for row in report.rows)


def test_every_report_row_names_its_role_and_the_result_row_is_named_once(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """A reader separates inputs from derived figures without reading the registry."""
    work_unit, revision = _verified_130(repos, operation=operation)
    report = _report(repos, work_unit, revision)

    roles = {row.casilla_id: row.row_role for row in report.rows}
    assert set(roles.values()) <= set(CalculationReportRowRole)
    assert all(
        row.row_role is CalculationReportRowRole.INPUT
        for row in report.rows
        if row.declared_input_kind in {InputKind.MANUAL, InputKind.BOUND}
    )
    assert any(row.row_role is CalculationReportRowRole.COMPUTED for row in report.rows)
    assert len([row for row in report.rows if row.row_role is CalculationReportRowRole.RESULT]) <= 1


def test_verified_modelo_303_reports_its_own_casillas_and_publishes_them(
    isolated_backend: None,
    tmp_path: Path,
) -> None:
    """A second modelo family reports through the same builder and the same sink.

    Modelo 303 is the counterpart the fichero-BOE export exercises, and it reaches
    the report through a wallet decision, ledger IVA bindings and a prior filed
    quarter. Reporting it proves the builder is modelo-independent rather than
    tuned to one quarterly form.
    """
    with bundled_indexed_authority().operation() as operation:
        taxpayer_nif, bucket_id, verified, work_repo, calc_repo, event_repo = build_verified_modelo_303_revision(
            operation=operation,
        )
    export_ports = modelo_export_ports_for_test(
        bucket_id=bucket_id,
        taxpayer_tax_id=taxpayer_nif,
        work_unit=work_repo,
        calculation=calc_repo,
        bucket_event=event_repo,
    )
    output_path = tmp_path / "modelo-303-report.csv"
    result = export_modelo_calculation_report(
        ModeloCalculationReportCommand(
            calculation_revision_id=verified.calculation_revision_id,
            document_format=CalculationReportDocumentFormat.CSV,
            report_language=OutputLanguage.ES,
            output_path=output_path,
            replace_existing=False,
        ),
        export_ports=export_ports,
        signing_keypair=build_profile_signing_keypair_capability(bucket_id=bucket_id),
        operation=published_authority_operation(),
        clock=_EXPORTED_AT,
    )

    assert str(result.modelo) == "303"
    assert result.period == Period.from_year_and_code(2026, _M303_PERIOD_CODE)
    assert result.calculation_revision_id == verified.calculation_revision_id
    assert result.row_count > 0
    assert result.software_identity_grade is not None, (
        "the Modelo 303 fichero-BOE carries an envelope header, so its report names the identity grade"
    )

    rows = _table_rows(output_path.read_text(encoding="utf-8"))
    assert len(rows) == result.row_count
    assert any(any(digit in cells[3] for digit in "123456789") and "€" in cells[3] for cells in rows)

    # The report names the filer in full and gives every row a role, on a second
    # modelo family and through the real encrypted store rather than a fixture key.
    assert result.report_language is OutputLanguage.ES
    assert taxpayer_nif.encode("utf-8") in output_path.read_bytes()
    assert {cells[4] for cells in rows} <= _origin_words(OutputLanguage.ES)
    assert not {cells[4] for cells in rows} & {role.value for role in CalculationReportRowRole}
    # A supplied figure says who supplied it: the filer's own entry, or a zero nobody entered.
    origin_by_box = {cells[1]: cells[4] for cells in rows if cells[1]}
    assert origin_by_box["109"] == "Introducida por ti"
    assert origin_by_box["150"] == "Opcional, se queda en 0"
    # A box the ledger's IVA totals feed, holding zero because the records hold nothing for it, says so.
    for box in ("165", "153", "170"):
        assert origin_by_box[box] not in {"Importada", ""}, (box, origin_by_box[box])
        assert origin_by_box[box].endswith("queda en 0"), (box, origin_by_box[box])


def test_a_report_of_a_revision_with_no_disagreement_lists_no_acceptance_and_keeps_its_legacy_payload(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    work_unit, revision = _verified_130(repos, operation=operation)

    report = _report(repos, work_unit, revision)

    assert report.credit_resolutions == ()
    assert "credit_resolutions" not in report.canonical_payload()
    # A report whose filer entered nothing keeps the payload it had before entries were listed.
    unentered = report.model_copy(update={"entered_casilla_ids": ()})
    assert set(unentered.canonical_payload()) == {"content_version", "header", "rows"}


def test_a_signed_summary_listing_an_acceptance_stays_verified_whatever_the_store_holds_now(
    repos: Repos, operation: PinnedAuthorityOperation
) -> None:
    """Verification checks the document: the acceptance listed here is in no store, as a revoked one would not be."""
    work_unit, revision = _verified_130(repos, operation=operation)
    listed = ModeloCalculationReportResolution(
        finding_id="0123456789abcdef",
        box="27",
        sources=(
            ModeloCalculationReportResolutionSource(role="value_source", source_family="binding", value="1400.00"),
            ModeloCalculationReportResolutionSource(role="cross_check", source_family="borrador", value="1399.99"),
        ),
        accepted_role="value_source",
        reason="Synthetic reason: the payer's own copy states this amount.",
        resolved_at=_EXPORTED_AT,
        subject="Casilla 27 · Synthetic box",
        accepted_text="1.400,00 €",
        sources_text="Cálculo: 1.400,00 €; borrador: 1.399,99 €",
    )
    keypair = ensure_profile_signing_keypair(
        bucket_id=work_unit.bucket_id,
        signing_keypair=build_profile_signing_keypair_capability(bucket_id=work_unit.bucket_id),
    )
    report = _report(repos, work_unit, revision).model_copy(update={"credit_resolutions": (listed,)})

    payload = serialize_calculation_report(
        report,
        document_format=CalculationReportDocumentFormat.PDF,
        pdf_rendering=CalculationSummaryPdfRendering(writer=write_calculation_summary_pdf, keypair=keypair),
    ).payload
    verification = verify_calculation_summary(
        payload,
        reader=read_calculation_summary_pdf,
        store=CalculationSummaryStoreContext(
            active_bucket_id=work_unit.bucket_id,
            export_ports=_export_ports(repos, work_unit),
            signing_keypair=build_profile_signing_keypair_reader(bucket_id=work_unit.bucket_id),
            operation=published_authority_operation(),
        ),
    )

    page = "".join(read_calculation_summary_pdf(payload).page_text.split())
    assert "0123456789abcdef" not in page
    assert "".join(listed.subject.split()) in page
    assert verification.store_checked is True
    assert verification.outcome is CalculationSummaryVerificationOutcome.VERIFIED
    assert verification.reasons == ()
