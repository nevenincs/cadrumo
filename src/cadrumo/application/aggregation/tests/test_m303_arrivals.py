"""Real model-boundary coverage for the Modelo 303 evidence arrivals."""

from __future__ import annotations

import inspect
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision

from ....core.period import Period
from ....core.prorrata_register import (
    ProrrataEspecialTransitionKind,
    ProrrataRegisterRegime,
    SectorDiferenciadoLetra,
)
from ....core.resources.bundled_data import bundled_path
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import load_governed_model
from ....domain.calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from ....domain.iva.flow import IvaFlowDirection
from ....domain.iva.schema import IvaCashAccountingTreatment, IvaCategory, IvaLedgerObservationRole, IvaRateKind
from ....domain.prorrata_register.register import (
    ProrrataEspecialTransitionEvidence,
    ProrrataRegister,
    ProrrataRegisterEntry,
    ProrrataRegisterValidationError,
    SectorDefinition,
)
from ..errors import (
    AggregationValidationError,
)
from ..iva_ledger import (
    IvaLedgerAggregation,
)
from ..m303_arrivals import (
    M303ProrrataTransitionArrival,
    M303SupplierRegimeArrival,
    resolve_m303_prorrata_transition_arrival,
    resolve_m303_supplier_regime_arrival,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

# The current open-ended Modelo 303 design, which carries the prorrata transition and
# supplier-regime arrival fields.
_PRORRATA_TRANSITION_DESIGN_EXERCISE = open_ended_revision("303").valid_from.year

_DESIGN_Q1 = Period.from_year_and_code(_PRORRATA_TRANSITION_DESIGN_EXERCISE, "1T")
_DESIGN_Q2 = Period.from_year_and_code(_PRORRATA_TRANSITION_DESIGN_EXERCISE, "2T")
_DESIGN_Q4 = Period.from_year_and_code(_PRORRATA_TRANSITION_DESIGN_EXERCISE, "4T")
_DESIGN_DECEMBER = Period.from_year_and_code(_PRORRATA_TRANSITION_DESIGN_EXERCISE, "12")
_DEFAULT_CASH_ACCOUNTING_TREATMENT = IvaCashAccountingTreatment("none")


def _observation(
    ledger_id: str,
    *,
    transaction_date: date = date(_PRORRATA_TRANSITION_DESIGN_EXERCISE, 2, 11),
    cash_accounting_treatment: IvaCashAccountingTreatment = _DEFAULT_CASH_ACCOUNTING_TREATMENT,
) -> IvaLedgerObservation:
    return IvaLedgerObservation(
        ledger_id=ledger_id,
        transaction_date=transaction_date,
        category=IvaCategory("domestic_general"),
        rate_kind=IvaRateKind("general"),
        flow_direction=IvaFlowDirection.from_registry("repercutido"),
        base_amount=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
        cash_accounting_treatment=cash_accounting_treatment,
        observation_role=IvaLedgerObservationRole.SETTLEMENT,
    )


def test_supplier_regime_arrival_uses_only_in_period_canonical_iva_observations(
    operation: PinnedAuthorityOperation,
) -> None:
    aggregation = IvaLedgerAggregation(
        period=_DESIGN_Q1,
        observations=(
            _observation("ordinary-sale"),
            _observation(
                "supplier-regime-purchase",
                cash_accounting_treatment=IvaCashAccountingTreatment("supplier_regime"),
            ),
        ),
    )

    arrival = resolve_m303_supplier_regime_arrival(period=_DESIGN_Q1, iva_aggregation=aggregation, authority=operation)

    assert arrival.period == _DESIGN_Q1
    assert arrival.recipient_of_cash_accounting_operations is True
    assert arrival.source_ledger_ids == ("supplier-regime-purchase",)


def test_supplier_regime_arrival_refuses_mismatched_or_out_of_period_canonical_evidence(
    operation: PinnedAuthorityOperation,
) -> None:
    aggregation = IvaLedgerAggregation(period=_DESIGN_Q1, observations=(_observation("supplier-regime"),))

    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.m303_arrivals\.errors\.supplier_regime_aggregation_period_mismatch",
    ):
        resolve_m303_supplier_regime_arrival(period=_DESIGN_Q2, iva_aggregation=aggregation, authority=operation)

    malformed_aggregation = IvaLedgerAggregation(
        period=_DESIGN_Q1,
        observations=(
            _observation(
                "outside-period",
                transaction_date=date(_PRORRATA_TRANSITION_DESIGN_EXERCISE, 4, 1),
                cash_accounting_treatment=IvaCashAccountingTreatment("supplier_regime"),
            ),
        ),
    )
    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.m303_arrivals\.errors\.supplier_regime_observations_outside_period",
    ):
        resolve_m303_supplier_regime_arrival(
            period=_DESIGN_Q1, iva_aggregation=malformed_aggregation, authority=operation
        )


def test_prorrata_transition_arrival_carries_option_register_evidence(operation: PinnedAuthorityOperation) -> None:
    option = ProrrataEspecialTransitionEvidence(
        kind=ProrrataEspecialTransitionKind.from_registry("opcion"),
        evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-1t-prorrata-opcion",
    )
    entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        regime=ProrrataRegisterRegime.from_registry("especial"),
        especial_transition=option,
        source_registry_snapshot_refs=(),
    )

    arrival = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q4,
        prorrata_register=ProrrataRegister(entries=(entry,)),
        operation=operation,
    )

    assert arrival.period == _DESIGN_Q4
    assert arrival.is_applicable is True
    assert arrival.transition == ProrrataEspecialTransitionKind.from_registry("opcion")
    assert arrival.register_evidence == (entry,)


def test_prorrata_transition_arrival_is_blank_before_the_modelo_303_final_period(
    operation: PinnedAuthorityOperation,
) -> None:
    entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        regime=ProrrataRegisterRegime.from_registry("especial"),
        especial_transition=ProrrataEspecialTransitionEvidence(
            kind=ProrrataEspecialTransitionKind.from_registry("opcion"),
            evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-prorrata-opcion",
        ),
        source_registry_snapshot_refs=(),
    )
    register = ProrrataRegister(entries=(entry,))

    arrival = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q1, prorrata_register=register, operation=operation
    )

    assert arrival.is_applicable is False
    assert arrival.transition is None
    assert arrival.register_evidence == ()


def test_prorrata_transition_applicability_matches_the_official_design_note_6(
    operation: PinnedAuthorityOperation,
) -> None:
    source = bundled_path(
        "corpus",
        "aeat_official",
        "disenos_registro",
        "modelo_303",
        "files",
        f"01-303-ejercicio-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-y-siguientes-actualizado-28-01-26-378-kb-xlsx.xlsx.extracted.md",
    ).read_text(encoding="utf-8")

    assert "Nota 6:" in source
    assert "SI para el último periodo (12 y 4T)" in source
    assert "Blanco para periodos distintos del último (12 y 4T)" in source
    assert (
        resolve_m303_prorrata_transition_arrival(
            period=_DESIGN_DECEMBER,
            prorrata_register=ProrrataRegister(
                entries=(
                    ProrrataRegisterEntry(
                        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
                        regime=ProrrataRegisterRegime.from_registry("general"),
                        especial_transition=None,
                        source_registry_snapshot_refs=(),
                    ),
                )
            ),
            operation=operation,
        ).is_applicable
        is True
    )


def test_prorrata_register_rejects_both_option_and_revocation_for_one_ejercicio() -> None:
    option_entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        sector_id="retail",
        regime=ProrrataRegisterRegime.from_registry("especial"),
        especial_transition=ProrrataEspecialTransitionEvidence(
            kind=ProrrataEspecialTransitionKind.from_registry("opcion"),
            evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-retail-opcion",
        ),
        source_registry_snapshot_refs=(),
    )
    revocation_entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        sector_id="wholesale",
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=ProrrataEspecialTransitionEvidence(
            kind=ProrrataEspecialTransitionKind.from_registry("revocacion"),
            evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-wholesale-revocacion",
        ),
        source_registry_snapshot_refs=(),
    )

    with pytest.raises(ValidationError, match="contradictory prorrata especial option and revocation evidence"):
        ProrrataRegister(
            entries=(
                ProrrataRegisterEntry(
                    ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE - 1,
                    sector_id="wholesale",
                    regime=ProrrataRegisterRegime.from_registry("especial"),
                    especial_transition=None,
                    source_registry_snapshot_refs=(),
                ),
                option_entry,
                revocation_entry,
            )
        )


def test_prorrata_transition_arrival_does_not_infer_an_option_from_an_existing_especial_state(
    operation: PinnedAuthorityOperation,
) -> None:
    register = ProrrataRegister(
        entries=(
            ProrrataRegisterEntry(
                ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
                regime=ProrrataRegisterRegime.from_registry("especial"),
                especial_transition=None,
                source_registry_snapshot_refs=(),
            ),
        ),
    )

    arrival = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q4, prorrata_register=register, operation=operation
    )

    assert arrival.is_applicable is True
    assert arrival.transition is None
    assert arrival.register_evidence == ()


def test_prorrata_register_refuses_a_revocation_without_a_prior_especial_state(
    operation: PinnedAuthorityOperation,
) -> None:
    entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=ProrrataEspecialTransitionEvidence(
            kind=ProrrataEspecialTransitionKind.from_registry("revocacion"),
            evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-revocacion",
        ),
        source_registry_snapshot_refs=(),
    )

    with pytest.raises(ProrrataRegisterValidationError, match="prior-year especial register state"):
        load_governed_model(
            ProrrataRegister,
            {
                "entries": (entry,),
            },
            authority=operation,
        )


def test_prorrata_transition_arrival_accepts_a_revocation_after_the_prior_especial_state(
    operation: PinnedAuthorityOperation,
) -> None:
    revocation_entry = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=ProrrataEspecialTransitionEvidence(
            kind=ProrrataEspecialTransitionKind.from_registry("revocacion"),
            evidence_reference=f"modelo-303-{_PRORRATA_TRANSITION_DESIGN_EXERCISE}-revocacion",
        ),
        source_registry_snapshot_refs=(),
    )
    register = ProrrataRegister(
        entries=(
            ProrrataRegisterEntry(
                ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE - 1,
                regime=ProrrataRegisterRegime.from_registry("especial"),
                especial_transition=None,
                source_registry_snapshot_refs=(),
            ),
            revocation_entry,
        ),
    )

    arrival = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q4, prorrata_register=register, operation=operation
    )

    assert arrival.is_applicable is True
    assert arrival.transition == ProrrataEspecialTransitionKind.from_registry("revocacion")
    assert arrival.register_evidence == (revocation_entry,)


def test_prorrata_transition_arrival_requires_complete_current_year_register_coverage(
    operation: PinnedAuthorityOperation,
) -> None:
    """A final-period artifact never treats missing sector declarations as NO."""
    current = ProrrataRegisterEntry(
        ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
        sector_id="retail",
        regime=ProrrataRegisterRegime.from_registry("general"),
        especial_transition=None,
        source_registry_snapshot_refs=(),
    )
    register = ProrrataRegister(
        entries=(current,),
        sector_definitions=(
            SectorDefinition(
                sector_id="retail",
                letra=SectorDiferenciadoLetra.from_registry("a"),
                member_activity_codes=("471",),
            ),
            SectorDefinition(
                sector_id="leasing",
                letra=SectorDiferenciadoLetra.from_registry("a"),
                member_activity_codes=("649",),
            ),
        ),
    )

    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.m303_arrivals\.errors\.prorrata_register_incomplete_current_year_declaration",
    ):
        resolve_m303_prorrata_transition_arrival(period=_DESIGN_Q4, prorrata_register=register, operation=operation)

    assert (
        resolve_m303_prorrata_transition_arrival(
            period=_DESIGN_Q1, prorrata_register=register, operation=operation
        ).transition
        is None
    )

    complete_register = ProrrataRegister(
        entries=(
            ProrrataRegisterEntry(
                ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
                regime=ProrrataRegisterRegime.from_registry("general"),
                especial_transition=None,
                source_registry_snapshot_refs=(),
            ),
            current,
            ProrrataRegisterEntry(
                ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
                sector_id="leasing",
                regime=ProrrataRegisterRegime.from_registry("general"),
                especial_transition=None,
                source_registry_snapshot_refs=(),
            ),
        ),
        sector_definitions=register.sector_definitions,
    )

    arrival = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q4, prorrata_register=complete_register, operation=operation
    )
    assert arrival.transition is None
    assert arrival.register_evidence == ()


def test_prorrata_transition_arrival_refuses_an_empty_final_period_register(
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(
        AggregationValidationError,
        match=r"aggregation\.m303_arrivals\.errors\.prorrata_register_incomplete_current_year_declaration",
    ):
        resolve_m303_prorrata_transition_arrival(
            period=_DESIGN_Q4, prorrata_register=ProrrataRegister(), operation=operation
        )


def test_arrival_evidence_axes_are_required_and_explicit_empty_or_null_values_remain_valid() -> None:
    assert M303SupplierRegimeArrival.model_fields["source_ledger_ids"].is_required()
    assert M303ProrrataTransitionArrival.model_fields["is_applicable"].is_required()
    assert M303ProrrataTransitionArrival.model_fields["transition"].is_required()
    assert M303ProrrataTransitionArrival.model_fields["register_evidence"].is_required()

    assert (
        M303SupplierRegimeArrival(
            period=_DESIGN_Q1,
            recipient_of_cash_accounting_operations=False,
            source_ledger_ids=(),
        ).source_ledger_ids
        == ()
    )
    assert (
        M303ProrrataTransitionArrival(
            period=_DESIGN_Q1,
            is_applicable=False,
            transition=None,
            register_evidence=(),
        ).transition
        is None
    )

    with pytest.raises(ValidationError):
        M303SupplierRegimeArrival.model_validate(
            {"period": _DESIGN_Q1, "recipient_of_cash_accounting_operations": False},
        )
    with pytest.raises(ValidationError):
        M303ProrrataTransitionArrival.model_validate(
            {"period": _DESIGN_Q1, "is_applicable": False, "register_evidence": ()}
        )
    with pytest.raises(ValidationError):
        M303ProrrataTransitionArrival.model_validate({"period": _DESIGN_Q1, "is_applicable": False, "transition": None})


def test_prorrata_transition_arrival_validation_never_reopens_the_default_authority(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resolution, construction and applicability reads use only the caller's pin."""
    import cadrumo.domain.calculations.registry.authority as authority_module

    def _refuse_default_authority() -> None:
        raise AssertionError("the default authority must not be reopened inside a pinned operation")

    monkeypatch.setattr(authority_module, "bundled_indexed_authority", _refuse_default_authority)

    final = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q4,
        prorrata_register=ProrrataRegister(
            entries=(
                ProrrataRegisterEntry(
                    ejercicio=_PRORRATA_TRANSITION_DESIGN_EXERCISE,
                    regime=ProrrataRegisterRegime.from_registry("general"),
                    especial_transition=None,
                    source_registry_snapshot_refs=(),
                ),
            )
        ),
        operation=operation,
    )
    blank = resolve_m303_prorrata_transition_arrival(
        period=_DESIGN_Q1, prorrata_register=ProrrataRegister(), operation=operation
    )

    assert final.is_applicable is True
    assert blank.is_applicable is False
    assert M303ProrrataTransitionArrival.model_validate(final.model_dump()) == final


def test_prorrata_transition_resolver_requires_the_callers_pinned_operation() -> None:
    assert inspect.signature(resolve_m303_prorrata_transition_arrival).parameters["operation"].default is (
        inspect.Parameter.empty
    )


def test_prorrata_transition_arrival_refuses_evidence_contradicting_its_stored_applicability() -> None:
    with pytest.raises(ValidationError):
        M303ProrrataTransitionArrival(
            period=_DESIGN_Q1,
            is_applicable=False,
            transition=ProrrataEspecialTransitionKind.from_registry("opcion"),
            register_evidence=(),
        )
    with pytest.raises(ValidationError):
        M303ProrrataTransitionArrival(
            period=_DESIGN_Q4,
            is_applicable=True,
            transition=ProrrataEspecialTransitionKind.from_registry("opcion"),
            register_evidence=(),
        )
