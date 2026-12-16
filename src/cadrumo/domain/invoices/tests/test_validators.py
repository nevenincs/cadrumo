"""Unit tests for counterparty identity validators."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from ....core.identity.documents import IdentityError
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.eu_member_state_catalogue import resolve_eu_member_state_catalogue
from ...calculations.registry.governed_fact_scope import validating_governed_facts
from ...calculations.registry.nif_iva_catalogue import nif_iva_format_for_country, resolve_nif_iva_catalogue
from ...calculations.registry.tax_id_runtime import validate_runtime_spanish_tax_id
from ..errors import InvoiceValidationError
from ..validators import validate_country_code, validate_iva_number

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _authority_scope(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    with validating_governed_facts(operation):
        yield operation


def test_validate_spanish_tax_id_accepts_known_valid_nif(_authority_scope: PinnedAuthorityOperation) -> None:
    """Canonical NIF letters must pass the checksum algorithm."""
    values = (
        "12345678Z",
        "00000000T",
        "00001005Q",
        "00001000B",
    )

    for value in values:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == value


def test_validate_spanish_tax_id_accepts_known_valid_nie(_authority_scope: PinnedAuthorityOperation) -> None:
    """Valid NIE values for each of the X/Y/Z leaders must pass."""
    values = (
        "X0001500M",
        "Y0001500L",
        "Z0001500X",
    )

    for value in values:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == value


def test_validate_spanish_tax_id_accepts_cif_digit_control(_authority_scope: PinnedAuthorityOperation) -> None:
    """CIF leaders that mandate a digit control must accept the right digit."""
    values = (
        # body 0000028 → digit-control 1 (Luhn sum over doubled odd positions +
        # even positions = 9).
        "B00010157",
        # body 1234567 → digit-control 4.
        "B00015016",
        "E00015008",
        "H00015008",
    )

    for value in values:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == value


def test_validate_spanish_tax_id_accepts_cif_letter_control(_authority_scope: PinnedAuthorityOperation) -> None:
    """CIF leaders in PQRSNW must require a letter control from the control table.

    ``K`` is excluded: it is a current-spec natural-person NIF prefix, not a
    CIF kind letter (see ``cadrumo.core.identity._currentize klm nif validation``).
    """
    values = (
        # body 1234567 → letter-control 'D' ("JABCDEFGHI"[4]).
        "P0001500H",
        "Q0001500H",
        "R0001500H",
        "S0001500H",
        "N0001500H",
        "W0001500H",
    )

    for value in values:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == value


def test_validate_spanish_tax_id_refuses_abeh_letter_form(_authority_scope: PinnedAuthorityOperation) -> None:
    """An ABEH CIF carries a digit control, and only a digit control.

    AEAT partitions the CIF kind letters three ways, and ``A``/``B``/``E``/``H``
    are the digit-only class. The letter form of the same checksum is a
    different kind's spelling, so accepting it here admits an identifier the
    sede refuses -- with the declaration already built around it.

    This test asserted the opposite until the two identity validators were
    merged: one of them carried its own leader policy that read ABEH as mixed,
    contradicting its own module docstring.
    """
    assert validate_runtime_spanish_tax_id("B00015016", authority=_authority_scope) == "B00015016"

    with pytest.raises(IdentityError) as excinfo:
        validate_runtime_spanish_tax_id("B1234567D", authority=_authority_scope)
    assert excinfo.value.translated_message == "errors.identity.cif_check_digit_mismatch"
    assert excinfo.value.context == {"kind": "B", "expected": "4", "got": "D"}


def test_validate_spanish_tax_id_rejects_invalid_checksum(_authority_scope: PinnedAuthorityOperation) -> None:
    """Invalid checksum characters must raise ``IdentityError``.

    The inputs route through NIF / NIE / CIF-digit / CIF-letter validators
    which each emit a checksum-specific message. The shared ``checksum`` keyword
    is in every branch's raise message; the match= ensures the failure is a
    checksum rejection rather than a shape regex miss.
    """
    values = (
        "12345678A",
        "X1234567A",
        "Z1234567A",
        "B00000280",
        "K1234567A",
    )

    for value in values:
        with pytest.raises(IdentityError, match=r"checksum"):
            validate_runtime_spanish_tax_id(value, authority=_authority_scope)


def test_validate_spanish_tax_id_rejects_malformed_shapes(_authority_scope: PinnedAuthorityOperation) -> None:
    """Blank, short, long, and non-alphanumeric inputs must be rejected.

    Every shape-level rejection in the tax-id pipeline emits a
    message prefixed with ``tax identifier`` (blank / wrong length /
    unrecognised leader). The match= ensures the failure is a
    shape-level rejection, not a checksum failure.
    """
    for value in ("", "12345", "12345678ZA", "?23456781"):
        with pytest.raises(IdentityError, match=r"tax identifier"):
            validate_runtime_spanish_tax_id(value, authority=_authority_scope)


def test_validate_spanish_tax_id_strips_common_separators(_authority_scope: PinnedAuthorityOperation) -> None:
    """NIF/NIE/CIF inputs commonly carry dots or hyphens and must be normalised."""
    cases = (
        ("12.345.678-Z", "12345678Z"),
        (" 12-345-678-Z ", "12345678Z"),
        ("B-00015016", "B00015016"),
        ("X.0001500.M", "X0001500M"),
    )

    for value, expected in cases:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == expected, value


def test_validate_spanish_tax_id_strips_es_iva_prefix(_authority_scope: PinnedAuthorityOperation) -> None:
    """Spanish IDs carrying the intra-EU ES prefix must validate equivalently."""
    cases = (
        ("ESB00015016", "B00015016"),
        ("es-b-00015016", "B00015016"),
        ("ES 12345678Z", "12345678Z"),
    )

    for value, expected in cases:
        assert validate_runtime_spanish_tax_id(value, authority=_authority_scope) == expected, value


def test_validate_iva_number_strips_dot_separators(_authority_scope: PinnedAuthorityOperation) -> None:
    """Non-ES IVA numbers frequently carry dot separators and must be normalised."""
    cases = (
        ("BE 0123.456.789", "BE", "BE0123456789"),
        ("FR.12.345.678.901", "FR", "FR12345678901"),
    )

    for value, country, expected in cases:
        assert validate_iva_number(value, country, authority=_authority_scope) == expected, (value, country)


def test_validate_iva_number_accepts_expected_prefixes(_authority_scope: PinnedAuthorityOperation) -> None:
    """Country-prefixed IVA bodies must pass the shape check."""
    cases = (
        ("DE123456789", "DE", "DE123456789"),
        ("FR12345678901", "FR", "FR12345678901"),
        (" de 123456789 ", "de", "DE123456789"),
    )

    for value, country, expected in cases:
        assert validate_iva_number(value, country, authority=_authority_scope) == expected, (value, country)


def test_validate_iva_number_rejects_bad_shapes(_authority_scope: PinnedAuthorityOperation) -> None:
    """Missing or mismatched prefix and out-of-range bodies are rejected.

    Every IVA-number rejection message begins with ``IVA number``;
    the prefix-mismatch and body-shape branches both share the
    keyword so the match= pins rejection by the IVA shape gate
    rather than any unrelated InvoiceValidationError.
    """
    cases = (
        ("123456789", "DE"),
        ("FR12345678901", "DE"),
        ("DE12", "DE"),
        ("DE123456789123456789123", "DE"),
        ("DE!!!456789", "DE"),
    )

    for value, country in cases:
        with pytest.raises(InvoiceValidationError, match=r"IVA number"):
            validate_iva_number(value, country, authority=_authority_scope)


def test_validate_country_code_normalises() -> None:
    """ISO-3166 alpha-2 codes must be trimmed and uppercased."""
    cases = (
        ("ES", "ES"),
        (" de ", "DE"),
        ("FR", "FR"),
    )

    for value, expected in cases:
        assert validate_country_code(value) == expected, value


def test_validate_country_code_rejects_invalid_shapes() -> None:
    """Non-2-letter or non-alphabetic country codes are rejected."""
    for value in ("", "E", "ESP", "E3"):
        with pytest.raises(InvoiceValidationError, match=r"country code must be an ISO-3166 alpha-2 value"):
            validate_country_code(value)


def test_validate_iva_number_accepts_wellformed_per_country(_authority_scope: PinnedAuthorityOperation) -> None:
    """A NIF-IVA matching its Member State's published structure is accepted.

    The Greek case proves the ISO/IVA-prefix mismatch is handled: country
    ``GR`` accepts an ``EL``-prefixed number.
    """
    cases = (
        ("DE123456789", "DE", "DE123456789"),
        ("FR12345678901", "FR", "FR12345678901"),
        ("IT12345678901", "IT", "IT12345678901"),
        ("NL123456789B01", "NL", "NL123456789B01"),
        ("AT U12345678", "AT", "ATU12345678"),
        ("IE 1234567T", "IE", "IE1234567T"),
        ("EL123456789", "GR", "EL123456789"),
        ("XI123456789", "XI", "XI123456789"),
    )

    for value, country, expected in cases:
        assert validate_iva_number(value, country, authority=_authority_scope) == expected, (value, country)


def test_validate_iva_number_rejects_malformed_eu_with_instructive_message(
    _authority_scope: PinnedAuthorityOperation,
) -> None:
    """A structurally malformed EU NIF-IVA is refused naming the country and format."""
    cases = (
        ("DE12345678", "DE", "Germany"),  # 8 digits, needs 9 — the round-18 defect case
        ("IT1234567890", "IT", "Italy"),  # 10 digits, needs 11
        ("NL123456789012", "NL", "Netherlands"),  # missing mandatory B block
        ("FR1234567890", "FR", "France"),  # body too short
        ("EL12345678", "GR", "Greece"),  # 8 digits, needs 9
        ("BE9123456789", "BE", "Belgium"),  # first digit must be 0 or 1
    )

    for value, country, country_name in cases:
        with pytest.raises(InvoiceValidationError) as excinfo:
            validate_iva_number(value, country, authority=_authority_scope)
        message = str(excinfo.value)
        assert "IVA number" in message, (value, country)
        assert country_name in message, (value, country)
        # The refusal must name the expected structure, not a bare "invalid".
        assert "expected" in message, (value, country)


def test_validate_iva_number_non_eu_falls_back_to_generic_shape(_authority_scope: PinnedAuthorityOperation) -> None:
    """Non-EU counterparties carry no published NIF-IVA pattern and use the generic check."""
    cases = (
        ("US123456789", "US", "US123456789"),  # non-EU: generic prefix + body check
        ("CH-12345678", "CH", "CH12345678"),  # Switzerland, non-EU
        ("GB123456789", "GB", "GB123456789"),  # post-Brexit GB has no EU NIF-IVA pattern
    )

    for value, country, expected in cases:
        assert validate_iva_number(value, country, authority=_authority_scope) == expected, (value, country)


def test_validate_iva_number_non_eu_generic_still_rejects_bad_shape(_authority_scope: PinnedAuthorityOperation) -> None:
    """The generic non-EU fallback still rejects a missing prefix or an out-of-range body."""
    with pytest.raises(InvoiceValidationError, match=r"IVA number"):
        validate_iva_number("123456789", "US", authority=_authority_scope)  # no US prefix
    with pytest.raises(InvoiceValidationError, match=r"IVA number"):
        validate_iva_number("USxx", "US", authority=_authority_scope)  # body too short


def test_every_eu_member_state_except_spain_has_a_nif_iva_format(
    operation: PinnedAuthorityOperation,
) -> None:
    """The format table covers every EU Member State (Greece via EL), excluding Spain.

    Anchored to :class:`cadrumo.domain.iva.EUMemberState` so a future Member State
    addition or withdrawal fails this gate until the central table is updated.
    Spain is intentionally absent — Spanish identifiers use the checksum
    validator, not a structural pattern.
    """
    catalogue = resolve_eu_member_state_catalogue(effective_date=date(2025, 1, 1), authority=operation)
    spain = catalogue.require("es")
    for member in catalogue.choices:
        if member == spain:
            assert resolve_nif_iva_catalogue(authority=operation).prefix_for_country(member.value) is None
            continue
        prefix = resolve_nif_iva_catalogue(authority=operation).prefix_for_country(member.value.upper())
        assert prefix is not None, f"no NIF-IVA prefix resolves for EU member {member.value}"
        assert nif_iva_format_for_country(member.value, authority=operation) is not None, (
            f"no NIF-IVA format resolves for EU member {member.value} ({prefix.value})"
        )
