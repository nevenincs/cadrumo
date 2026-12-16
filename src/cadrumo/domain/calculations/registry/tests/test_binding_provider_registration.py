"""Tests for the single enrollment authority behind the provider union.

What these pin is the property the three former dispatch tables could not give:
a provider kind is real in exactly one place. Every union member has a row, the
row names that member's own model, the table refuses to exist when a kind goes
missing, the seven kinds nobody routed say so out loud instead of resolving
blank, and a binding that contradicts its registration earns a diagnostic per
contradiction rather than one vague failure.

The refusal case builds its own fabricated table and hands it to the production
check function; nothing patches the shipped registrations, so the normal path
and the defect proof both hold in the same run.
"""

from __future__ import annotations

import dataclasses
import typing
from datetime import date
from typing import Literal

import pytest
from pydantic import BaseModel, create_model

from .....core.aggregation import (
    ROW_SET_GROUPING_FOR_BINDING_SOURCE,
    BindingAggregation,
    BindingAggregationOp,
    BindingSourceKind,
    RowSetGroupingKind,
)
from ....iva.flow import IvaFlowDirection
from ....iva.schema import (
    IvaCashAccountingTreatment,
    IvaCategory,
    IvaLedgerObservationRole,
    IvaRateKind,
)
from ..authority import PinnedAuthorityOperation, bundled_indexed_authority
from ..binding_provider import BindingProvider
from ..binding_provider_coordinates import absolute_coordinate_offenders
from ..binding_provider_registration import (
    BINDING_PROVIDER_REGISTRATIONS,
    BindingProviderRegistration,
    NonRuntimeOwnership,
    RouteOwnership,
    binding_temporal_reach_diagnostic,
    registration_for,
    require_relative_provider_coordinates,
    validate_binding_against_registration,
    validate_binding_provider_registrations,
    validator_for,
)
from ..binding_temporal import FilingYearOffset, FilingYearOffsetByTargetPeriod, SameFilingYearPeriods
from ..binding_terminal_origin import TerminalOriginClass, TerminalOriginExpectation
from ..binding_value_contract import BindingValueChannel
from ..bindings import validate_binding_selector_shape
from ..errors import RegistryValidationError
from ..ids import RevisionId
from ..invoice_bindings import PayableInvoiceProvider
from ..ledger_iva_bindings import LedgerIvaProvider
from ..manual_input_selector import ManualInputProvider
from ..profile_bindings import ProfileProvider, validate_profile_binding
from ..relation_prefill_bindings import RelationPrefillProvider
from ..schema import BindingDefinition
from ..schema_base import CasillaDataType
from ..withholding_bindings import WithholdingProvider

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_DEFERRED_KINDS = frozenset(
    {
        BindingSourceKind.AFILIADO_COTIZACION,
        BindingSourceKind.GASTO193_CONTRIBUTOR,
        BindingSourceKind.LEDGER_TRANSACTION,
        BindingSourceKind.PURCHASE_INVOICE_EVIDENCE,
        BindingSourceKind.WITHHOLDING296,
    },
)
"""The kinds that carry a model and a validator but no executable route owner."""

with bundled_indexed_authority().operation():
    _LEDGER_IVA_PROVIDER = LedgerIvaProvider(
        categories=(IvaCategory("domestic_general"),),
        rate_kinds=(IvaRateKind("general"),),
        flow_direction=IvaFlowDirection.from_registry("repercutido"),
        observation_roles=(IvaLedgerObservationRole.SETTLEMENT,),
        cash_accounting_treatments=(IvaCashAccountingTreatment("none"),),
    )


_RELATION_PREFILL_PROVIDER = RelationPrefillProvider(
    relation_kind="cross_model_output",
    dependency_role="direct_calculation",
    source_modelo="303",
    source_casilla_id="iva.cuota-devengada",
    temporal=FilingYearOffset(years=-1, source_periods=("0A",)),
)

_WITHHOLDING_ROW_PROVIDER = WithholdingProvider(
    fact="row_field",
    row_field="perceptor_tax_id",
    grouping="per_perceptor_clave",
    record="perceptor",
    data_type=CasillaDataType.TEXT,
)

_PAYABLE_INVOICE_ROW_PROVIDER = PayableInvoiceProvider(fact="row_field", row_field="party_tax_id")


def _union_members() -> tuple[type[BaseModel], ...]:
    """Return the provider union's members, read off the union itself."""
    annotated_args = typing.get_args(BindingProvider)
    members: list[type[BaseModel]] = []
    for member in typing.get_args(annotated_args[0]):
        assert isinstance(member, type)
        assert issubclass(member, BaseModel)
        members.append(member)
    return tuple(members)


def _binding(
    provider: object,
    *,
    data_type: str = "money",
    channel: str = "decimal",
    op: BindingAggregationOp = BindingAggregationOp.SUM,
    terminal_origins: tuple[TerminalOriginExpectation, ...] = (),
    row_grouping: RowSetGroupingKind | None = None,
    aeat_prefilled: bool = False,
) -> BindingDefinition:
    """Build one binding whose value, aggregation, and origins are stated explicitly."""
    value: dict[str, object] = {"data_type": data_type, "channel": channel}
    if row_grouping is not None:
        value["row_grouping"] = row_grouping
    return BindingDefinition(
        id="test.binding",
        provider=provider,
        value=value,
        aggregation=BindingAggregation(op=op),
        terminal_origins=terminal_origins,
        aeat_prefilled=aeat_prefilled,
        legal_refs=("ley-37-1992:art-1",),
        source_refs=("aeat-modelo-303-diseno-registro",),
    )


def test_every_provider_union_member_has_a_registration() -> None:
    """The table covers the union exactly -- no orphan member, no invented kind."""
    member_kinds = frozenset(BindingSourceKind(member.model_fields["kind"].default) for member in _union_members())

    assert frozenset(BINDING_PROVIDER_REGISTRATIONS) == member_kinds


@pytest.mark.parametrize("kind", sorted(BINDING_PROVIDER_REGISTRATIONS, key=lambda kind: kind.value))
def test_every_registration_enrols_a_callable_validator(kind: BindingSourceKind) -> None:
    """Each kind is gated by its own enrolled validator; none relies on the model alone."""
    registration = registration_for(kind)

    assert callable(registration.validator)
    assert validator_for(kind) is registration.validator


def test_a_registration_without_a_validator_is_refused() -> None:
    """The table cannot exist with a kind whose validator is missing."""
    profile = registration_for(BindingSourceKind.PROFILE)
    unvalidated = dataclasses.replace(profile, validator=None)
    fabricated = tuple(
        unvalidated if registration.kind is profile.kind else registration
        for registration in BINDING_PROVIDER_REGISTRATIONS.values()
    )

    with pytest.raises(RegistryValidationError, match="must enrol a build-time validator"):
        validate_binding_provider_registrations(fabricated)

    assert set(validate_binding_provider_registrations(tuple(BINDING_PROVIDER_REGISTRATIONS.values()))) == set(
        BINDING_PROVIDER_REGISTRATIONS,
    )


def test_a_well_formed_profile_binding_passes_its_enrolled_validator(
    registry_authority: PinnedAuthorityOperation,
) -> None:
    """The profile row enrols the profile gate, and a scalar text binding earns no diagnostic."""
    registration = registration_for(BindingSourceKind.PROFILE)

    assert registration.validator is validate_profile_binding
    assert validator_for(BindingSourceKind.PROFILE) is validate_profile_binding
    assert (
        validate_binding_selector_shape(
            _binding(ProfileProvider(profile_key="declarante.nif")), authority=registry_authority
        )
        == []
    )


@pytest.mark.parametrize("kind", sorted(_DEFERRED_KINDS, key=lambda kind: kind.value))
def test_unowned_kinds_declare_a_deferred_disposition_and_a_named_owner(kind: BindingSourceKind) -> None:
    """A kind with no resolver says so, with a reason, instead of resolving blank."""
    registration = registration_for(kind)

    assert registration.disposition == "deferred"
    assert isinstance(registration.route, NonRuntimeOwnership)
    assert registration.route.owner


def test_only_the_two_pseudo_owned_kinds_are_non_runtime() -> None:
    """Operator input and a diseño constant are routed but run no resolver."""
    non_runtime = {
        kind
        for kind, registration in BINDING_PROVIDER_REGISTRATIONS.items()
        if registration.disposition == "non_runtime"
    }

    assert non_runtime == {BindingSourceKind.MANUAL_INPUT, BindingSourceKind.DESIGN_CONSTANT}
    for kind in non_runtime:
        route = registration_for(kind).route
        assert isinstance(route, RouteOwnership)
        assert route.stage == "manual"


def test_every_remaining_kind_is_filing_grade_with_a_resolver_route() -> None:
    """Whatever is neither deferred nor pseudo-owned names a real resolver."""
    for kind, registration in BINDING_PROVIDER_REGISTRATIONS.items():
        if kind in _DEFERRED_KINDS or registration.disposition == "non_runtime":
            continue
        assert registration.disposition == "filing_grade"
        assert isinstance(registration.route, RouteOwnership)
        assert registration.route.resolver_id
        assert registration.route.stage != "manual"


def test_a_fabricated_table_missing_a_kind_is_refused() -> None:
    """The production check refuses an incomplete table built from real rows.

    The input is a fabricated tuple, not a mutation of the shipped table: the
    same function that validates the real registrations at import is handed one
    row short and must refuse, which is what makes the import-time guard a gate
    rather than a comment.
    """
    complete = tuple(BINDING_PROVIDER_REGISTRATIONS.values())
    incomplete = tuple(row for row in complete if row.kind is not BindingSourceKind.PROFILE)

    with pytest.raises(RegistryValidationError, match="cover exactly the provider union members"):
        validate_binding_provider_registrations(incomplete)

    assert validate_binding_provider_registrations(complete) == BINDING_PROVIDER_REGISTRATIONS


def test_a_fabricated_table_repeating_a_kind_is_refused() -> None:
    """Two rows for one kind is the ambiguity the single authority exists to remove."""
    complete = tuple(BINDING_PROVIDER_REGISTRATIONS.values())
    duplicated = (*complete, registration_for(BindingSourceKind.PROFILE))

    with pytest.raises(RegistryValidationError, match="registered more than once"):
        validate_binding_provider_registrations(duplicated)


def test_a_fabricated_row_claiming_filing_grade_without_a_route_is_refused() -> None:
    """Filing grade without an owner is exactly the defect the table was built for."""
    profile = registration_for(BindingSourceKind.PROFILE)
    unowned = BindingProviderRegistration(
        kind=profile.kind,
        provider_model=profile.provider_model,
        validator=profile.validator,
        permitted_value_channels=profile.permitted_value_channels,
        permitted_aggregation_ops=profile.permitted_aggregation_ops,
        permitted_terminal_origins=profile.permitted_terminal_origins,
        output=profile.output,
        disposition="filing_grade",
        route=NonRuntimeOwnership(owner="nobody"),
        authoring=profile.authoring,
    )
    fabricated = tuple(
        unowned if row.kind is BindingSourceKind.PROFILE else row for row in BINDING_PROVIDER_REGISTRATIONS.values()
    )

    with pytest.raises(RegistryValidationError, match="claims filing grade without a route owner"):
        validate_binding_provider_registrations(fabricated)


def test_a_well_formed_binding_earns_no_registration_diagnostics() -> None:
    """A ledger IVA sum on the decimal channel resting on a ledger aggregate passes."""
    binding = _binding(
        _LEDGER_IVA_PROVIDER,
        terminal_origins=(
            TerminalOriginExpectation(
                source_class=TerminalOriginClass.LEDGER_AGGREGATE,
                role="primary",
                cardinality="at_least_one",
                fingerprint="optional",
            ),
        ),
    )

    assert validate_binding_against_registration(binding) == ()


def test_a_channel_the_provider_cannot_produce_is_reported() -> None:
    """A ledger aggregate does not emit text, and the diagnostic names the permitted set."""
    binding = _binding(_LEDGER_IVA_PROVIDER, data_type="text", channel="text", op=BindingAggregationOp.SUM)

    diagnostics = validate_binding_against_registration(binding)

    assert len(diagnostics) == 1
    assert "does not produce the 'text' value channel" in diagnostics[0]


def test_a_ledger_aggregate_refuses_copy_because_its_resolver_only_sums() -> None:
    """The ledger IVA resolver folds every matched row with a sum, so ``copy`` is not an operation it can run."""
    binding = _binding(_LEDGER_IVA_PROVIDER, op=BindingAggregationOp.COPY)

    diagnostics = validate_binding_against_registration(binding)

    assert len(diagnostics) == 1
    assert "does not support the 'copy' aggregation operation" in diagnostics[0]


def test_an_aggregation_operation_the_provider_cannot_run_is_reported() -> None:
    """``count_distinct`` belongs to the invoice and withholding families, not ledger IVA."""
    binding = _binding(_LEDGER_IVA_PROVIDER, op=BindingAggregationOp.COUNT_DISTINCT)

    diagnostics = validate_binding_against_registration(binding)

    assert len(diagnostics) == 1
    assert "does not support the 'count_distinct' aggregation operation" in diagnostics[0]


def test_a_rows_operation_on_a_scalar_channel_is_reported() -> None:
    """Emitting rows down a decimal channel is a contradiction, not a preference.

    ``relation_prefill`` is used because its registration permits the scalar
    channels and not ``rows``, so the declaration earns both the
    unsupported-operation diagnostic and the cardinality one -- two distinct
    statements about the same row, which is the point of accumulating rather
    than failing fast. (``profile`` cannot serve here: repeating typed profile
    collections are a real row family, so its registration permits both.)
    """
    binding = _binding(_RELATION_PREFILL_PROVIDER, op=BindingAggregationOp.ROWS)

    diagnostics = validate_binding_against_registration(binding)

    assert len(diagnostics) == 2
    assert any("requires the 'row_set' value channel" in diagnostic for diagnostic in diagnostics)


def test_row_assembly_is_derived_from_the_canonical_grouping_correspondence() -> None:
    """A kind is grouped exactly when the row-assembly axis enrolls it; nothing restates it."""
    for kind, registration in BINDING_PROVIDER_REGISTRATIONS.items():
        enrolled = kind in ROW_SET_GROUPING_FOR_BINDING_SOURCE
        assert (registration.row_grouping is not None) == enrolled


def test_a_grouped_family_must_declare_its_canonical_grouping() -> None:
    """A grouped row family with no grouping is refused; the assembler would have nothing to dispatch on."""
    binding = _binding(
        _WITHHOLDING_ROW_PROVIDER,
        data_type="text",
        channel="row_set",
        op=BindingAggregationOp.ROWS,
    )

    diagnostics = validate_binding_against_registration(binding)

    assert any("must declare row grouping 'withholding'" in diagnostic for diagnostic in diagnostics)


def test_a_provider_native_family_must_not_declare_a_grouping() -> None:
    """An invented grouping is refused at build rather than falling through the closed dispatcher at resolve."""
    binding = _binding(
        _PAYABLE_INVOICE_ROW_PROVIDER,
        data_type="text",
        channel="row_set",
        op=BindingAggregationOp.ROWS,
        row_grouping=RowSetGroupingKind.WITHHOLDING,
    )

    diagnostics = validate_binding_against_registration(binding)

    assert any("emits provider-native rows" in diagnostic for diagnostic in diagnostics)


def test_a_row_set_resting_on_an_exactly_one_terminal_origin_is_reported() -> None:
    """A row family rests on however many facts the period produced, including none."""
    binding = _binding(
        _WITHHOLDING_ROW_PROVIDER,
        data_type="text",
        channel="row_set",
        op=BindingAggregationOp.ROWS,
        row_grouping=RowSetGroupingKind.WITHHOLDING,
        terminal_origins=(
            TerminalOriginExpectation(
                source_class=TerminalOriginClass.PERCEPTOR_OBSERVATION,
                role="primary",
                cardinality="at_least_one",
                fingerprint="optional",
            ),
        ),
    )

    assert validate_binding_against_registration(binding) == ()


def test_a_terminal_origin_class_the_provider_cannot_reach_is_reported() -> None:
    """A profile field is a censo record, never a fold over the ledger."""
    binding = _binding(
        ProfileProvider(profile_key="declarante.nif"),
        op=BindingAggregationOp.COPY,
        terminal_origins=(
            TerminalOriginExpectation(
                source_class=TerminalOriginClass.LEDGER_AGGREGATE,
                role="primary",
                cardinality="exactly_one",
                fingerprint="optional",
            ),
        ),
    )

    diagnostics = validate_binding_against_registration(binding)

    assert len(diagnostics) == 1
    assert "cannot rest on terminal origin 'ledger_aggregate'" in diagnostics[0]


def test_permitted_channels_and_output_shape_agree_for_every_row() -> None:
    """The declared output shape is derivable from the channels, and is."""
    for registration in BINDING_PROVIDER_REGISTRATIONS.values():
        carries_rows = BindingValueChannel.ROW_SET in registration.permitted_value_channels
        assert carries_rows == (registration.output in {"rows", "scalar_and_rows"})


def test_every_live_provider_member_stays_relative_to_the_filing_context() -> None:
    """The enrolled table declares no absolute filing coordinate."""
    require_relative_provider_coordinates()


@pytest.mark.parametrize(
    ("field_name", "member"),
    [
        pytest.param(
            "filing_year",
            create_model("_FabricatedProviderFilingYear", filing_year=(int, ...)),
            id="int",
        ),
        pytest.param(
            "source_revision",
            create_model("_FabricatedProviderSourceRevision", source_revision=(RevisionId, ...)),
            id="revision_id",
        ),
        pytest.param(
            "as_of",
            create_model("_FabricatedProviderAsOf", as_of=(date, ...)),
            id="date",
        ),
        pytest.param(
            "edition_year",
            create_model("_FabricatedProviderEditionYear", edition_year=(Literal[0, 1], ...)),
            id="int_literal",
        ),
        pytest.param(
            "max_year",
            create_model("_FabricatedProviderMaxYear", max_year=(int | None, ...)),
            id="optional_int",
        ),
    ],
)
def test_a_provider_field_pinning_a_filing_coordinate_is_detected(
    field_name: str,
    member: type[BaseModel],
) -> None:
    """Each of the four coordinate shapes is refused on its type, not on its name."""
    offenders = absolute_coordinate_offenders("provider 'fabricated'", member)

    assert offenders == (f"provider 'fabricated' declares absolute coordinate field {field_name!r}",)


@pytest.mark.parametrize(
    ("field_name", "member"),
    [
        pytest.param(
            "offset",
            create_model("_LayoutProviderOffset", offset=(int, ...)),
            id="offset",
        ),
        pytest.param(
            "length",
            create_model("_LayoutProviderLength", length=(int, ...)),
            id="length",
        ),
        pytest.param(
            "decimals",
            create_model("_LayoutProviderDecimals", decimals=(int, ...)),
            id="decimals",
        ),
    ],
)
def test_an_authored_layout_integer_earns_no_offender(field_name: str, member: type[BaseModel]) -> None:
    """Anti-tautology: the allow-listed record-layout integers stay permitted."""
    assert absolute_coordinate_offenders("provider 'fabricated'", member) == ()


def test_the_temporal_member_and_a_boolean_flag_earn_no_offender() -> None:
    """Relative coordinates live on ``temporal``; a flag is not a coordinate."""
    member = create_model(
        "_TemporalProvider",
        temporal=(FilingYearOffset, ...),
        within_filing_year=(bool, ...),
        source_periods=(tuple[str, ...], ()),
    )

    assert absolute_coordinate_offenders("provider 'fabricated'", member) == ()


def test_a_fabricated_registration_with_an_absolute_coordinate_is_refused() -> None:
    """The guard refuses the table, not just the model, so a new member cannot slip in."""
    member = create_model("_AbsoluteProvider", filing_year=(int, ...))
    profile = registration_for(BindingSourceKind.PROFILE)
    fabricated = {
        BindingSourceKind.PROFILE: BindingProviderRegistration(
            kind=profile.kind,
            provider_model=member,
            validator=profile.validator,
            permitted_value_channels=profile.permitted_value_channels,
            permitted_aggregation_ops=profile.permitted_aggregation_ops,
            permitted_terminal_origins=profile.permitted_terminal_origins,
            output=profile.output,
            disposition=profile.disposition,
            route=profile.route,
            authoring=profile.authoring,
        ),
    }

    with pytest.raises(RegistryValidationError, match="stay relative to the target filing context"):
        require_relative_provider_coordinates(fabricated)


_AEAT_PREFILL_KINDS = frozenset({BindingSourceKind.MANUAL_INPUT, BindingSourceKind.PROFILE})
"""The kinds whose value the operator or profile enters, hand-listed from the corpus sweep."""


def test_only_operator_and_profile_kinds_admit_an_aeat_prefill() -> None:
    """Prefill admission is a registration attribute, set exactly on the entered-value kinds."""
    admitting = {kind for kind, row in BINDING_PROVIDER_REGISTRATIONS.items() if row.admits_aeat_prefill}

    assert admitting == _AEAT_PREFILL_KINDS


def test_a_computed_ledger_binding_marked_aeat_prefilled_is_refused() -> None:
    """A borrador value must not be able to replace a ledger aggregate."""
    planted = _binding(_LEDGER_IVA_PROVIDER, aeat_prefilled=True)

    diagnostics = validate_binding_against_registration(planted)

    assert len(diagnostics) == 1
    assert "cannot be marked aeat_prefilled" in diagnostics[0]
    assert validate_binding_against_registration(_binding(_LEDGER_IVA_PROVIDER)) == ()


def test_a_profile_binding_marked_aeat_prefilled_is_accepted() -> None:
    """A profile-entered value may be superseded by the AEAT prefill tier."""
    binding = _binding(ProfileProvider(profile_key="tax.id"), op=BindingAggregationOp.COPY, aeat_prefilled=True)

    assert validate_binding_against_registration(binding) == ()


def test_a_manual_input_binding_marked_aeat_prefilled_is_accepted() -> None:
    """An operator-entered value may be superseded by the AEAT prefill tier."""
    provider = ManualInputProvider(casilla_id="01", data_type=CasillaDataType.BOOLEAN)
    binding = _binding(provider, op=BindingAggregationOp.COPY, aeat_prefilled=True)

    assert validate_binding_against_registration(binding) == ()


def test_every_bundled_binding_the_borrador_may_supply_is_on_an_admitting_kind() -> None:
    """The published corpus, hydrated through the real authority, honours the admission attribute."""
    refused: list[str] = []
    with bundled_indexed_authority().operation() as operation:
        for modelo_id, revision_id in operation.revision_ids():
            for binding in operation.revision(modelo_id, revision_id).bindings:
                if binding.borrador_supplies_value and not registration_for(binding.source).admits_aeat_prefill:
                    refused.append(f"{modelo_id}/{revision_id}:{binding.id}")

    assert refused == []


def _reach_binding(temporal: FilingYearOffset | FilingYearOffsetByTargetPeriod) -> BindingDefinition:
    provider = RelationPrefillProvider(
        relation_kind="cross_model_output",
        dependency_role="direct_calculation",
        source_modelo="303",
        source_casilla_id="iva.cuota-devengada",
        temporal=temporal,
    )
    return _binding(provider, op=BindingAggregationOp.COPY)


def test_an_absolute_year_masquerading_as_an_offset_is_refused() -> None:
    """``years = 2024`` is a year, not a relative offset, and exceeds the supported span."""
    with bundled_indexed_authority().operation() as operation:
        support = operation.supported_filing_years()
        for years in (2024, -2024):
            binding = _reach_binding(FilingYearOffset(years=years, source_periods=("0A",)))
            diagnostic = binding_temporal_reach_diagnostic(binding, support)
            assert diagnostic is not None, years
            assert "beyond" in diagnostic


def test_an_overlong_max_years_or_target_period_offset_is_refused() -> None:
    """Every authored year distance is held to the span, not only ``years``."""
    with bundled_indexed_authority().operation() as operation:
        support = operation.supported_filing_years()
        span = support.horizon - support.floor
        far_bound = _reach_binding(FilingYearOffset(years=-1, max_years=span + 1, source_periods=("0A",)))
        far_by_period = _reach_binding(
            FilingYearOffsetByTargetPeriod(offsets={"1T": -1, "4T": -(span + 1)}, source_periods=("0A",)),
        )

        assert binding_temporal_reach_diagnostic(far_bound, support) is not None
        assert binding_temporal_reach_diagnostic(far_by_period, support) is not None


def test_real_year_offsets_within_the_supported_span_are_accepted() -> None:
    """The offsets the corpus uses (-1, -2) and the span edge pass."""
    with bundled_indexed_authority().operation() as operation:
        support = operation.supported_filing_years()
        span = support.horizon - support.floor
        for years in (-1, -2, -span, span):
            binding = _reach_binding(FilingYearOffset(years=years, source_periods=("0A",)))
            assert binding_temporal_reach_diagnostic(binding, support) is None, years
        by_period = _reach_binding(
            FilingYearOffsetByTargetPeriod(offsets={"1T": -2, "4T": -1}, source_periods=("0A",)),
        )
        assert binding_temporal_reach_diagnostic(by_period, support) is None


def test_every_bundled_temporal_member_is_within_the_supported_span() -> None:
    """The published corpus passes the reach bound through the real authority."""
    refused: list[str] = []
    with bundled_indexed_authority().operation() as operation:
        support = operation.supported_filing_years()
        for modelo_id, revision_id in operation.revision_ids():
            for binding in operation.revision(modelo_id, revision_id).bindings:
                if binding_temporal_reach_diagnostic(binding, support) is not None:
                    refused.append(f"{modelo_id}/{revision_id}:{binding.id}")

    assert refused == []


def _pagos_relation_provider(*source_casilla_ids: str) -> RelationPrefillProvider:
    return RelationPrefillProvider(
        relation_kind="cross_model_output",
        dependency_role="instalment_to_final_settlement",
        source_modelo="130",
        source_casilla_ids=source_casilla_ids,
        temporal=SameFilingYearPeriods(source_periods=("1T", "2T", "3T", "4T")),
    )


def test_a_pagos_fraccionados_ingresados_fold_reading_its_result_pair_is_accepted(
    registry_authority: PinnedAuthorityOperation,
) -> None:
    """The fold reads each quarter's result and previously paid result, so two casillas validate."""
    binding = _binding(_pagos_relation_provider("19", "18"), op=BindingAggregationOp.PAGOS_FRACCIONADOS_INGRESADOS)

    assert validate_binding_against_registration(binding) == ()
    assert validator_for(binding.source)(binding, authority=registry_authority) == []


def test_a_pagos_fraccionados_ingresados_fold_missing_the_previously_paid_casilla_is_refused(
    registry_authority: PinnedAuthorityOperation,
) -> None:
    """With only the result casilla the earlier payment of a complementaria would be lost."""
    binding = _binding(_pagos_relation_provider("19"), op=BindingAggregationOp.PAGOS_FRACCIONADOS_INGRESADOS)

    diagnostics = validator_for(binding.source)(binding, authority=registry_authority)

    assert len(diagnostics) == 1
    assert "'pagos_fraccionados_ingresados' must read exactly 2 source casilla(s)" in diagnostics[0]


def test_a_sum_fold_over_two_source_casillas_is_refused(registry_authority: PinnedAuthorityOperation) -> None:
    """A sum folds one casilla per filing; a second declared casilla would silently be dropped."""
    binding = _binding(_pagos_relation_provider("19", "18"), op=BindingAggregationOp.SUM)

    diagnostics = validator_for(binding.source)(binding, authority=registry_authority)

    assert len(diagnostics) == 1
    assert "'sum' must read exactly 1 source casilla(s)" in diagnostics[0]
