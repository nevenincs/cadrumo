"""Roundtrip tests for the long-tail data_type aliases.

Covers `name`, `nif_iva`, `ccaa_code`, `province_code`,
`postal_code`, `municipality_code`, `bic`, and `date`. Each alias
exercises an accept path, a reject path, and a `CasillaDefinition`
round-trip to confirm the data_type tag is preserved through
strict pydantic validation.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest
from pydantic import TypeAdapter, ValidationError

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ..authority import PinnedAuthorityOperation
from ..calendar_ccaa_catalogue import resolve_calendar_ccaa_catalogue
from ..errors import RegistryValidationError
from ..schema_scalars import (
    CalendarDate,
    validate_registry_text_scalar,
)
from ..schema_surfaces import CasillaDefinition
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().horizon


class _TextScalar:
    """Validate through the registry's text-scalar entry point, as a casilla value is."""

    def __init__(self, data_type: str) -> None:
        self._data_type = data_type

    def validate_python(self, raw: object) -> str:
        return validate_registry_text_scalar(self._data_type, raw)


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _casilla_with(data_type: str) -> CasillaDefinition:
    return CasillaDefinition.model_validate(
        {
            "id": "test_casilla",
            "number": "01",
            "localization_keys": ("test.schema.casilla.label",),
            "section": ("test",),
            "data_type": data_type,
            "legal_refs": ("ley-58-2003:art-29",),
            "source_refs": ("aeat-manual-modelo",),
        },
    )


def test_semantic_role_accepts_long_cross_modelo_domain_identifier() -> None:
    casilla = _casilla_with("decimal")
    rebuilt = CasillaDefinition.model_validate(
        {
            **casilla.model_dump(),
            "localization_keys": casilla.localization_keys,
            "semantic_role": "irpf_rendimiento_capital_mobiliario_general_propiedad_intelectual_no_autor",
        },
    )

    assert rebuilt.semantic_role == "irpf_rendimiento_capital_mobiliario_general_propiedad_intelectual_no_autor"


# ---- name ----------------------------------------------------------------

_NAME = _TextScalar("name")


class TestPersonOrEntityName:
    def test_accepted(self) -> None:
        cases = (
            ("Maria Garcia Lopez", "Maria Garcia Lopez"),
            ("  ACME SA  ", "ACME SA"),
            ("Año Nuevo Holdings", "Año Nuevo Holdings"),
        )

        for raw, canonical in cases:
            assert _NAME.validate_python(raw) == canonical, raw

    def test_rejected(self) -> None:
        for raw in ("", "   ", "x" * 257):
            with pytest.raises(RegistryValidationError):
                _NAME.validate_python(raw)


# ---- nif_iva -------------------------------------------------------------

_NIFIVA = _TextScalar("nif_iva")


class TestNifIvaString:
    def test_accepted(self) -> None:
        cases = (
            ("ESB00010181", "ESB00010181"),
            ("FR12345678901", "FR12345678901"),
            ("DE123456789", "DE123456789"),
            ("  es-b00010181  ", "ESB00010181"),
            ("BE 0123.456.789", "BE0123456789"),
            ("\tbe.12 \t", "BE12"),
            ("BE123456789012", "BE123456789012"),
        )

        for raw, canonical in cases:
            assert _NIFIVA.validate_python(raw) == canonical, raw

    def test_rejected(self) -> None:
        for raw in (
            "",
            "E",
            "ES",
            "ES1",
            "1234567890",
            "@@" + "1" * 8,
            "BE1234567890123",
            "BE12\t34",
            "BE\n12",
            "BE12!34",
            123,
        ):
            with pytest.raises(RegistryValidationError):
                _NIFIVA.validate_python(raw)

    def test_direct_registry_scalar_uses_canonical_normalisation_and_keeps_direct_error(self) -> None:
        assert validate_registry_text_scalar("nif_iva", " BE 0123.456.789 ") == "BE0123456789"

        with pytest.raises(RegistryValidationError, match="followed by alphanumeric characters"):
            validate_registry_text_scalar("nif_iva", "BE12!34")

        with pytest.raises(RegistryValidationError, match="nif_iva value must be a string, got int"):
            validate_registry_text_scalar("nif_iva", 123)


# ---- ccaa_code -----------------------------------------------------------

_CCAA = _TextScalar("ccaa_code")


def _accepted_two_digit_codes() -> set[str]:
    """Return the codes the validator actually accepts, by probing every two-digit string.

    Derived from behaviour rather than read from the constant, so the assertions
    below cannot be satisfied by restating the thing they test.
    """
    accepted = set()
    for number in range(100):
        candidate = f"{number:02d}"
        try:
            _CCAA.validate_python(candidate)
        except RegistryValidationError:
            continue
        accepted.add(candidate)
    return accepted


class TestCCAACode:
    def test_accepts_one_code_per_spanish_autonomous_territory(self) -> None:
        """The accepted count matches an independently-authored enumeration.

        The registry calendar catalogue enumerates the same population — the
        seventeen autonomous communities plus Ceuta and Melilla — keyed by ISO
        3166-2:ES code for holiday calendars. It shares no source with this
        validator, so agreeing on how many Spanish autonomous territories exist
        is a real check rather than a restatement.
        """
        accepted = _accepted_two_digit_codes()

        assert accepted, "the validator accepts nothing; this probe cannot discriminate"
        with bundled_indexed_authority().operation() as operation:
            members = resolve_calendar_ccaa_catalogue(effective_date=date(_YEAR, 7, 1), authority=operation).choices
        assert len(accepted) == len(members), (
            f"the shape check accepts {len(accepted)} codes but Spain has {len(members)} autonomous territories"
        )

    def test_accepts_a_contiguous_run_of_ordinals_starting_at_one(self) -> None:
        """The accepted set is an ordinal run, asserted as a rule rather than a list.

        A shape check numbers territories consecutively from one; ``00`` is not
        an ordinal, and a gap would mean the set had become some particular
        modelo's numbering, which this deliberately is not.
        """
        accepted = _accepted_two_digit_codes()
        ordinals = sorted(int(code) for code in accepted)

        assert ordinals[0] == 1, "an ordinal run starts at 01, and 00 names no territory"
        assert ordinals == list(range(ordinals[0], ordinals[-1] + 1)), f"the accepted codes have a gap: {ordinals}"
        assert all(len(code) == 2 and code.isdigit() for code in accepted), "every code is two ASCII digits"

    def test_rejected(self) -> None:
        for raw in ("", "20", "1", "ES", "00"):
            with pytest.raises(RegistryValidationError):
                _CCAA.validate_python(raw)


# ---- province_code -------------------------------------------------------

_PROV = _TextScalar("province_code")


class TestProvinceCode:
    def test_accepted(self) -> None:
        for code in ("01", "28", "50", "52"):
            assert _PROV.validate_python(code) == code, code

    def test_rejected(self) -> None:
        for raw in ("", "00", "53", "99", "1", "ES", "AB"):
            with pytest.raises(RegistryValidationError):
                _PROV.validate_python(raw)


# ---- postal_code ---------------------------------------------------------

_POSTAL = _TextScalar("postal_code")


class TestPostalCode:
    def test_accepted(self) -> None:
        for code in ("28013", "08001", "01001", "52001"):
            assert _POSTAL.validate_python(code) == code, code

    def test_rejected(self) -> None:
        # The last three are the point. A postal code is five digits led by a
        # REAL province code, 01 to 52, and this validator used to take any five
        # digits -- so "99999" passed as a Spanish postcode while the core
        # authority refused it. The two were merged; these pin the tightening.
        for raw in ("", "1234", "123456", "ABCDE", "28-13", "99999", "00001", "53000"):
            with pytest.raises(RegistryValidationError):
                _POSTAL.validate_python(raw)


# ---- municipality_code --------------------------------------------------

_MUNI = _TextScalar("municipality_code")


class TestMunicipalityCode:
    def test_accepted(self) -> None:
        for code in ("28079", "08019", "01001"):
            assert _MUNI.validate_python(code) == code, code

    def test_rejected(self) -> None:
        # An INE code carries the same province prefix a postcode does, so a
        # nonexistent province is refused here for the same reason.
        for raw in ("", "123", "ABCDE", "12-345", "00001", "99999"):
            with pytest.raises(RegistryValidationError):
                _MUNI.validate_python(raw)


# ---- bic -----------------------------------------------------------------

_BIC = _TextScalar("bic")


class TestBicString:
    def test_accepted(self) -> None:
        cases = (
            ("CAIXESBBXXX", "CAIXESBBXXX"),
            ("CAIXESBB", "CAIXESBB"),
            ("  caix esbb xxx  ", "CAIXESBBXXX"),
        )

        for raw, canonical in cases:
            assert _BIC.validate_python(raw) == canonical, raw

    def test_rejected(self) -> None:
        for raw in ("", "CAIX", "CAIXES", "CAIXESBBXX", "1AIXESBB"):
            with pytest.raises(RegistryValidationError):
                _BIC.validate_python(raw)


# ---- date ----------------------------------------------------------------

_DATE = TypeAdapter(CalendarDate)


class TestCalendarDate:
    def test_accepted(self) -> None:
        for raw in (
            date(_YEAR, 1, 15).isoformat(),
            date(_YEAR, 12, 31).isoformat(),
            date(_YEAR, 1, 15).strftime("%d%m%Y"),
            date(_YEAR, 12, 31).strftime("%d%m%Y"),
        ):
            assert _DATE.validate_python(raw) == raw, raw

    def test_rejected(self) -> None:
        for raw in (
            "",
            str(_YEAR),
            f"{_YEAR}-13-01",
            f"3201{_YEAR}",
            f"0001{_YEAR}",
            date(_YEAR, 1, 15).strftime("%Y/%m/%d"),
        ):
            with pytest.raises(ValidationError):
                _DATE.validate_python(raw)


# ---- casilla round-trip across all atoms -------------------------------


def test_casilla_definition_round_trips_with_long_tail_data_types() -> None:
    tags = (
        "name",
        "nif_iva",
        "ccaa_code",
        "province_code",
        "postal_code",
        "municipality_code",
        "bic",
        "date",
    )

    for tag in tags:
        casilla = _casilla_with(tag)
        round_tripped = CasillaDefinition.model_validate(
            {**casilla.model_dump(), "localization_keys": casilla.localization_keys},
        )
        assert round_tripped.data_type == tag, tag
        assert round_tripped == casilla
