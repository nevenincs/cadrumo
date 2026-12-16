"""The domain NIF-IVA authority drives redaction of prefixed identities.

This contract belongs beside the dated country-format registry: core owns only
the structural token and normalisation mechanics, while the domain owns the
per-country admission policy.
"""

from __future__ import annotations

from typing import override

import pytest

from .....core.identity.documents import IdentityError, validate_identity
from .....core.redaction.rules import redact_for_cli_output, redact_for_log
from .....core.redaction.tax_identity_admission import bind_tax_identity_admission
from ..authority import PinnedAuthorityOperation
from ..facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from ..governed_fact_scope import GovernedFactSource, governed_facts_in_scope, validating_governed_facts
from ..nif_iva_catalogue import nif_iva_format_for_country
from ..schema_references import TemporalSupportEnvelope
from ..tax_id_format import runtime_tax_id_format
from ..tax_identity_admission import RegistryTaxIdentityAdmission

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_REDACTED_MARKER = "sha256:"

_SHIPPED_COUNTRIES = (
    "AT",
    "BE",
    "BG",
    "CY",
    "CZ",
    "DE",
    "DK",
    "EE",
    "FI",
    "FR",
    "HR",
    "HU",
    "IE",
    "IT",
    "LT",
    "LU",
    "LV",
    "MT",
    "NL",
    "PL",
    "PT",
    "RO",
    "SE",
    "SI",
    "SK",
    "XI",
    "GR",
)

_ES_PREFIXED = "ESB00015016"
_ES_BARE = "B00015016"


def _redacts(value: str) -> bool:
    """Return whether both operator-facing funnels remove *value*."""
    line = f"counterparty {value} declared"
    cli = redact_for_cli_output(line)
    log = redact_for_log(line)
    assert (value in cli) == (value in log), f"the two funnels disagree about {value!r}"
    return _REDACTED_MARKER in cli and value not in cli


def test_the_shipped_example_corpus_is_populated() -> None:
    assert len(_SHIPPED_COUNTRIES) >= 20, _SHIPPED_COUNTRIES


@pytest.mark.parametrize("country", _SHIPPED_COUNTRIES)
def test_every_shipped_member_state_number_is_redacted(country: str, operation: PinnedAuthorityOperation) -> None:
    spec = nif_iva_format_for_country(country, authority=operation)
    assert spec is not None, f"no NIF-IVA format resolved for {country}"
    assert _redacts(spec.example), f"{country} example {spec.example!r} survived the funnel"


def test_the_spanish_prefixed_spelling_is_redacted_like_its_bare_form() -> None:
    assert _redacts(_ES_BARE)
    assert _redacts(_ES_PREFIXED)


def test_a_prefixed_spanish_identifier_failing_its_check_character_is_not_an_identity(
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(IdentityError):
        validate_identity("B99999999", runtime_tax_id_format(authority=operation))

    assert not _redacts("ESB99999999")


@pytest.mark.parametrize(
    "ordinary",
    [
        "INVOICE2026",
        "XX12345678",
        "Factura",
        "DE00",
        "REF20260311",
        "ES",
        "SHA256ABCDEF12",
    ],
)
def test_ordinary_output_survives_the_wide_scan(ordinary: str) -> None:
    assert not _redacts(ordinary), f"{ordinary!r} is not a tax identity and must reach the operator"


def test_a_prefix_naming_no_member_state_admits_nothing(operation: PinnedAuthorityOperation) -> None:
    assert nif_iva_format_for_country("XX", authority=operation) is None
    assert not _redacts("XX123456789")


@pytest.mark.parametrize(
    "document_reference",
    [
        "FAC-2024-0007",
        "INV-2024-0007",
        "EXP-2024-000123",
        "F-2026/0142",
        "FA-24-0007",
        # A real Member State prefix whose digits do not follow Sweden's format.
        "SE-2026-000412",
    ],
)
def test_a_separator_bearing_document_reference_survives_the_prefixed_arm(document_reference: str) -> None:
    """Invoice, expediente and batch numbers are document references, not identities.

    The scan joins letters and digits across separators, so each of these reaches
    the prefixed arm; only the per-State format may admit it, and none matches.
    """
    assert not _redacts(document_reference), f"{document_reference!r} is a document reference"


@pytest.mark.parametrize(
    "printed_identity",
    ["SE 556677889901", "SE556677889901", "FR12345678901", "DE123456789", "ESB00015016"],
)
def test_a_member_state_number_is_still_redacted_beside_those_references(printed_identity: str) -> None:
    assert _redacts(printed_identity), f"{printed_identity!r} is a tax identity and must not reach the operator"


@pytest.mark.parametrize("printed_identity", ["SE556677889901", "SE 556677889901", "ESB00015016"])
def test_without_an_answering_authority_a_member_state_number_is_still_redacted(printed_identity: str) -> None:
    """The fail-safe half of the contract: an unanswered gate hashes rather than leaks.

    With no admission bound the prefixed arm falls back to lexical shape, which
    over-redacts document references by design. That fallback must never be
    narrowed to fix over-redaction, because a real number would then leak
    wherever the authority is unavailable.
    """
    with bind_tax_identity_admission(None):
        assert _redacts(printed_identity), f"{printed_identity!r} leaked with the admission gate suspended"


class _AuthorityWithoutComponents:
    """An authority whose store holds none of the queried components.

    It fails the way the published store does for a component its generation
    does not carry, which is what a partial fixture registry presents.
    """

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        raise LookupError(f"authority component governed_fact/{query.fact_id} is unavailable")

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        raise LookupError("authority component support envelope is unavailable")


@pytest.mark.parametrize("printed_identity", ["SE556677889901", "FR12345678901", "ESB00015016"])
def test_an_authority_missing_the_catalogue_over_redacts_without_raising(printed_identity: str) -> None:
    """A partial authority is unbound for admission, so the lexical fail-safe hashes."""
    admission = RegistryTaxIdentityAdmission()
    with validating_governed_facts(_AuthorityWithoutComponents()):
        assert admission.admits_nif_iva(printed_identity) is None
        assert _redacts(printed_identity), f"{printed_identity!r} leaked when the catalogue was unavailable"


@pytest.mark.parametrize("candidate", ["SIGN", "CODE", "NO", "XI", "", "ALPHABETIC"])
def test_no_digit_candidate_refuses_without_querying_authority(candidate: str) -> None:
    class UnexpectedCatalogueLookup(_AuthorityWithoutComponents):
        @override
        def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
            raise AssertionError("alphabetic candidate attempted authority lookup")

    with validating_governed_facts(UnexpectedCatalogueLookup()):
        assert RegistryTaxIdentityAdmission().admits_nif_iva(candidate) is False


@pytest.mark.parametrize("candidate", ["RO12", "XIGD003", "XIHA003"])
def test_short_governed_digit_formats_remain_admitted_and_redacted(
    candidate: str, operation: PinnedAuthorityOperation
) -> None:
    spec = nif_iva_format_for_country(candidate[:2], authority=operation)
    assert spec is not None
    assert spec.pattern.fullmatch(candidate) is not None
    assert RegistryTaxIdentityAdmission().admits_nif_iva(candidate) is True
    assert _redacts(candidate)


def test_unicode_decimal_digits_still_reach_the_governed_format(operation: PinnedAuthorityOperation) -> None:
    candidate = "RO\u0661\u0662"
    spec = nif_iva_format_for_country("RO", authority=operation)
    assert spec is not None
    assert spec.pattern.fullmatch(candidate) is not None
    assert RegistryTaxIdentityAdmission().admits_nif_iva(candidate) is True


def test_nondecimal_digit_keeps_the_unavailable_authority_answer() -> None:
    with validating_governed_facts(_AuthorityWithoutComponents()):
        assert RegistryTaxIdentityAdmission().admits_nif_iva("RO²") is None


class _CountingAuthority:
    """Answer from the operation's published authority and count the fact queries it served."""

    def __init__(self, inner: GovernedFactSource) -> None:
        self.inner = inner
        self.queries = 0

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        self.queries += 1
        return self.inner.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self.inner.supported_filing_years()


def _published() -> GovernedFactSource:
    published = governed_facts_in_scope()
    assert published is not None, "the operation fixture scopes the published authority"
    return published


def test_one_authority_resolves_the_catalogue_once_for_every_later_candidate() -> None:
    """Nearly every log line asks the gate, so the catalogue is resolved once per authority, not per line."""
    admission = RegistryTaxIdentityAdmission()
    counting = _CountingAuthority(_published())
    with validating_governed_facts(counting):
        assert admission.admits_nif_iva("SE556677889901") is True
        resolved = counting.queries
        assert resolved > 0
        assert admission.admits_nif_iva("FR12345678901") is True
        assert admission.admits_nif_iva("TASK1") is False
        assert admission.admits_spanish_identity("B00015016") is True
        spanish = counting.queries
        assert admission.admits_spanish_identity("B99999999") is False
    assert counting.queries == spanish > resolved


def test_another_authority_is_asked_afresh() -> None:
    admission = RegistryTaxIdentityAdmission()
    first, second = _CountingAuthority(_published()), _CountingAuthority(_published())
    with validating_governed_facts(first):
        assert admission.admits_nif_iva("SE556677889901") is True
    with validating_governed_facts(second):
        assert admission.admits_nif_iva("SE556677889901") is True
    assert first.queries > 0
    assert second.queries > 0


@pytest.mark.parametrize(
    "candidate", ["SE556677889901", "FR12345678901", "RO12", "XI123456789", "XX123456789", "TASK1", "SE2026000412"]
)
def test_a_held_answer_is_the_answer_a_fresh_gate_gives(candidate: str) -> None:
    held = RegistryTaxIdentityAdmission()
    held.admits_nif_iva("DE123456789")
    assert held.admits_nif_iva(candidate) == RegistryTaxIdentityAdmission().admits_nif_iva(candidate)
