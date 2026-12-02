"""Every string a calculation summary shows, decided from the report alone.

Figures are checked against hand-written expectations in each language's
convention, and the three value states against each other, so a regression that
merged two states or dropped a grouping mark cannot pass by agreeing with the
formatter. No string the pages show may carry an identifier or a digest.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import override_locales_root
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ....domain.filing.software_identity import AeatSoftwareIdentityGrade
from ....domain.modelos.calculation_revision import CalculationRevisionState
from ....domain.modelos.verification_report import VerificationCompletenessStatus
from ..calculation_report import (
    CalculationReportRowRole,
    CalculationReportValueState,
    CalculationSummaryChromeUnavailableError,
)
from ..calculation_summary_presentation import (
    REVISION_STATE_LOCALE_KEYS,
    ROW_ORIGIN_LOCALE_KEYS,
    VERIFICATION_OUTCOME_LOCALE_KEYS,
    build_calculation_summary_presentation,
)
from ..value_presentation import LOCALE_NUMBER_FORMATS
from .calculation_report_fixture import (
    MEASURED_CASILLA,
    NOT_APPLICABLE_CASILLA,
    TAXPAYER_NAME,
    TAXPAYER_TAX_ID,
    ZERO_CASILLA,
    build_fixture_report,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NBSP = "\u00a0"


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_development_notice_is_reconstructible_without_registry_authority(
    operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    report, _ = build_fixture_report(operation, report_language=language)
    report = report.model_copy(
        update={
            "header": report.header.model_copy(
                update={"software_identity_grade": AeatSoftwareIdentityGrade.DEVELOPMENT_MOCK}
            )
        }
    )
    with outside_governed_fact_validation():
        presentation = build_calculation_summary_presentation(report, brand="CADRUMO")
    assert presentation.software_identity_notice
    assert "{program}" not in presentation.software_identity_notice
    assert "{developer_tax_id}" not in presentation.software_identity_notice


@pytest.mark.parametrize(
    ("language", "figure"),
    (
        (OutputLanguage.ES, "10.000,00"),
        (OutputLanguage.CA, "10.000,00"),
        (OutputLanguage.EN, "10,000.00"),
        (OutputLanguage.HU, f"10{_NBSP}000,00"),
    ),
)
def test_a_figure_follows_the_language_convention_and_names_its_currency(
    operation: PinnedAuthorityOperation,
    language: OutputLanguage,
    figure: str,
) -> None:
    report, _ = build_fixture_report(operation, report_language=language)
    presentation = build_calculation_summary_presentation(report, brand="CADRUMO")
    rows = {row.casilla_number: row for section in presentation.sections for row in section.rows}

    assert figure in rows[MEASURED_CASILLA].value_text
    assert "€" in rows[MEASURED_CASILLA].value_text


def test_every_language_axis_is_enrolled() -> None:
    assert set(LOCALE_NUMBER_FORMATS) == set(OutputLanguage)
    assert set(REVISION_STATE_LOCALE_KEYS) == set(CalculationRevisionState)
    assert set(VERIFICATION_OUTCOME_LOCALE_KEYS) == set(VerificationCompletenessStatus)
    # A supplied figure says who supplied it rather than its role.
    assert set(ROW_ORIGIN_LOCALE_KEYS) == set(CalculationReportRowRole) - {CalculationReportRowRole.INPUT}


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_the_three_value_states_read_differently_in_every_language(
    operation: PinnedAuthorityOperation,
    language: OutputLanguage,
) -> None:
    report, _ = build_fixture_report(operation, report_language=language)
    presentation = build_calculation_summary_presentation(report, brand="CADRUMO")
    rows = {row.casilla_number: row for section in presentation.sections for row in section.rows}

    zero = rows[ZERO_CASILLA]
    not_applicable = rows[NOT_APPLICABLE_CASILLA]
    absent = next(row for row in rows.values() if row.value_state is CalculationReportValueState.ABSENT)
    assert "0" in zero.value_text
    assert len({zero.value_text, absent.value_text, not_applicable.value_text}) == 3
    assert presentation.language is language
    assert presentation.notice_body == report.header.local_calculation_notice
    facts = " ".join(fact.value for fact in presentation.facts)
    assert TAXPAYER_TAX_ID in facts
    assert TAXPAYER_NAME in facts
    assert presentation.page_counter(2, 3).count("2") == 1
    assert "3" in presentation.page_counter(2, 3)


def test_sections_are_the_printed_parts_in_order_and_hold_every_row(
    operation: PinnedAuthorityOperation,
) -> None:
    report, _ = build_fixture_report(operation)
    presentation = build_calculation_summary_presentation(report, brand="CADRUMO")
    tokens = {token for row in report.rows for token in row.section_path}

    assert presentation.sections
    assert [row.casilla_number for section in presentation.sections for row in section.rows] == [
        row.printed_number or "" for row in report.rows
    ]
    for section in presentation.sections:
        assert section.heading not in tokens
        assert all(
            row.section_heading == section.heading
            for row in report.rows
            if (row.printed_number or "", row.label) in {(shown.casilla_number, shown.label) for shown in section.rows}
        )


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_no_page_string_carries_an_identifier_or_a_digest(
    operation: PinnedAuthorityOperation, language: OutputLanguage
) -> None:
    """Identifiers, digests and registry tokens live inside the file only, never on a page."""
    report, snapshot = build_fixture_report(operation, report_language=language)
    presentation = build_calculation_summary_presentation(report, brand="CADRUMO")
    shown = presentation.model_dump_json()
    header = report.header

    for token in (
        report.report_sha256,
        str(header.calculation_revision_id),
        str(header.work_unit_id),
        str(header.authority_logical_generation),
        str(header.verification_report_id),
        str(header.filing_record_id),
        str(snapshot.revision.id),
        "sha256",
        "hmac",
    ):
        assert token not in shown, token


def test_a_catalogue_without_the_summary_chrome_refuses_the_presentation(
    operation: PinnedAuthorityOperation,
    tmp_path: Path,
) -> None:
    """Detector teeth: the shipped catalogues carry every string, so absence needs a fixture catalogue."""
    report, _ = build_fixture_report(operation, report_language=OutputLanguage.EN)
    (tmp_path / "en.yml").write_text("application: {}\n", encoding="utf-8")

    with override_locales_root(tmp_path), pytest.raises(CalculationSummaryChromeUnavailableError) as refusal:
        build_calculation_summary_presentation(report, brand="CADRUMO")

    assert refusal.value.context is not None
    assert str(refusal.value.context["translation_key"]).startswith("application.modelo.calculation_summary.")
