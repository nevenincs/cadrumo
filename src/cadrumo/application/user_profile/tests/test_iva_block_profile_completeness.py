"""The IVA block obliges one set of facts, and every authority reads it.

A profile declaring any Modelo IVA fact claims the whole block. Three
surfaces used to answer "what does a claimed block owe" independently: the
domain resolver refused without six facts, profile completeness knew of
none of them, and the wizard asked for them behind a narrower gate than the
one that claims the block. The operator met the divergence as a dead end --
``config profile status`` reported the profile ready and named
``app overview status`` as the next step, and that command refused for a
path no surface had asked for.
"""

from __future__ import annotations

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from ....domain.deadlines.errors import ProfileError
from ....domain.deadlines.profiles import (
    HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,
    MODELO_IVA_BLOCK_CLAIMING_PATHS,
    MODELO_IVA_BLOCK_REQUIRED_PATHS,
    modelo_iva_profile_required_paths,
    profile_claims_modelo_iva_block,
    taxpayer_profile_from_mapping,
)
from ....domain.user_profile.tests.schema_value_support import (
    ACTIVE_NATURAL_PERSON_PLACEHOLDERS,
    NATURAL_PERSON_NAME_PLACEHOLDERS,
)
from ..completeness import conditional_profile_missing_required
from ..keys_validation import validate_profile_values
from ..profile_read_recorder import ProfileReadRecorder, RecordedProfileView

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


_SATISFIED_IVA_BLOCK: dict[str, str] = {
    "iva.m303_regime_composition": "general",
    "tax_residence.jurisdiction_scope": "common_regime",
    "iva.redeme_enrolled": "false",
    "iva.cash_accounting_regime_enrolled": "false",
    "iva.voluntary_sii_enrolled": "false",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
}


def test_declared_iva_regime_reports_the_whole_block_as_missing() -> None:
    """The reported symptom: a regime with no composition must not read as ready."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = validate_profile_values(
            {
                "identity.tax_id": "12345678Z",
                "activities.description": "consultoria",
                "iva.regime": "SIMPLIFICADO",
                "tax_residence.ccaa": "madrid",
            },
            operation=_authority_operation_for_test,
        )

        assert result.valid is False
        assert "iva.m303_regime_composition" in result.missing_required
        assert "tax_residence.jurisdiction_scope" in result.missing_required


def test_the_general_regime_settles_the_composition_but_not_the_rest_of_the_block() -> None:
    """A general-regime filer files Modelo 303 under the general regime alone, so only the composition is settled."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        values = {
            "identity.tax_id": "12345678Z",
            "activities.description": "consultoria",
            "iva.regime": "GENERAL",
            "tax_residence.ccaa": "madrid",
        }
        result = validate_profile_values(values, operation=_authority_operation_for_test)

        assert result.valid is False
        assert "iva.m303_regime_composition" not in result.missing_required
        assert "iva.m303_regime_composition" not in conditional_profile_missing_required(
            values, authority=_authority_operation_for_test
        )
        assert "tax_residence.jurisdiction_scope" in result.missing_required


def test_profile_with_no_iva_facts_is_never_asked_for_the_block() -> None:
    """A taxpayer with no IVA obligation declares none of the block-owned paths."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        values = {
            **{path: str(value) for path, value in NATURAL_PERSON_NAME_PLACEHOLDERS.items()},
            "identity.tax_id": "12345678Z",
            "taxpayer_type.entity_type": "natural_person",
            "taxpayer_type.irpf_income_categories": "capital_inmobiliario",
            "tax_residence.ccaa": "madrid",
            "tax_residence.jurisdiction_scope": "common_regime",
        }

        assert profile_claims_modelo_iva_block(values) is False
        assert modelo_iva_profile_required_paths(values, authority=_authority_operation_for_test) == ()
        assert conditional_profile_missing_required(values, authority=_authority_operation_for_test) == ()
        assert validate_profile_values(values, operation=_authority_operation_for_test).valid is True


def test_any_single_iva_fact_claims_the_block_including_a_declined_enrolment() -> None:
    """Answering "no" is a declaration about IVA, so it claims the block too.

    This is the case that read as READY before: a fact written through
    ``config profile set`` claimed the block for the resolver while every
    readiness surface stayed silent.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        values = {
            **{path: str(value) for path, value in NATURAL_PERSON_NAME_PLACEHOLDERS.items()},
            "identity.tax_id": "12345678Z",
            "taxpayer_type.entity_type": "natural_person",
            "taxpayer_type.irpf_income_categories": "capital_inmobiliario",
            "tax_residence.ccaa": "madrid",
            "tax_residence.jurisdiction_scope": "common_regime",
            "iva.roi_enrolled": "false",
        }

        result = validate_profile_values(values, operation=_authority_operation_for_test)

        assert profile_claims_modelo_iva_block(values) is True
        assert result.valid is False
        assert "iva.m303_regime_composition" in result.missing_required


def test_every_block_owned_path_claims_the_block_on_its_own() -> None:
    """No path in the claim set may be declarable without obliging the rest."""
    for path in sorted(MODELO_IVA_BLOCK_CLAIMING_PATHS):
        assert profile_claims_modelo_iva_block({path: "false"}) is True, path


def test_iva_block_claim_reads_paths_in_a_stable_order() -> None:
    """A claim against a tracked mapping records a repeatable profile read set."""
    paths = sorted(MODELO_IVA_BLOCK_CLAIMING_PATHS)
    for index, path in enumerate(paths):
        recorder = ProfileReadRecorder()
        values = RecordedProfileView({path: "false"}, recorder=recorder, key_paths={})

        assert profile_claims_modelo_iva_block(values) is True
        assert [entry.selector for entry in recorder.entries(())] == paths[: index + 1]


def test_a_satisfied_block_leaves_nothing_outstanding(operation: PinnedAuthorityOperation) -> None:
    values = {
        "taxpayer_type.entity_type": "natural_person",
        "taxpayer_type.irpf_income_categories": "actividad_economica",
        **{path: str(value) for path, value in ACTIVE_NATURAL_PERSON_PLACEHOLDERS.items()},
        "identity.tax_id": "12345678Z",
        "iva.regime": "GENERAL",
        "iva.m303_regime_composition": "general",
        "tax_residence.jurisdiction_scope": "common_regime",
        "iva.redeme_enrolled": "false",
        "iva.cash_accounting_regime_enrolled": "false",
        "iva.voluntary_sii_enrolled": "false",
        "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
        "censo.large_company": "false",
    }

    assert conditional_profile_missing_required(values, authority=operation) == ()


def test_completeness_demands_exactly_what_the_resolver_refuses_without(operation: PinnedAuthorityOperation) -> None:
    """The anti-divergence gate: derive the resolver's demands by running it.

    The published tuple is not compared against a restatement of itself. A
    claimed block is built through ``taxpayer_profile_from_mapping`` -- the
    public door every real caller passes through, canonical-token projection
    included -- and peeled one refusal at a time, so the set it ACTUALLY
    enforces is discovered rather than assumed. A fact added to the resolver
    without being published here reds this test.
    """
    satisfy = {
        "iva.m303_regime_composition": "general",
        "tax_residence.jurisdiction_scope": "common_regime",
        "iva.redeme_enrolled": "false",
        "iva.cash_accounting_regime_enrolled": "false",
        "iva.voluntary_sii_enrolled": "false",
        "iva.hydrocarbon_deposit_advance_payment_deduction_entitled": "false",
    }
    values: dict[str, str] = {"iva.regime": "SIMPLIFICADO"}

    demanded: list[str] = []
    for _ in range(len(satisfy) + 1):
        try:
            profile = taxpayer_profile_from_mapping(dict(values), tax_id_default="12345678Z", authority=operation)
        except ProfileError as exc:
            named = [path for path in satisfy if path in str(exc)]
            assert len(named) == 1, f"refusal names no single known path: {exc}"
            path = named[0]
            assert path not in demanded, f"resolver re-refused {path}"
            demanded.append(path)
            values[path] = satisfy[path]
            continue
        assert profile.iva is not None, "a fully satisfied block must build an IVA profile"
        break
    else:  # pragma: no cover - the loop must terminate by resolving
        pytest.fail("resolver never resolved a fully satisfied IVA block")

    # A quarterly filer is never asked the hydrocarbon entitlement: the design
    # prints it only in monthly periods.
    assert sorted(demanded) == sorted(
        path for path in MODELO_IVA_BLOCK_REQUIRED_PATHS if path != HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH
    )
    assert sorted(modelo_iva_profile_required_paths({"iva.regime": "SIMPLIFICADO"}, authority=operation)) == sorted(
        demanded
    )


@pytest.mark.parametrize("monthly", ["iva.redeme_enrolled", "censo.large_company"])
def test_a_monthly_filer_is_refused_without_the_hydrocarbon_entitlement(
    monthly: str, operation: PinnedAuthorityOperation
) -> None:
    """DISCRIMINATING: the resolver and completeness owe the entitlement of the same monthly filer."""
    # The block is claimed by its own facts; the regime is not needed here.
    values = {
        "iva.m303_regime_composition": "general",
        "tax_residence.jurisdiction_scope": "common_regime",
        "iva.redeme_enrolled": "false",
        "iva.cash_accounting_regime_enrolled": "false",
        "iva.voluntary_sii_enrolled": "false",
        "censo.large_company": "false",
        monthly: "true",
    }

    assert HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH in modelo_iva_profile_required_paths(values, authority=operation)
    with pytest.raises(ProfileError, match=HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH):
        taxpayer_profile_from_mapping(dict(values), tax_id_default="12345678Z", authority=operation)
    stated = {**values, HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH: "false"}
    assert taxpayer_profile_from_mapping(stated, tax_id_default="12345678Z", authority=operation).iva is not None
