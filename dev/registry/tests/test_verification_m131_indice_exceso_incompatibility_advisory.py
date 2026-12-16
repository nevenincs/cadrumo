"""Modelo 131 2025 índice corrector de exceso (b.3) incompatibility advisory tests.

Covers the ``modelo-131-2025-modulos-indice-exceso-incompatible-*`` ADVISORY
guards shipped on the 2025 revision. Orden HAC/1347/2024, Anexo II,
instrucción 2.3 fixes two binding incompatibility rules the índice-exceso
formula (``m131_resolve_modulos_indice_exceso``,
``cmodulos-epigrafe__cmodulos-rendimiento-neto-actividad.toml``) applies unconditionally, without cross-checking
either:

- "En ningún caso será aplicable el índice corrector para empresas de pequeña
  dimensión (b.1) a las actividades para las que están previstos los índices
  correctores especiales enumerados en las letras a.2), a.3), a.4) y a.5)."
- "Cuando resulte aplicable el índice corrector para empresas de pequeña
  dimensión (b.1) no se aplicará el índice corrector de exceso (b.3)."

Two of the tabled epígrafes in ``m131-modulos-cuantia-exceso-2025`` carry a
documented índice especial: "721.2" (transporte por autotaxis, letra a.2) and
"722" (transporte de mercancías por carretera / servicios de mudanzas, letra
a.4). A preparer whose actividad qualifies for the especial índice — and
therefore, per the incompatibility chain, is excluded from b.1 and
consequently from b.3 too — silently gets an índice-exceso adjustment the
engine cannot itself rule out (no-silent-under-declaration). Both guards are
non-blocking ADVISORY findings: the índice-exceso chain feeds only the
internal-only ``modulos-rendimiento-neto-actividad`` reference casilla, never
the filed casilla 01, so the gate prompts a review rather than refusing the
draft.

See Also:
    :mod:`~domain.calculations.registry._formula_runtime_m131`
        M131 módulos runtime evaluator whose índice-exceso path this advisory
        guards.
    :func:`~application.modelo._verification_actions.evaluate_verification_predicates`
        Application verification entry point that emits the advisory finding.
    :func:`~application.modelo._verification_actions.evaluate_advisory_predicate_fires`
        Predicate helper exercised directly by the focused firing cases.
    ``src/cadrumo/_data/registry/aeat/modelos/131/revisions/2024/verification_predicates/``
        Registry-authored advisory predicate declarations under test. The 2025
        edition states no predicates of its own and resolves them from this
        storage baseline.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from cadrumo.application.modelo.verification_predicates import (
    evaluate_advisory_predicate_fires,
    evaluate_verification_predicates,
)
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority, bundled_indexed_authority
from cadrumo.domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity

from .m131_incompatibility_advisory_support import (
    assert_incompatibility_predicates_ship,
    predicate_by_id,
    taxpayer_profile,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("governed_fact_scope")]

_CASILLA_EPIGRAFE: CasillaId = validated_casilla_id(
    "modulos-epigrafe",
    surface="test_verification_m131_indice_exceso_incompatibility_advisory",
)
_CASILLA_MINORADO: CasillaId = validated_casilla_id(
    "modulos-rendimiento-neto-minorado",
    surface="test_verification_m131_indice_exceso_incompatibility_advisory",
)
_CASILLA_MODULOS: CasillaId = validated_casilla_id(
    "modulos-rendimiento-neto-modulos",
    surface="test_verification_m131_indice_exceso_incompatibility_advisory",
)

_AUTOTAXI_PREDICATE_ID = "modelo-131-2025-modulos-indice-exceso-incompatible-autotaxi"
_MERCANCIAS_PREDICATE_ID = "modelo-131-2025-modulos-indice-exceso-incompatible-mercancias"
_ALL_PREDICATE_IDS = (_AUTOTAXI_PREDICATE_ID, _MERCANCIAS_PREDICATE_ID)

_AUTOTAXI_EXPRESSION = (
    'casilla_equals_implies_diverges(["modulos-epigrafe", "721.2", '
    '"modulos-rendimiento-neto-minorado", "modulos-rendimiento-neto-modulos"])'
)
_MERCANCIAS_EXPRESSION = (
    'casilla_equals_implies_diverges(["modulos-epigrafe", "722", '
    '"modulos-rendimiento-neto-minorado", "modulos-rendimiento-neto-modulos"])'
)
_INDICE_EXCESO_CASES = (
    (_AUTOTAXI_EXPRESSION, "721.2"),
    (_MERCANCIAS_EXPRESSION, "722"),
)


def test_incompatibility_predicates_ship_on_the_modulos_orden_revision() -> None:
    """Both incompatibility predicates exist, are ADVISORY, and cite the Anexo II grounding."""
    assert_incompatibility_predicates_ship(_ALL_PREDICATE_IDS)


def test_advisory_fires_when_epigrafe_matches_and_indice_exceso_activated(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """Índice-exceso adjustment on a tabled especial-índice epígrafe fires the advisory."""
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("40000.00"),
        _CASILLA_MODULOS: Decimal("40858.12"),
    }

    for expression, epigrafe in _INDICE_EXCESO_CASES:
        text_values: dict[CasillaId, str] = {_CASILLA_EPIGRAFE: epigrafe}
        assert (
            evaluate_advisory_predicate_fires(expression, values, text_values, authority=governed_fact_scope) is True
        ), epigrafe


def test_advisory_does_not_fire_when_indice_exceso_not_activated(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """No divergence (minorado below the cuantía threshold) never fires, even on the flagged epígrafes."""
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("10000.00"),
        _CASILLA_MODULOS: Decimal("10000.00"),
    }

    for expression, epigrafe in _INDICE_EXCESO_CASES:
        text_values: dict[CasillaId, str] = {_CASILLA_EPIGRAFE: epigrafe}
        assert (
            evaluate_advisory_predicate_fires(expression, values, text_values, authority=governed_fact_scope) is False
        ), epigrafe


def test_advisory_does_not_fire_for_non_especial_epigrafe(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    """A tabled epígrafe with no documented índice especial (e.g. cafetería 672.1) never fires."""
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("40000.00"),
        _CASILLA_MODULOS: Decimal("40858.12"),
    }
    text_values: dict[CasillaId, str] = {_CASILLA_EPIGRAFE: "672.1"}

    for expression, epigrafe in _INDICE_EXCESO_CASES:
        assert (
            evaluate_advisory_predicate_fires(expression, values, text_values, authority=governed_fact_scope) is False
        ), epigrafe


def test_advisory_does_not_fire_when_epigrafe_absent(governed_fact_scope: ValidatedRegistryAuthority) -> None:
    """An absent epígrafe text value never fires (no antecedent match)."""
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("40000.00"),
        _CASILLA_MODULOS: Decimal("40858.12"),
    }

    for expression, epigrafe in _INDICE_EXCESO_CASES:
        assert evaluate_advisory_predicate_fires(expression, values, authority=governed_fact_scope) is False, epigrafe


def test_autotaxi_and_mercancias_predicates_are_mutually_scoped(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """The autotaxi predicate does not fire for the mercancías epígrafe and vice versa."""
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("40000.00"),
        _CASILLA_MODULOS: Decimal("40858.12"),
    }
    assert (
        evaluate_advisory_predicate_fires(
            _AUTOTAXI_EXPRESSION, values, {_CASILLA_EPIGRAFE: "722"}, authority=governed_fact_scope
        )
        is False
    )
    assert (
        evaluate_advisory_predicate_fires(
            _MERCANCIAS_EXPRESSION, values, {_CASILLA_EPIGRAFE: "721.2"}, authority=governed_fact_scope
        )
        is False
    )


def test_emits_single_advisory_warning_finding_when_violated() -> None:
    values: dict[CasillaId, Decimal] = {
        _CASILLA_MINORADO: Decimal("40000.00"),
        _CASILLA_MODULOS: Decimal("40858.12"),
    }
    predicate = predicate_by_id(_AUTOTAXI_PREDICATE_ID)

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,),
            values,
            taxpayer_profile(),
            text_values={_CASILLA_EPIGRAFE: "721.2"},
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert findings[0].severity is ModeloVerificationFindingSeverity.WARNING
    assert "orden-hac-1347-2024:anexo-ii-instruccion-2-3-incompatibilidades" in findings[0].legal_refs
    assert findings[0].casilla_id == _CASILLA_MINORADO
    assert findings[0].message_locale_key == "application.modelo.findings.advisory_boxes_disagree"
    assert dict(findings[0].message_facts) == {
        "predicate_id": _AUTOTAXI_PREDICATE_ID,
        "box": _CASILLA_MINORADO,
        "casilla_value": values[_CASILLA_MINORADO],
        "computed_value": values[_CASILLA_MODULOS],
    }
