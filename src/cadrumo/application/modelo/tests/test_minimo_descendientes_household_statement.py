"""The Modelo 100 mínimo por descendientes waits on the filer stating their descendants.

LIRPF art. 58.1 grants the mínimo per descendant, so a profile that stores no
descendant and never says it has none has not answered: casillas 0513 and 0514
stay unworked, and the calculation names the profile fact behind them and leads
to it. A stated empty household (a count of zero, which the profile's "none"
statement writes) is the filer's own answer and resolves both to zero from the
profile. One cohabiting descendant under 25 with no rentas earns the art. 58.1
first-descendant amount, 2.400 euros, the registry's
``renta-minimo-descendientes-primer-hijo`` parameter.

Each case runs the real path: a real profile record goes through the production
profile resolver, the registry engine calculates the pinned Modelo 100 revision
from what it resolves, and the generated form words the notes it raised. Every
year of the support envelope is covered.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....core.aggregation import BindingSourceKind
from ....core.casilla_id import validated_casilla_id
from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from ....domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ....domain.calculations.registry.formula_runtime_ops import resolve_parameter
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.modelo_100_registry_support import neutral_binding_values
from ....domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
    published_supported_filing_years,
)
from ....domain.contribuyente.descendant import DescendantInfo
from ....domain.contribuyente.descendant_facts import descendant_facts_from_list
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...aggregation.source_mesh import CalculationSourceResolution
from ..bucket_unrouted_source_issues import unrouted_source_issues
from ..printed_boxes import snapshot_printed_boxes
from ..profile_binding import resolve_profile_sourced_bindings
from ..source_policy import SourceSurface
from ..work_form_findings import ModeloFormAttention
from ..work_form_issue_lines import ModeloFormIssueLine, form_issue_lines
from .work_form_fixture import built_form, form_snapshot

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_BUCKET = "0de41ce4-0000-4000-8000-000000000217"
_ESTATAL_BINDING = "renta-profile-minimo-descendientes-estatal"
_AUTONOMICO_BINDING = "renta-profile-minimo-descendientes-autonomico"
_ESTATAL = validated_casilla_id("0513")
_AUTONOMICO = validated_casilla_id("0514")
#: LIRPF art. 58.1 (Ley 35/2006, as worded since 1 January 2015, BOE-A-2014-12327):
#: "2.400 euros anuales por el primero". An oracle independent of the registry figure.
_ART_58_1_PRIMERO = Decimal("2400")


def _envelope_years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None and support.years, "the published authority declares no filing-year envelope"
    return tuple(support.years)


_YEARS = _envelope_years()
#: The record is written after the newest year the envelope serves has ended.
_T0 = datetime(max(_YEARS) + 1, 7, 2, 10, 0, tzinfo=UTC)


def _record(*facts: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id=_BUCKET,
        facts=facts,
        created_at=_T0,
        updated_at=_T0,
        context=leased_profile_create_context(),
    )


def _none_stated() -> UserProfileRecord:
    return _record(UserProfileFact(path="renta_family.descendientes_count", value="0"))


def _one_child(operation: PinnedAuthorityOperation, year: int) -> UserProfileRecord:
    child = DescendantInfo(
        birth_date=date(year - 10, 3, 1),
        convive_con_contribuyente=True,
        rentas_anuales_euros=Decimal("0"),
        prorrata_minimo=False,
    )
    pairs = descendant_facts_from_list((child,), authority=operation)
    return _record(*(UserProfileFact(path=path, value=value) for path, value in pairs))


def _resolved(
    operation: PinnedAuthorityOperation, year: int, record: UserProfileRecord
) -> tuple[RegistrySnapshot, CalculationSourceResolution]:
    snapshot = form_snapshot(operation, "100", year, "0A")
    return snapshot, resolve_profile_sourced_bindings(
        snapshot, bucket_id=_BUCKET, profile_record=record, operation=operation
    )


def _calculated_minimo(snapshot: RegistrySnapshot, resolution: CalculationSourceResolution) -> dict[str, Decimal]:
    """The two mínimo boxes the registry engine works out from what the profile resolved.

    Every other binding takes a neutral value, and none stands in for the two the mínimo reads.
    """
    minimo = {_ESTATAL_BINDING, _AUTONOMICO_BINDING}
    decimals, booleans, dates, enums = neutral_binding_values(
        binding
        for binding in snapshot.revision.bindings
        if binding.id not in minimo and binding.source is not BindingSourceKind.RELATION_PREFILL
    )
    booleans["renta-modelo-100-estimacion-directa-es-normal"] = True
    decimals |= {"renta-profile-declaration-type": Decimal(1)}
    decimals |= {binding: value for binding, value in resolution.binding_values.items() if binding in minimo}
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, decimals),
        date_context={"filing_period": date(snapshot.filing_year, 12, 31)},
        binding_values=decimals,
        enum_binding_values=enums,
        relation_values={
            "renta-modelo-130-pagos-fraccionados": Decimal(0),
            "renta-modelo-131-pagos-fraccionados": Decimal(0),
        },
        date_binding_values=dates,
        boolean_binding_values=booleans,
        unresolved_binding_ids=tuple(binding for binding in resolution.unresolved_binding_ids if binding in minimo),
    )
    return {str(box): result.values[box] for box in (_ESTATAL, _AUTONOMICO) if box in result.values}


def _first_tranche(snapshot: RegistrySnapshot) -> Decimal:
    (parameter,) = (p for p in snapshot.revision.parameters if p.id == "renta-minimo-descendientes-primer-hijo")
    return resolve_parameter(parameter, {"filing_period": date(snapshot.filing_year, 12, 31)})


def _minimo_lines(
    operation: PinnedAuthorityOperation, year: int, record: UserProfileRecord, language: OutputLanguage
) -> list[ModeloFormIssueLine]:
    snapshot, resolution = _resolved(operation, year, record)
    work_id = "e" * 64
    base = CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            source_transaction_ids=(),
            filing_instance_evidence=None,
            source_provenance=(),
        ),
        work_unit_id=work_id,
        registry_snapshot_ref=snapshot.snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0,
        updated_at=_T0,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = base.model_copy(
        update={
            "source_issues": unrouted_source_issues(resolution.diagnostics, snapshot_printed_boxes(operation, snapshot))
        }
    )
    form = built_form(operation, "100", year, "0A", revision=revision, language=language)
    return [line for line in form_issue_lines(form, language) if line.box in {"0513", "0514"}]


@pytest.mark.parametrize("year", _YEARS)
def test_an_unstated_household_leaves_the_minimo_unworked_and_names_the_fact(
    operation: PinnedAuthorityOperation, year: int
) -> None:
    snapshot, resolution = _resolved(operation, year, _record())

    assert _ESTATAL_BINDING not in resolution.binding_values
    assert _AUTONOMICO_BINDING not in resolution.binding_values
    assert {_ESTATAL_BINDING, _AUTONOMICO_BINDING} <= set(resolution.unresolved_binding_ids)
    named = {
        diagnostic.binding_id: dict(diagnostic.fact.values)
        for diagnostic in resolution.diagnostics
        if diagnostic.fact is not None
        and diagnostic.reason == "descendant_minimum_not_computed"
        and diagnostic.binding_id in {_ESTATAL_BINDING, _AUTONOMICO_BINDING}
    }
    assert named == {
        _ESTATAL_BINDING: {"field": "renta_family.descendiente", "box": "0513"},
        _AUTONOMICO_BINDING: {"field": "renta_family.descendiente", "box": "0514"},
    }
    assert _calculated_minimo(snapshot, resolution) == {}


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_empty_household_resolves_the_minimo_to_zero_from_the_profile(
    operation: PinnedAuthorityOperation, year: int
) -> None:
    snapshot, resolution = _resolved(operation, year, _none_stated())

    assert resolution.binding_values[_ESTATAL_BINDING] == Decimal("0")
    assert resolution.binding_values[_AUTONOMICO_BINDING] == Decimal("0")
    assert not {_ESTATAL_BINDING, _AUTONOMICO_BINDING} & set(resolution.unresolved_binding_ids)
    sourced = {row.source_ref for row in resolution.provenance}
    assert f"profile:{_BUCKET}:binding:{_ESTATAL_BINDING}" in sourced
    assert f"profile:{_BUCKET}:binding:{_AUTONOMICO_BINDING}" in sourced
    assert _calculated_minimo(snapshot, resolution) == {"0513": Decimal("0.00"), "0514": Decimal("0.00")}


@pytest.mark.parametrize("year", _YEARS)
def test_one_descendant_earns_the_art_58_first_descendant_amount(
    operation: PinnedAuthorityOperation, year: int
) -> None:
    snapshot, resolution = _resolved(operation, year, _one_child(operation, year))

    assert _first_tranche(snapshot) == _ART_58_1_PRIMERO
    assert _calculated_minimo(snapshot, resolution) == {"0513": _ART_58_1_PRIMERO, "0514": _ART_58_1_PRIMERO}


def test_the_unstated_household_note_names_the_descendants_withholds_nothing_and_leads_to_them(
    operation: PinnedAuthorityOperation,
) -> None:
    year = max(_YEARS)
    for language in OutputLanguage:
        lines = _minimo_lines(operation, year, _record(), language)
        assert {line.level for line in lines} == {ModeloFormAttention.MISSING}, language
        assert {line.surface for line in lines} == {SourceSurface.PROFILE}, language
        assert {line.profile_step.path for line in lines if line.profile_step is not None} == {
            "renta_family.descendiente"
        }, language
        assert all(line.profile_step is not None for line in lines), language
        assert {line.box for line in lines} == {"0513", "0514"}, language
    (english, *_) = _minimo_lines(operation, year, _record(), OutputLanguage.EN)
    assert english.message.startswith("To calculate box 0513")
    assert "Descendant" in english.message


@pytest.mark.parametrize("household", ["none stated", "one descendant"])
def test_a_stated_household_raises_no_minimo_finding(operation: PinnedAuthorityOperation, household: str) -> None:
    year = max(_YEARS)
    record = _none_stated() if household == "none stated" else _one_child(operation, year)
    assert _minimo_lines(operation, year, record, OutputLanguage.EN) == []
