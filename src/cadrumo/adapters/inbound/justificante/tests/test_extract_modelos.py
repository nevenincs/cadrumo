"""Regression tests for per-modelo period / ejercicio extraction.

Real-world AEAT text shapes for Modelos 130, 303, 111, 190, 390 differ from
the generated fixture PDFs in two ways:

* Quarterly modelos (130, 111, ...) print the period in a positional layout
  that pdfplumber merges as ``[<NIF>] <YYYY> <token>`` on a single line,
  with no "Período" label nearby.
* The Modelo 190 *Resumen anual* layout prints the ejercicio with a
  parenthetical leader: ``Ejercicio (con 4 cifras) ....... 2024``.

These tests feed representative text shapes with redacted PII through
:func:`cadrumo.adapters.inbound.justificante.extract.extract_justificante`
so the fallbacks are exercised without committing real PDF fixtures.
"""

from __future__ import annotations

import logging
from pathlib import Path
from traceback import format_exception

import pytest

from .....core.errors.failure_report import root_cause_context
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.justificante.errors import JustificanteParseError
from .....tests.aeat_literal_fixtures import justificante_cotejo_url
from ..extract import extract_justificante, extract_justificante_from_digest

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter, pytest.mark.usefixtures("operation")]
_YEAR = filing_year_envelope().horizon


# Synthetic PDF text shapes derived from live captures with PII
# token-replaced (Y0001500L -> Y0001006P, real CSVs -> SANITIZED...).
# Each block ends with a verification URL so the URL extractor
# always succeeds.
_SHAPE_M130_QUARTERLY = (
    "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
    "Modelo 130\n"
    f"Presentacion realizada el: 05-07-{_YEAR} a las 16:28:37\n"
    "Expediente/Referencia (n registro asignado): 999913013520146Z\n"
    "Codigo Seguro de Verificacion: SANITIZED1302024\n"
    "Numero de justificante: 1305124255671\n"
    "NIF Presentador: Y0001006P\n"
    f"Y0001006P {_YEAR} 1T\n"
    f"{justificante_cotejo_url('SANITIZED1302024')}\n"
)

_SHAPE_M303_QUARTERLY = (
    "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
    "Modelo 303\n"
    f"Presentacion realizada el: 06-07-{_YEAR} a las 11:58:02\n"
    "Expediente/Referencia (n registro asignado): 999930313520389Q\n"
    "Codigo Seguro de Verificacion: SANITIZED3032024\n"
    "Numero de justificante: 3050124211223\n"
    "NIF Presentador: Y0001006P\n"
    f"Sujeto pasivo (2) Ejercicio {_YEAR} Periodo 1T\n"
    f"{justificante_cotejo_url('SANITIZED3032024')}\n"
)

_SHAPE_M111_QUARTERLY = (
    "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
    "Modelo 111\n"
    f"Presentacion realizada el: 05-07-{_YEAR} a las 16:24:03\n"
    "Expediente/Referencia (n registro asignado): 999911113520259N\n"
    "Codigo Seguro de Verificacion: SANITIZED1112024\n"
    "Numero de justificante: 1114264149320\n"
    "NIF Presentador: Y0001006P\n"
    "MINISTERIO DE HACIENDA\n"
    f"{_YEAR} 1T\n"
    f"{justificante_cotejo_url('SANITIZED1112024')}\n"
)

_SHAPE_M190_RESUMEN_ANUAL = (
    "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
    "Modelo 190\n"
    f"Presentacion realizada el: 27-03-{_YEAR + 1} a las 20:31:00\n"
    "Expediente/Referencia (n registro asignado): 9999190003820000301503\n"
    "Codigo Seguro de Verificacion: SANITIZED1902024\n"
    "Numero de justificante: 1905117526322\n"
    "NIF Presentador: Y0001006P\n"
    "Resumen anual\n"
    "Declarante\n"
    f"Ejercicio (con 4 cifras) ....... {_YEAR}\n"
    f"{justificante_cotejo_url('SANITIZED1902024')}\n"
)

_SHAPE_M390_ANUAL = (
    "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
    "Modelo 390\n"
    f"Presentacion realizada el: 31-01-{_YEAR + 1} a las 01:44:22\n"
    "Expediente/Referencia (n registro asignado): 999939013520264K\n"
    "Codigo Seguro de Verificacion: SANITIZED3902023\n"
    "Numero de justificante: 3905124211226\n"
    "NIF Presentador: Y0001006P\n"
    "Sujeto pasivo Devengo\n"
    f"Ejercicio {_YEAR} Declaracion sustitutiva\n"
    f"{justificante_cotejo_url('SANITIZED3902023')}\n"
)

# English-language layout — AEAT serves these when the user files
# via the English sede UI. Distinct labels:
#   * "FORM <N>" / "Form <N>" instead of "MODELO <N>"
#   * "Secure Verification Code: <csv>" instead of "Codigo Seguro"
#   * "Filed on DD-MM-YYYY at HH:MM:SS" instead of "Presentacion"
#   * "Tax identification number(NIF)of filer:" — value before label
#   * "Financial year <YYYY>" instead of "Ejercicio"
_SHAPE_M130_2021_ENGLISH = (
    "INFORMATION ON FILING THE TAX RETURN\n"
    "FORM 130\n"
    "Register\n"
    f"Filed on 31-01-{_YEAR + 1} at 22:00:40\n"
    "202113013520603N\n"
    "File/Reference (assigned registration no.):\n"
    "Secure Verification Code: SANITIZED1302021\n"
    "Filer\n"
    "Y0001006P\n"
    "Tax identification number(NIF)of filer:\n"
    "APELLIDO APELLIDO NOMBRE\n"
    "Surname(s) and first name/Company name:\n"
    f"Y0001006P {_YEAR} 4T\n"  # positional NIF + year + period block
    f"{justificante_cotejo_url('SANITIZED1302021')}\n"
)

_SHAPE_M390_2021_ENGLISH = (
    "INFORMATION ON FILING THE TAX RETURN\n"
    "FORM 390\n"
    "Register\n"
    f"Filed on 31-01-{_YEAR + 1} at 20:46:29\n"
    "202139013520268G\n"
    "File/Reference (assigned registration no.):\n"
    "Secure Verification Code: SANITIZED3902021\n"
    "Filer\n"
    "Y0001006P\n"
    "Tax identification number(NIF)of filer:\n"
    "Liability\n"
    f"Financial year {_YEAR} Replacement tax return\n"
    f"{justificante_cotejo_url('SANITIZED3902021')}\n"
)


def _pdf_path(tmp_path: Path, modelo: str) -> Path:
    """Return a writable PDF path for text-extraction tests."""
    pdf = tmp_path / f"m{modelo}.pdf"
    pdf.write_bytes(b"%PDF-1.4 test-pdf\n%%EOF\n")
    return pdf


def test_record_validation_diagnostics_redact_rejected_values_and_source(operation: PinnedAuthorityOperation) -> None:
    text = _SHAPE_M130_QUARTERLY.replace("Y0001006P", "Y0001006A")
    source_label = "private-source-name.pdf"
    invalid_digest = "private-digest-value"

    with pytest.raises(JustificanteParseError) as exc_info:
        extract_justificante_from_digest(
            text, source_pdf_sha256=invalid_digest, source_label=source_label, authority=operation
        )

    error = exc_info.value
    message = str(error)
    traceback = "".join(format_exception(error))
    assert error.malformed == ("record",)
    assert "tax_id: value_error" in message
    assert "source_pdf_sha256:" in message
    for private_value in ("Y0001006A", "SANITIZED1302024", "1305124255671", source_label, invalid_digest):
        assert private_value not in message
        assert private_value not in traceback
    assert "pydantic_core._pydantic_core.ValidationError" not in traceback
    assert "input_value" not in traceback


def test_malformed_verification_url_diagnostics_redact_input_and_source(
    caplog: pytest.LogCaptureFixture, operation: PinnedAuthorityOperation
) -> None:
    rejected_url = "https://example.invalid:999999/private-token?csv=FAKESECRET"
    source_label = "private-source-name.pdf"
    text = _SHAPE_M130_QUARTERLY.replace(justificante_cotejo_url("SANITIZED1302024"), rejected_url)

    with pytest.raises(JustificanteParseError) as exc_info:
        extract_justificante_from_digest(
            text, source_pdf_sha256="0" * 64, source_label=source_label, authority=operation
        )

    error = exc_info.value
    assert error.missing == ()
    assert error.malformed == ("verification_url",)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert str(error) == "invalid verification URL"
    logging.getLogger(__name__).error("receipt extraction failed", exc_info=error)
    assert "receipt extraction failed" in caplog.text
    outputs = (str(error), "".join(format_exception(error)), str(root_cause_context(error)), caplog.text)
    for output in outputs:
        for sensitive in (
            rejected_url,
            "private-token",
            "FAKESECRET",
            source_label,
            "errors.pydantic.dev",
            "input_value",
        ):
            assert sensitive not in output
    assert root_cause_context(error)["exception_type"].endswith("JustificanteParseError")


def test_missing_verification_url_diagnostic_redacts_source(operation: PinnedAuthorityOperation) -> None:
    source_label = "private-source-name.pdf"
    text = _SHAPE_M130_QUARTERLY.replace(justificante_cotejo_url("SANITIZED1302024"), "")

    with pytest.raises(JustificanteParseError) as exc_info:
        extract_justificante_from_digest(
            text, source_pdf_sha256="0" * 64, source_label=source_label, authority=operation
        )

    error = exc_info.value
    assert error.missing == ("verification_url",)
    assert error.malformed == ()
    assert str(error) == "no verification URL found"
    assert source_label not in "".join(format_exception(error))


class TestPeriodPositionalQuarterly:
    """Quarterly modelos lay out the period as ``<YYYY> <token>``."""

    def test_modelo_130_period_positional(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Modelo 130 binds period via the positional ``<NIF> <year> <token>`` line."""
        record = extract_justificante(_SHAPE_M130_QUARTERLY, _pdf_path(tmp_path, "130"), authority=operation)
        assert record.modelo == "130"
        assert record.period == Period.from_year_and_code(_YEAR, "1T")
        assert record.tax_id == "Y0001006P"
        assert record.csv == "SANITIZED1302024"

    def test_modelo_303_labelled_period(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Modelo 303 binds period via the labelled ``Periodo`` shape."""
        record = extract_justificante(_SHAPE_M303_QUARTERLY, _pdf_path(tmp_path, "303"), authority=operation)
        assert record.modelo == "303"
        assert record.period == Period.from_year_and_code(_YEAR, "1T")
        assert record.ejercicio == str(_YEAR)

    def test_modelo_303_complementaria_reads_its_own_receipt_not_the_earlier_one(
        self, tmp_path: Path, operation: PinnedAuthorityOperation
    ) -> None:
        """A complementaria receipt also states the earlier return's 13-digit number (303 instructions, (8)).

        The synthetic specimen prints that reference before the receipt's own number, as
        the form's complementaria box does; the receipt still reads as its own filing.
        """
        complementaria = (
            "Autoliquidacion complementaria X\n"
            "Numero de justificante de la autoliquidacion anterior: 3030000000001\n"
            + _SHAPE_M303_QUARTERLY.replace("1T", "3T")
            + "A deducir (exclusivamente en caso de autoliquidacion complementaria) 70 100,00\n"
        )
        record = extract_justificante(complementaria, _pdf_path(tmp_path, "303"), authority=operation)
        assert record.modelo == "303"
        assert record.period == Period.from_year_and_code(_YEAR, "3T")
        assert record.presentation_id == "3050124211223"

    def test_modelo_111_period_positional(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Modelo 111 also relies on the positional period shape."""
        record = extract_justificante(_SHAPE_M111_QUARTERLY, _pdf_path(tmp_path, "111"), authority=operation)
        assert record.modelo == "111"
        assert record.period == Period.from_year_and_code(_YEAR, "1T")


class TestPeriodPositionalRejectsMonthlyNoise:
    """The positional-period regex must not over-match casilla numbers.

    Captured edge case (M190 *Resumen anual* receipts): pdfplumber
    emits ``Ejercicio (con 4 cifras) ....... 2024 01 enero`` where
    the trailing ``01`` is a casilla number, not a monthly period.
    An earlier ``0[1-9]|1[0-2]`` alternation incorrectly bound
    ``period="01"`` to that line, mislabelling the annual filing.
    The regex now accepts only ``0A`` or ``[1-4]T``; monthly
    modelos can be added back when one enters the corpus and a
    real layout is available to validate against.
    """

    def test_resumen_anual_does_not_match_casilla_number(
        self, tmp_path: Path, operation: PinnedAuthorityOperation
    ) -> None:
        """The positional regex must not bind ``period="01"`` on a Resumen anual line."""
        text = (
            "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
            "Modelo 190\n"
            f"Presentacion realizada el: 27-03-{_YEAR + 1} a las 20:31:00\n"
            "Codigo Seguro de Verificacion: SANITIZED1902024\n"
            "NIF Presentador: Y0001006P\n"
            "Resumen anual\n"
            f"Ejercicio (con 4 cifras) ....... {_YEAR} 01 enero\n"
            f"{justificante_cotejo_url('SANITIZED1902024')}\n"
        )
        record = extract_justificante(text, _pdf_path(tmp_path, "190"), authority=operation)
        assert record.period == Period.from_year_and_code(_YEAR, "0A")
        assert record.ejercicio == str(_YEAR)

    def test_quarterly_modelos_still_match(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Tightening the alternation does not break the quarterly path."""
        text = (
            "INFORMACION DE LA PRESENTACION DE LA DECLARACION\n"
            "Modelo 130\n"
            "Codigo Seguro de Verificacion: SANITIZED1302024\n"
            f"Presentacion realizada el: 05-07-{_YEAR} a las 16:28:37\n"
            "NIF Presentador: Y0001006P\n"
            f"Y0001006P {_YEAR} 1T\n"
            f"{justificante_cotejo_url('SANITIZED1302024')}\n"
        )
        record = extract_justificante(text, _pdf_path(tmp_path, "130"), authority=operation)
        assert record.period == Period.from_year_and_code(_YEAR, "1T")


class TestEjercicioLooseShape:
    """Resumen anuales (M190) print ejercicio with a parenthetical leader."""

    def test_modelo_190_ejercicio_loose(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """The loose-leader regex captures ``Ejercicio (con 4 cifras) ....... 2024``."""
        record = extract_justificante(_SHAPE_M190_RESUMEN_ANUAL, _pdf_path(tmp_path, "190"), authority=operation)
        assert record.modelo == "190"
        assert record.ejercicio == str(_YEAR)
        assert record.period == Period.from_year_and_code(_YEAR, "0A")

    def test_modelo_390_period_resolves_observed_year_to_annual_period(
        self, tmp_path: Path, operation: PinnedAuthorityOperation
    ) -> None:
        """Receipts with no period token resolve the printed ejercicio to 0A."""
        record = extract_justificante(_SHAPE_M390_ANUAL, _pdf_path(tmp_path, "390"), authority=operation)
        assert record.modelo == "390"
        assert record.ejercicio == str(_YEAR)
        assert record.period == Period.from_year_and_code(_YEAR, "0A")


class TestEnglishLayout:
    """English-language receipts use distinct labels for every field."""

    def test_modelo_130_english_layout(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Modelo 130 English receipts bind every field via the English regex set."""
        record = extract_justificante(
            _SHAPE_M130_2021_ENGLISH,
            _pdf_path(tmp_path, "130"),
            authority=operation,
        )
        assert record.modelo == "130"
        assert record.tax_id == "Y0001006P"
        assert record.csv == "SANITIZED1302021"
        # presented_at parses from the year after the ejercicio in "Filed on 31-01-<year> at 22:00:40"
        assert record.presented_at.year == _YEAR + 1
        assert record.presented_at.month == 1
        assert record.presented_at.day == 31

    def test_modelo_390_english_layout(self, tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
        """Modelo 390 English receipts capture ``Financial year``."""
        record = extract_justificante(
            _SHAPE_M390_2021_ENGLISH,
            _pdf_path(tmp_path, "390"),
            authority=operation,
        )
        assert record.modelo == "390"
        assert record.tax_id == "Y0001006P"
        assert record.csv == "SANITIZED3902021"
        # ejercicio captured from "Financial year <year>"
        assert record.ejercicio == str(_YEAR)
        assert record.period == Period.from_year_and_code(_YEAR, "0A")
