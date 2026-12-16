"""M210 IRNR silent-under-declaration verification advisory tests.

Covers the ``modelo-210-2025-rendimientos-integros-implica-base-imponible``
ADVISORY guard appended alongside the pre-existing
``m210-representante-fiscal-required`` BLOCKING_RULE predicate (left
untouched). The general / UE-EEE branch's ``base_imponible`` is computed
from ``rendimientos_integros`` via the ``m210-base-imponible-2025`` formula;
a positive ``rendimientos_integros`` with a zero ``base_imponible`` is
unexpected on that branch and must surface a non-blocking advisory rather
than silently granting ``VERIFICADO_COMPLETO``, per no-silent-under-declaration.

Also covers the ``modelo-210-2025-inmobiliaria-implica-base-imponible``
ADVISORY guard (the m210 categorical-conditional predicate decision): the
inmobiliaria branch's silent-zero risk is gated on a categorical equality
(``tipo_renta == "inmobiliaria"``), evaluated against the operator-entered
raw text value rather than the Decimal casilla_values projection.

Also covers the ``modelo-210-2025-ue-residente-requiere-residencia-ue-eee``
ADVISORY guard: ``tipo_renta == "ue_residente"`` (the TRLIRNR Art 25.1.a
reduced-rate election) is cross-checked against the profile's derived
``ue_eee_status``, so a non-EU/EEA filer self-declaring the reduced 19
percent rate is prompted to confirm eligibility rather than silently
filing at a rate reserved for EU/EEE residents.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.application.modelo.tests.verification_substance_fixtures import workflow_profile
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.contribuyente.renta_codes import FiscalResidency
from cadrumo.domain.deadlines.models import IVARegime

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_verification import VerificationPredicateDefinition
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_revision
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity
from ..verification_predicates import evaluate_verification_predicates

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_PREDICATE_ID = "modelo-210-2025-rendimientos-integros-implica-base-imponible"
_INMOBILIARIA_PREDICATE_ID = "modelo-210-2025-inmobiliaria-implica-base-imponible"
_UE_RESIDENTE_PREDICATE_ID = "modelo-210-2025-ue-residente-requiere-residencia-ue-eee"
_RENDIMIENTOS_INTEGROS: CasillaId = validated_casilla_id(
    "rendimientos_integros",
    surface="test_verification_m210_advisory",
)
_BASE_IMPONIBLE: CasillaId = validated_casilla_id(
    "base_imponible",
    surface="test_verification_m210_advisory",
)
_ON = date(filing_year_envelope().horizon, 12, 31)
_TIPO_RENTA: CasillaId = validated_casilla_id(
    "tipo_renta",
    surface="test_verification_m210_advisory",
)


def _m210_advisory_predicate() -> VerificationPredicateDefinition:
    """Load the shipped M210 base-imponible silent-under-declaration advisory."""
    revision = published_revision("210", "2025")
    predicate = next(p for p in revision.verification_predicates if p.predicate_id == _PREDICATE_ID)
    assert predicate.finding_kind == "ADVISORY"
    assert predicate.expression == 'implies_nonzero(["rendimientos_integros", "base_imponible"])'
    return predicate


def test_m210_representante_fiscal_predicate_is_preserved_alongside_advisory() -> None:
    """The pre-existing BLOCKING_RULE representante-fiscal predicate stays untouched."""
    revision = published_revision("210", "2025")
    representante_fiscal = next(
        p for p in revision.verification_predicates if p.predicate_id == "m210-representante-fiscal-required"
    )
    assert representante_fiscal.finding_kind == "BLOCKING_RULE"
    assert representante_fiscal.expression == (
        'profile_field_required("representante_fiscal_nif", "non_resident_irnr_non_eea")'
    )
    assert "trlirnr-rdleg-5-2004:art-10" in tuple(str(r) for r in representante_fiscal.legal_refs)


def test_m210_advisory_ships_with_art_24_grounding() -> None:
    """The new advisory cites TRLIRNR art. 24 (base imponible determination)."""
    predicate = _m210_advisory_predicate()
    assert "trlirnr-rdleg-5-2004:art-24" in tuple(str(r) for r in predicate.legal_refs)


def test_m210_advisory_fires_when_rendimientos_positive_but_base_zero() -> None:
    """Positive rendimientos_integros with zero base_imponible surfaces a warning advisory."""
    predicate = _m210_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {
        _RENDIMIENTOS_INTEGROS: Decimal("5000.00"),
        _BASE_IMPONIBLE: Decimal("0"),
    }

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert findings[0].severity is ModeloVerificationFindingSeverity.WARNING
    assert "trlirnr-rdleg-5-2004:art-24" in findings[0].legal_refs


def test_m210_advisory_silent_when_base_imponible_present() -> None:
    """Positive rendimientos_integros and positive base_imponible satisfy the implication."""
    predicate = _m210_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {
        _RENDIMIENTOS_INTEGROS: Decimal("5000.00"),
        _BASE_IMPONIBLE: Decimal("4500.00"),
    }

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )
    assert findings == []


def test_m210_advisory_silent_when_no_rendimientos() -> None:
    """Zero or negative rendimientos_integros holds the implication trivially."""
    predicate = _m210_advisory_predicate()

    explicit_zero: dict[CasillaId, Decimal] = {
        _RENDIMIENTOS_INTEGROS: Decimal("0"),
        _BASE_IMPONIBLE: Decimal("0"),
    }
    negative: dict[CasillaId, Decimal] = {
        _RENDIMIENTOS_INTEGROS: Decimal("-100.00"),
        _BASE_IMPONIBLE: Decimal("0"),
    }
    absent: dict[CasillaId, Decimal] = {}

    with bundled_indexed_authority().operation() as operation:
        assert (
            evaluate_verification_predicates((predicate,), explicit_zero, workflow_profile(), operation=operation) == []
        )
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), negative, workflow_profile(), operation=operation) == []
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), absent, workflow_profile(), operation=operation) == []


def _m210_inmobiliaria_advisory_predicate() -> VerificationPredicateDefinition:
    """Load the shipped M210 inmobiliaria-branch categorical-conditional advisory."""
    revision = published_revision("210", "2025")
    predicate = next(p for p in revision.verification_predicates if p.predicate_id == _INMOBILIARIA_PREDICATE_ID)
    assert predicate.finding_kind == "ADVISORY"
    assert predicate.expression == ('casilla_equals_implies_nonzero(["tipo_renta", "inmobiliaria", "base_imponible"])')
    return predicate


def test_m210_inmobiliaria_advisory_ships_with_art_13_1_h_grounding() -> None:
    """The inmobiliaria advisory cites TRLIRNR art. 13.1.h (imputed Spanish-source income)."""
    predicate = _m210_inmobiliaria_advisory_predicate()
    legal_refs = tuple(str(r) for r in predicate.legal_refs)
    assert "trlirnr-rdleg-5-2004:art-13.1.h" in legal_refs
    assert "trlirnr-rdleg-5-2004:art-24" in legal_refs


def test_m210_inmobiliaria_advisory_fires_when_tipo_renta_inmobiliaria_and_base_zero() -> None:
    """tipo_renta == "inmobiliaria" with a zero base_imponible surfaces a warning advisory."""
    predicate = _m210_inmobiliaria_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {_BASE_IMPONIBLE: Decimal("0")}
    text_values: dict[CasillaId, str] = {_TIPO_RENTA: "inmobiliaria"}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), text_values, operation=operation
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert findings[0].severity is ModeloVerificationFindingSeverity.WARNING
    assert "trlirnr-rdleg-5-2004:art-13.1.h" in findings[0].legal_refs


def test_m210_inmobiliaria_advisory_silent_when_base_imponible_present() -> None:
    """tipo_renta == "inmobiliaria" with a positive base_imponible satisfies the implication."""
    predicate = _m210_inmobiliaria_advisory_predicate()
    casilla_values: dict[CasillaId, Decimal] = {_BASE_IMPONIBLE: Decimal("2200.50")}
    text_values: dict[CasillaId, str] = {_TIPO_RENTA: "inmobiliaria"}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), text_values, operation=operation
        )
    assert findings == []


def test_m210_inmobiliaria_advisory_silent_when_tipo_renta_is_not_inmobiliaria() -> None:
    """A non-inmobiliaria tipo_renta holds the implication trivially regardless of base_imponible."""
    predicate = _m210_inmobiliaria_advisory_predicate()

    general_zero_base: dict[CasillaId, Decimal] = {_BASE_IMPONIBLE: Decimal("0")}
    general_text: dict[CasillaId, str] = {_TIPO_RENTA: "general"}
    no_text_values: dict[CasillaId, Decimal] = {_BASE_IMPONIBLE: Decimal("0")}

    with bundled_indexed_authority().operation() as operation:
        assert (
            evaluate_verification_predicates(
                (predicate,), general_zero_base, workflow_profile(), general_text, operation=operation
            )
            == []
        )
    # No text_values at all (tipo_renta unresolved) also holds trivially.
    with bundled_indexed_authority().operation() as operation:
        assert (
            evaluate_verification_predicates((predicate,), no_text_values, workflow_profile(), operation=operation)
            == []
        )


def _non_eea_irnr_profile() -> TaxpayerProfile:
    """A NON_RESIDENT_IRNR profile whose country of fiscal residence is outside the EU/EEA."""
    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=IVARegime("GENERAL"),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence="AR",
        representante_fiscal_nif="12345678Z",
        representante_fiscal_nombre="Test Representative",
    )


def _eea_irnr_profile() -> TaxpayerProfile:
    """A NON_RESIDENT_IRNR profile whose country of fiscal residence IS an EU/EEA member."""
    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=IVARegime("GENERAL"),
        fiscal_residency=FiscalResidency.from_registry("non_resident_irnr"),
        country_of_fiscal_residence="DE",
    )


def _m210_ue_residente_advisory_predicate() -> VerificationPredicateDefinition:
    """Load the shipped M210 ue_residente / EU-EEE residence cross-check advisory."""
    revision = published_revision("210", "2025")
    predicate = next(p for p in revision.verification_predicates if p.predicate_id == _UE_RESIDENTE_PREDICATE_ID)
    assert predicate.finding_kind == "ADVISORY"
    assert predicate.expression == (
        'casilla_equals_implies_profile_flag(["tipo_renta", "ue_residente", "ue_eee_status"])'
    )
    return predicate


def test_m210_ue_residente_advisory_ships_with_art_25_1_a_grounding() -> None:
    """The ue_residente residence advisory cites TRLIRNR art. 25.1.a (the EU/EEA reduced rate)."""
    predicate = _m210_ue_residente_advisory_predicate()
    assert "trlirnr-rdleg-5-2004:art-25.1.a" in tuple(str(r) for r in predicate.legal_refs)


def test_m210_ue_residente_advisory_fires_when_country_is_not_eu_eea(operation: PinnedAuthorityOperation) -> None:
    """tipo_renta == "ue_residente" with a non-EU/EEA declared country surfaces a warning advisory."""
    predicate = _m210_ue_residente_advisory_predicate()
    profile = _non_eea_irnr_profile()
    assert profile.ue_eee_status_on(_ON, authority=operation) is False
    text_values: dict[CasillaId, str] = {_TIPO_RENTA: "ue_residente"}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), {}, profile, text_values, fact_date=_ON, operation=operation
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert findings[0].severity is ModeloVerificationFindingSeverity.WARNING
    assert "trlirnr-rdleg-5-2004:art-25.1.a" in findings[0].legal_refs


def test_m210_ue_residente_advisory_silent_when_country_is_eu_eea(operation: PinnedAuthorityOperation) -> None:
    """tipo_renta == "ue_residente" with an EU/EEA declared country satisfies the implication."""
    predicate = _m210_ue_residente_advisory_predicate()
    profile = _eea_irnr_profile()
    assert profile.ue_eee_status_on(_ON, authority=operation) is True
    text_values: dict[CasillaId, str] = {_TIPO_RENTA: "ue_residente"}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), {}, profile, text_values, fact_date=_ON, operation=operation
        )
    assert findings == []


def test_m210_ue_residente_advisory_silent_when_tipo_renta_is_not_ue_residente() -> None:
    """A non-ue_residente tipo_renta holds the implication trivially regardless of residence."""
    predicate = _m210_ue_residente_advisory_predicate()
    profile = _non_eea_irnr_profile()

    general_text: dict[CasillaId, str] = {_TIPO_RENTA: "general"}
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), {}, profile, general_text, operation=operation) == []
    # No text_values at all (tipo_renta unresolved) also holds trivially.
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), {}, profile, operation=operation) == []
