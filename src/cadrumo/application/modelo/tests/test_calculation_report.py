"""The calculation report builder and its CSV serialiser, over the real registry.

Every case here runs against the published authority through the shared fixture
revision in :mod:`.calculation_report_fixture`, so row identity, section order
and grounding are the registry's. What each test varies is one input to the
builder -- the language, the persisted provenance, the export instant -- so the
report's treatment of that input is observable on its own.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.calculation_report_format import CalculationReportDocumentFormat
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import override_locales_root
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_input_kind import InputKind
from ....domain.filing.software_identity import AeatSoftwareIdentityGrade
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ....domain.modelos.verification_report import VerificationCompletenessStatus
from ..calculation_report import (
    CALCULATION_REPORT_NOTICE_LOCALE_KEY,
    CalculationReportNoticeUnavailableError,
    CalculationReportRowRole,
    CalculationReportValueState,
    ModeloCalculationReport,
    ModeloCalculationReportRow,
    ModeloCalculationReportSourceLine,
    ModeloCalculationReportSources,
    calculation_report_row_role,
    local_calculation_report_notice,
    report_catalogue_text,
)
from ..calculation_report_document import serialize_calculation_report
from ..calculation_report_provenance_key import OPAQUE_PROVENANCE_FAMILY
from ..calculation_summary_presentation import (
    FIXED_BY_DESIGN_LOCALE_KEY,
    SOURCES_NO_LEDGER_LOCALE_KEY,
    SOURCES_NONE_LOCALE_KEY,
    calculation_summary_document_facts,
    calculation_summary_row_origin,
)
from ..settlement_casilla import DECLARATION_RESULT_SEMANTIC_ROLES, SETTLEMENT_SEMANTIC_ROLES
from ..work_form_localization import localized_casilla_label
from .calculation_report_fixture import (
    EXPORTED_AT,
    FILING_RECORD_ID,
    FILING_YEAR,
    GENERATION,
    MEASURED_CASILLA,
    MODELO,
    NOT_APPLICABLE_CASILLA,
    PERCEPTOR_NIF,
    PERCEPTOR_SOURCE_REF,
    SOURCE_FINGERPRINT,
    SOURCE_REF,
    TAXPAYER_NAME,
    TAXPAYER_TAX_ID,
    UNFAMILIED_SOURCE_REF,
    VERIFICATION_REPORT_ID,
    ZERO_CASILLA,
    build_fixture_report,
    fixture_report_digest,
    source_trace,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _row(report: ModeloCalculationReport, casilla_id: str) -> ModeloCalculationReportRow:
    return next(row for row in report.rows if row.casilla_id == casilla_id)


def _csv_blocks(payload: bytes) -> list[list[list[str]]]:
    """Split the published CSV into its blank-line separated blocks of cells."""
    blocks: list[list[list[str]]] = [[]]
    for cells in csv.reader(io.StringIO(payload.decode("utf-8-sig")), delimiter=";"):
        if cells:
            blocks[-1].append(cells)
        else:
            blocks.append([])
    return [block for block in blocks if block]


def _table_rows(payload: bytes) -> dict[str, list[str]]:
    """The casilla block, keyed by the printed number or, for a working figure, its label; header row dropped."""
    return {cells[1] or cells[2]: cells for cells in _csv_blocks(payload)[1][1:]}


def _shown(row: ModeloCalculationReportRow) -> str:
    """How the CSV keys a row: its printed number, or its label when the form prints none."""
    return row.printed_number or row.label


def _csv(report: ModeloCalculationReport) -> bytes:
    return serialize_calculation_report(report, document_format=CalculationReportDocumentFormat.CSV).payload


def test_rows_follow_the_printed_form_and_carry_the_served_labels(operation: PinnedAuthorityOperation) -> None:
    """The rows run in the official form's order, each under its printed part and served label."""
    report, snapshot = build_fixture_report(operation)
    layout = operation.form_layout(str(MODELO), snapshot.revision.id)
    assert layout is not None, "Modelo 130 declares a form layout"
    printed = tuple(layout.casilla_sections())

    assert {row.casilla_id for row in report.rows} == {casilla.id for casilla in snapshot.revision.casillas}
    placed = [row.casilla_id for row in report.rows if row.casilla_id in printed]
    assert placed
    assert placed == [casilla_id for casilla_id in printed if casilla_id in set(placed)]
    assert report.rows[: len(placed)] == tuple(row for row in report.rows if row.casilla_id in printed)

    definitions = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    for row in report.rows:
        definition = definitions[row.casilla_id]
        label = localized_casilla_label(definition, OutputLanguage.ES, ejercicio=FILING_YEAR)
        assert row.label == (definition.label if label is None else label.text)
        assert row.section_heading.strip()
        assert row.section_path == definition.section
        assert row.number == definition.number
        assert row.legal_refs == tuple(definition.legal_refs)
        assert row.source_refs == tuple(definition.source_refs)


def test_value_zero_absent_and_not_applicable_are_four_distinct_readings(
    operation: PinnedAuthorityOperation,
) -> None:
    """A figure, a zero, an unrealised casilla and a non-applicable one each read differently."""
    report, _ = build_fixture_report(operation)

    measured = _row(report, MEASURED_CASILLA)
    assert measured.value_state is CalculationReportValueState.VALUE
    assert Decimal(str(measured.value)) == Decimal("10000.00")

    zero = _row(report, ZERO_CASILLA)
    assert zero.value_state is CalculationReportValueState.VALUE
    assert Decimal(str(zero.value)) == Decimal("0.00")

    not_applicable = _row(report, NOT_APPLICABLE_CASILLA)
    assert not_applicable.value_state is CalculationReportValueState.NOT_APPLICABLE
    assert not_applicable.value is None

    absent = [row for row in report.rows if row.value_state is CalculationReportValueState.ABSENT]
    assert absent
    assert all(row.value is None for row in absent)
    # A box without a figure is a blank cell, as every export leaves a missing value.
    assert all(row.value_text == "" for row in absent)


def test_the_csv_spells_a_zero_an_absence_and_a_non_applicability_differently(
    operation: PinnedAuthorityOperation,
) -> None:
    """The three readings survive serialisation as three different cells."""
    report, _ = build_fixture_report(operation)
    rows = _table_rows(_csv(report))
    absent = next(row for row in report.rows if row.value_state is CalculationReportValueState.ABSENT)
    zero = _row(report, ZERO_CASILLA)
    not_applicable = _row(report, NOT_APPLICABLE_CASILLA)

    assert len({rows[_shown(row)][3] for row in (zero, not_applicable, absent)}) == 3
    assert rows[_shown(zero)][3] == zero.value_text
    assert rows[_shown(not_applicable)][3] == not_applicable.value_text
    assert rows[_shown(absent)][3] == ""
    assert "0" in zero.value_text


def test_a_row_carries_only_the_source_traces_naming_its_own_casilla(
    operation: PinnedAuthorityOperation,
) -> None:
    """A resolver trace reaches the casilla it named and no other row."""
    report, _ = build_fixture_report(operation)

    measured = _row(report, MEASURED_CASILLA)
    assert len(measured.source_provenance) == 1
    trace = measured.source_provenance[0]
    assert trace.resolver_id == "ledger_renta_income_aggregation"
    assert trace.source_ref_digest.startswith("collectible_invoice:hmac-sha256:")
    assert SOURCE_REF.removeprefix("collectible_invoice:") not in trace.source_ref_digest
    # The resolver recorded a canonical content digest, which is carried verbatim
    # so a store holder can compare it against the source object directly.
    assert trace.source_content_digest == f"sha256:{SOURCE_FINGERPRINT}"

    assert [row.casilla_id for row in report.rows if row.source_provenance] == [MEASURED_CASILLA]


def test_a_trace_without_a_content_digest_says_so_rather_than_inventing_one(
    operation: PinnedAuthorityOperation,
) -> None:
    """A resolver that emitted no fingerprint leaves the content digest absent."""
    report, _ = build_fixture_report(
        operation,
        source_provenance=(source_trace(SOURCE_REF, fingerprint=None),),
    )

    assert _row(report, MEASURED_CASILLA).source_provenance[0].source_content_digest is None


def test_header_names_the_traceability_coordinates_it_was_given(operation: PinnedAuthorityOperation) -> None:
    """Every coordinate a reader joins back to the store is present and typed."""
    report, snapshot = build_fixture_report(operation)
    header = report.header

    assert header.modelo == MODELO
    assert int(header.filing_year) == FILING_YEAR
    assert header.calculation_revision_state is CalculationRevisionState.VERIFICADO_COMPLETO
    assert header.verification_report_id == VERIFICATION_REPORT_ID
    assert header.verification_outcome is VerificationCompletenessStatus.COMPLETE
    assert header.filing_record_id == FILING_RECORD_ID
    assert header.registry_snapshot_ref.revision_id == snapshot.revision.id
    assert header.authority_logical_generation == GENERATION
    assert header.software_identity_grade is AeatSoftwareIdentityGrade.DEVELOPMENT_MOCK
    assert header.report_language is OutputLanguage.ES
    assert header.exported_at == EXPORTED_AT
    assert header.row_count == len(report.rows)
    # The fixture revision carries no ledger snapshot, and the header says that
    # rather than substituting an empty digest.
    assert header.ledger_filing_snapshot_fingerprint is None


def test_the_filer_is_named_in_full_on_the_report_and_in_the_csv(operation: PinnedAuthorityOperation) -> None:
    """The taxpayer's own NIF and name are shown, not masked.

    The report is the operator's record of their own declaration; anyone
    reading it must be able to tell whose return it is. This is the opposite of
    how a THIRD party is treated, which the provenance cases cover.
    """
    report, _ = build_fixture_report(operation)
    payload = _csv(report)

    assert report.header.taxpayer_tax_id == TAXPAYER_TAX_ID
    assert report.header.taxpayer_name == TAXPAYER_NAME
    assert TAXPAYER_TAX_ID.encode("utf-8") in payload
    assert TAXPAYER_NAME.encode("utf-8") in payload
    assert TAXPAYER_TAX_ID.encode("utf-8") in report.canonical_bytes()


def test_every_row_carries_the_role_that_separates_a_result_from_an_input(
    operation: PinnedAuthorityOperation,
) -> None:
    """A derived row names its formula and reads as computed; a supplied row as input."""
    report, snapshot = build_fixture_report(operation)
    definitions = {casilla.id: casilla for casilla in snapshot.revision.casillas}

    for row in report.rows:
        assert row.semantic_role == definitions[row.casilla_id].semantic_role
        assert row.formula_id == definitions[row.casilla_id].formula
        assert row.row_role is calculation_report_row_role(
            declared_input_kind=row.declared_input_kind,
            semantic_role=row.semantic_role,
        )

    derived = [row for row in report.rows if row.declared_input_kind is InputKind.COMPUTED]
    assert derived, "Modelo 130 declares computed casillas"
    assert all(row.formula_id is not None for row in derived)
    assert all(
        row.row_role
        in {
            CalculationReportRowRole.COMPUTED,
            CalculationReportRowRole.SUBTOTAL,
            CalculationReportRowRole.RESULT,
        }
        for row in derived
    )

    supplied = [row for row in report.rows if row.declared_input_kind in {InputKind.MANUAL, InputKind.BOUND}]
    assert supplied
    assert all(row.formula_id is None for row in supplied)
    assert all(row.row_role is CalculationReportRowRole.INPUT for row in supplied)

    csv_rows = _table_rows(_csv(report))
    for row in report.rows:
        assert csv_rows[_shown(row)][4] == calculation_summary_row_origin(
            row, OutputLanguage.ES, entered=row.casilla_id in report.entered_casilla_ids
        )
        assert row.row_role.value not in csv_rows[_shown(row)]


def test_every_declared_input_kind_maps_to_exactly_one_row_role() -> None:
    """The role set is total over the registry's input kinds, so nothing defaults."""
    roles = {kind: calculation_report_row_role(declared_input_kind=kind, semantic_role=None) for kind in InputKind}

    assert set(roles) == set(InputKind)
    assert roles[InputKind.MANUAL] is CalculationReportRowRole.INPUT
    assert roles[InputKind.BOUND] is CalculationReportRowRole.INPUT
    assert roles[InputKind.COMPUTED] is CalculationReportRowRole.COMPUTED
    assert roles[InputKind.INFORMATIONAL] is CalculationReportRowRole.INFORMATIONAL
    assert roles[InputKind.PROJECTION_ONLY] is CalculationReportRowRole.PROJECTION_ONLY


def test_a_settlement_role_decides_the_result_and_subtotal_rows() -> None:
    """The result and subtotal roles come from the product's one settlement vocabulary."""
    result_role = next(iter(DECLARATION_RESULT_SEMANTIC_ROLES))
    subtotal_role = next(iter(SETTLEMENT_SEMANTIC_ROLES - DECLARATION_RESULT_SEMANTIC_ROLES))

    assert (
        calculation_report_row_role(declared_input_kind=InputKind.COMPUTED, semantic_role=result_role)
        is CalculationReportRowRole.RESULT
    )
    assert (
        calculation_report_row_role(declared_input_kind=InputKind.COMPUTED, semantic_role=subtotal_role)
        is CalculationReportRowRole.SUBTOTAL
    )
    # A positional role names no meaning, so it decides nothing and the input
    # kind answers instead.
    assert (
        calculation_report_row_role(declared_input_kind=InputKind.COMPUTED, semantic_role="dr303_23")
        is CalculationReportRowRole.COMPUTED
    )


def test_the_digest_is_taken_over_exactly_the_canonical_bytes(operation: PinnedAuthorityOperation) -> None:
    """A consumer that embeds the canonical bytes embeds what the digest describes."""
    report, _ = build_fixture_report(operation)
    canonical = report.canonical_bytes()

    assert report.report_sha256 == hashlib.sha256(canonical).hexdigest()
    assert json.loads(canonical.decode("utf-8")) == report.canonical_payload()
    assert report.report_sha256.encode("ascii") not in canonical
    # Sorted keys and compact separators, so no second spelling of one report.
    assert canonical == json.dumps(
        report.canonical_payload(),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def test_changing_one_header_fact_or_one_row_changes_the_digest(operation: PinnedAuthorityOperation) -> None:
    """The digest covers every fact the report carries."""
    report, _ = build_fixture_report(operation)
    later, _ = build_fixture_report(operation, exported_at=EXPORTED_AT.replace(minute=30))
    translated, _ = build_fixture_report(operation, report_language=OutputLanguage.EN)
    fewer = ModeloCalculationReport(
        header=report.header.model_copy(update={"row_count": len(report.rows) - 1}),
        rows=report.rows[:-1],
    )

    assert later.report_sha256 != report.report_sha256
    assert later.rows == report.rows
    assert translated.report_sha256 != report.report_sha256
    assert fewer.report_sha256 != report.report_sha256

    with pytest.raises(ValueError, match="row_count"):
        ModeloCalculationReport(header=report.header, rows=report.rows[:-1])


def test_rebuilding_from_the_same_revision_is_byte_deterministic(operation: PinnedAuthorityOperation) -> None:
    """Two builds of one stored revision agree byte for byte, document included.

    Nothing in the report is read from a wall clock or from an unordered
    collection, so the canonical bytes are a pure function of the revision, the
    snapshot, the traceability coordinates, the language and the export timestamp
    the caller passes in. That is what lets a later reader prove the document in
    front of them renders the revision it names.
    """
    first, _ = build_fixture_report(operation)
    second, _ = build_fixture_report(operation)

    assert first.canonical_bytes() == second.canonical_bytes()
    assert first.report_sha256 == second.report_sha256
    assert _csv(first) == _csv(second)


def test_a_second_process_rebuilds_the_same_report_digest() -> None:
    """Determinism holds across interpreters, not only across calls in one.

    A fresh process rebuilds the registry snapshot, re-derives every id and
    re-serialises the report from scratch. A digest that agreed within one
    process but not across two would mean the report depends on some state the
    first process happened to hold.
    """
    source_root = str(Path(__file__).resolve().parents[4])
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from cadrumo.application.modelo.tests.calculation_report_fixture import fixture_report_digest;"
            "print(fixture_report_digest())",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": source_root},
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == fixture_report_digest()


def test_a_perceptor_tax_identity_in_provenance_reaches_neither_the_report_nor_the_csv(
    operation: PinnedAuthorityOperation,
) -> None:
    """A third party's NIF is digested at the builder, so no serialisation carries it.

    The retenciones resolver records a source reference built from the perceptor's
    tax identifier, which is a person other than the filer. The report is carried
    off-host by operators, so that identity must not travel in it; the family
    stays legible so a reader still knows what kind of source the row rests on.
    """
    report, _ = build_fixture_report(operation, source_provenance=(source_trace(PERCEPTOR_SOURCE_REF),))
    payload = _csv(report)

    measured = _row(report, MEASURED_CASILLA)
    assert measured.source_provenance
    assert all(trace.source_ref_digest.startswith("perceptor:hmac-sha256:") for trace in measured.source_provenance)
    assert all(PERCEPTOR_NIF not in trace.source_ref_digest for trace in measured.source_provenance)

    assert PERCEPTOR_NIF.encode("ascii") not in report.canonical_bytes()
    assert PERCEPTOR_NIF.encode("ascii") not in payload
    assert PERCEPTOR_NIF not in report.model_dump_json()


def test_a_reference_that_is_a_bare_identifier_is_digested_whole(
    operation: PinnedAuthorityOperation,
) -> None:
    """A reference with no family token has nothing printed from it at all.

    Detector teeth for the family split: the shipped resolvers all prefix a
    family, so this fixture reference is the shape the rule must fail closed on.
    Printing its leading segment would print the identifier itself.
    """
    report, _ = build_fixture_report(operation, source_provenance=(source_trace(UNFAMILIED_SOURCE_REF),))
    payload = _csv(report)

    digest = _row(report, MEASURED_CASILLA).source_provenance[0].source_ref_digest
    assert digest.startswith(f"{OPAQUE_PROVENANCE_FAMILY}:hmac-sha256:")
    assert UNFAMILIED_SOURCE_REF not in digest
    assert UNFAMILIED_SOURCE_REF.encode("ascii") not in report.canonical_bytes()
    assert UNFAMILIED_SOURCE_REF.encode("ascii") not in payload


def test_the_report_states_in_its_own_language_that_it_is_not_aeat_evidence(
    operation: PinnedAuthorityOperation,
) -> None:
    """The statement is catalogue-sourced and follows the report's language."""
    spanish, _ = build_fixture_report(operation, report_language=OutputLanguage.ES)
    english, _ = build_fixture_report(operation, report_language=OutputLanguage.EN)

    assert spanish.header.local_calculation_notice == local_calculation_report_notice(OutputLanguage.ES)
    assert english.header.local_calculation_notice == local_calculation_report_notice(OutputLanguage.EN)
    assert spanish.header.local_calculation_notice != english.header.local_calculation_notice
    for language in OutputLanguage:
        notice = local_calculation_report_notice(language)
        assert notice.strip()


def test_a_catalogue_without_the_statement_refuses_the_report(tmp_path: Path) -> None:
    """A report that cannot say what it is must not be produced.

    Detector teeth for the statement: the shipped catalogues carry the key in
    every language, so the absence is exercised against a fixture catalogue.
    """
    (tmp_path / "es.yml").write_text("application: {}\n", encoding="utf-8")
    (tmp_path / "en.yml").write_text("application: {}\n", encoding="utf-8")

    with override_locales_root(tmp_path), pytest.raises(CalculationReportNoticeUnavailableError) as refusal:
        local_calculation_report_notice(OutputLanguage.EN)

    assert CALCULATION_REPORT_NOTICE_LOCALE_KEY in str(refusal.value.context)


def test_csv_states_it_is_a_local_calculation_in_its_facts_block(operation: PinnedAuthorityOperation) -> None:
    """The first block names the return in words and carries the local calculation notice."""
    report, _ = build_fixture_report(operation)
    document = serialize_calculation_report(report, document_format=CalculationReportDocumentFormat.CSV)
    facts = _csv_blocks(document.payload)[0]

    assert facts[1:] == [[fact.label, fact.value] for fact in calculation_summary_document_facts(report)]
    assert report.header.local_calculation_notice in [value for _, value in facts]
    assert document.media_type == "text/csv"
    assert document.filename_extension == "csv"
    assert document.row_count == len(report.rows)


def test_csv_shows_every_casilla_in_words_and_no_identifier_or_digest(operation: PinnedAuthorityOperation) -> None:
    """A person reads parts, numbers, labels, worded values and origins; no machine token reaches a cell."""
    report, snapshot = build_fixture_report(operation)
    payload = _csv(report)
    text = payload.decode("utf-8")
    blocks = _csv_blocks(payload)

    for cells, row in zip(blocks[1][1:], report.rows, strict=True):
        assert cells == [
            row.section_heading,
            row.printed_number or "",
            row.label,
            row.value_text,
            calculation_summary_row_origin(
                row, OutputLanguage.ES, entered=row.casilla_id in report.entered_casilla_ids
            ),
        ]
        # A working figure the form does not print shows no registry key in place of a box number.
        assert row.printed_number is not None or row.number not in cells
    header = report.header
    for token in (
        report.report_sha256,
        str(header.calculation_revision_id),
        str(header.work_unit_id),
        str(header.authority_logical_generation),
        VERIFICATION_REPORT_ID,
        FILING_RECORD_ID,
        str(snapshot.revision.id),
        "sha256",
        "hmac",
        "ledger_renta_income_aggregation",
    ):
        assert token not in text, token
    cells = [cell for block in blocks for line in block for cell in line]
    assert not any(cell.startswith("#") for cell in cells)
    assert not {row.row_role.value for row in report.rows} & set(cells)
    assert not {row.value_state.value for row in report.rows} & set(cells)


def test_csv_names_what_the_calculation_rests_on(operation: PinnedAuthorityOperation) -> None:
    """The sources block lists the invoices and says when no ledger movement was read."""
    invoice = ModeloCalculationReportSourceLine(date_text="03/02", text="Factura F-1 · Cliente · 1.210,00 €")
    without_ledger, _ = build_fixture_report(operation, sources=ModeloCalculationReportSources(invoices=(invoice,)))
    nothing, _ = build_fixture_report(operation)

    rows = _csv_blocks(_csv(without_ledger))[2][1:]
    assert rows[0] == ["", report_catalogue_text(SOURCES_NO_LEDGER_LOCALE_KEY, OutputLanguage.ES)]
    assert rows[1] == [invoice.date_text, invoice.text]
    assert _csv_blocks(_csv(nothing))[2][1:] == [
        ["", report_catalogue_text(SOURCES_NONE_LOCALE_KEY, OutputLanguage.ES)]
    ]


def test_a_figure_the_design_fixes_replaces_the_calculated_one(operation: PinnedAuthorityOperation) -> None:
    """A box the official design prints shows the design's figure and says the form fixes it."""
    fixed = Decimal("21.00")
    report, _ = build_fixture_report(operation, design_values={ZERO_CASILLA: fixed})
    plain, _ = build_fixture_report(operation)

    row = _row(report, ZERO_CASILLA)
    assert row.fixed_by_design
    assert row.value == fixed
    assert row.value_state is CalculationReportValueState.VALUE
    assert row.value_text != _row(plain, ZERO_CASILLA).value_text
    assert calculation_summary_row_origin(
        row, OutputLanguage.ES, entered=row.casilla_id in report.entered_casilla_ids
    ) == report_catalogue_text(FIXED_BY_DESIGN_LOCALE_KEY, OutputLanguage.ES)
    assert not _row(plain, ZERO_CASILLA).fixed_by_design
