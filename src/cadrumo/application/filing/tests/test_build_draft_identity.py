"""Contract tests for identity fields populated by the production build_draft path.

:class:`ModeloDraft.subject_tax_id` and :class:`ModeloDraft.snapshot_ref`
are required on the model. The production ``build_draft`` entry point
must populate both fields: ``subject_tax_id`` from the validated profile
substrate and ``snapshot_ref`` from the resolved registry snapshot.
Without a contract test exercising the real ``build_draft``, a
regression that stopped wiring either field would fail only at the
model boundary, away from the builder code that owns the data.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import cast

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.casilla_membership import format_noncanonical_casilla_reference
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.schema import ModeloRevision
from ....domain.filing.errors import ModeloBuilderError
from ....domain.iva.regimen_simplificado_rows import M303RegimenSimplificadoScope, M303RegimenSimplificadoScopeDecision
from ..draft_construction import build_draft, filing_period_date
from ..runtime import ModeloOperatorProfile, RegistrySchemaAccessor, build_runtime_schema_provider

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_M130_INGRESOS_CASILLA: CasillaId = validated_casilla_id("01", surface="_M130_INGRESOS_CASILLA")
_M130_GASTOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id(
    "gastos-deducibles-previos", surface="_M130_GASTOS_PREVIOS_CASILLA"
)
_M130_PAGOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id("05", surface="_M130_PAGOS_PREVIOS_CASILLA")
_M130_RETENCIONES_CASILLA: CasillaId = validated_casilla_id("06", surface="_M130_RETENCIONES_CASILLA")
_M130_AGRARIAN_VOLUME_CASILLA: CasillaId = validated_casilla_id("08", surface="_M130_AGRARIAN_VOLUME_CASILLA")
_M130_AGRARIAN_WITHHELD_CASILLA: CasillaId = validated_casilla_id("10", surface="_M130_AGRARIAN_WITHHELD_CASILLA")
_M130_HOME_DEDUCTION_CASILLA: CasillaId = validated_casilla_id("16", surface="_M130_HOME_DEDUCTION_CASILLA")
_M130_PRIOR_RETURN_CASILLA: CasillaId = validated_casilla_id("18", surface="_M130_PRIOR_RETURN_CASILLA")
_M303_PREVIOUS_COMPENSATION_CASILLA: CasillaId = validated_casilla_id(
    "iva.compensacion-pendiente-periodos-anteriores",
    surface="_M303_PREVIOUS_COMPENSATION_CASILLA",
)
_M303_REGIMEN_GENERAL_RESULT_CASILLA: CasillaId = validated_casilla_id(
    "iva.resultado-regimen-general",
    surface="_M303_REGIMEN_GENERAL_RESULT_CASILLA",
)
# The reused-printed-number invariant is about a printed number that two
# casillas share, not about any one modelo. Modelo 193's 2025 filing-grade
# revision has genuine reuses (Modelo 200's 2025 edition, which this test used,
# is calculation grade and refuses a filing snapshot). The pair itself is
# re-sourced from that revision below rather than transcribed, so the test
# cannot outlive the reuse it describes.
_REUSED_NUMBER_MODELO = "193"
_REUSED_NUMBER_FILING_YEAR = 2025
_REUSED_NUMBER_PERIOD_CODE = "0A"


@pytest.fixture(autouse=True)
def _pinned_fact_scope() -> Iterator[None]:
    """Keep every boundary construction in this module on one explicit authority."""
    with validating_governed_facts(PublishedGovernedFactSource()):
        yield


def _profile() -> ModeloOperatorProfile:
    with validating_governed_facts(PublishedGovernedFactSource()):
        return ModeloOperatorProfile(
            tax_id="12345678Z",
            display_name="build_draft identity contract",
        )


def _schema_provider(
    *, filing_year: int, period: Period, modelos: tuple[str, ...], operation: PinnedAuthorityOperation
) -> RegistrySchemaAccessor:
    """Project the leased published generation through the production filing seam."""
    return build_runtime_schema_provider(
        modelos=modelos,
        filing_year=filing_year,
        period=period,
        operation=operation,
    )


def _general_m303_scope() -> M303RegimenSimplificadoScopeDecision:
    return M303RegimenSimplificadoScopeDecision(
        scope=M303RegimenSimplificadoScope.from_registry("not_claimed"),
    )


def test_build_draft_populates_subject_tax_id_and_snapshot_ref(operation: PinnedAuthorityOperation) -> None:
    """The production build_draft path populates both identity fields.

    This contract test pins that a freshly built draft carries the
    validated taxpayer identity and the registry snapshot reference
    resolved during the build.
    """

    draft = build_draft(
        operation=pinned_operation_for_tests(),
        modelo="130",
        period=Period.from_year_and_code(2026, "1T"),
        profile=_profile(),
        inputs={
            _M130_INGRESOS_CASILLA: Decimal("10000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("4000"),
            "modelo-130-estimacion-directa-modalidad": "directa_normal",
            _M130_PAGOS_PREVIOS_CASILLA: Decimal("250"),
            _M130_RETENCIONES_CASILLA: Decimal("100"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("2000"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("10"),
            # Binding IDs are extracted from the flat inputs dict via
            # _decimal_inputs_for_ids(inputs, decimal_binding_ids).
            "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
            "modelo-130-pagos-fraccionados-anteriores": Decimal("250"),
            # Casilla 15 is previous_filing-bound (modelo-130-resultados-
            # negativos-anteriores). For Q1 the prior-quarter anchor is
            # absent by design (max_year_delta=0, no prior trimestre in
            # the same ejercicio). Supplying it as a casilla input would
            # violate the smuggled-binding guard; the formula
            # engine materialises it as Decimal("0") via the absent-by-
            # design path with provenance marker on the CasillaObservation.
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
        schema_provider=_schema_provider(
            modelos=("130",),
            filing_year=2026,
            period=Period.from_year_and_code(2026, "1T"),
            operation=operation,
        ),
    )

    assert draft.subject_tax_id is not None
    assert draft.subject_tax_id == "12345678Z"
    assert draft.subject_tax_id == draft.profile_tax_id

    snapshot = operation.snapshot("130", filing_year=2026, period="1T", on=date(2026, 4, 1))

    assert draft.snapshot_ref is not None
    assert draft.snapshot_ref.modelo == "130"
    assert draft.snapshot_ref.revision_id == snapshot.revision.id
    assert draft.snapshot_ref.modelo_year == 2026
    assert draft.snapshot_ref.period == "1T"


def test_build_draft_rejects_whitespace_padded_casilla_input_key(operation: PinnedAuthorityOperation) -> None:
    """The filing builder must not silently ignore an inexact casilla key."""
    period = Period.from_year_and_code(2026, "1T")

    with pytest.raises(ModeloBuilderError, match=re.escape("application.filing.build_draft.errors.input_key_padded")):
        build_draft(
            operation=pinned_operation_for_tests(),
            modelo="130",
            period=period,
            profile=_profile(),
            inputs={
                cast(CasillaId, " 01"): Decimal("10000"),
            },
            schema_provider=_schema_provider(modelos=("130",), filing_year=2026, period=period, operation=operation),
        )


@pytest.mark.parametrize(
    ("casilla_id", "reference_kind", "expected_fragment"),
    [
        (
            _M303_PREVIOUS_COMPENSATION_CASILLA,
            "printed_number",
            "iva.compensacion-pendiente-periodos-anteriores",
        ),
        (
            _M303_REGIMEN_GENERAL_RESULT_CASILLA,
            "export_ref",
            _M303_REGIMEN_GENERAL_RESULT_CASILLA,
        ),
    ],
    ids=("printed-number", "export-ref"),
)
def test_build_draft_rejects_noncanonical_casilla_reference_token(
    operation: PinnedAuthorityOperation,
    casilla_id: CasillaId,
    reference_kind: str,
    expected_fragment: str,
) -> None:
    """Printed numbers and export refs must not be accepted as input casilla references."""
    period = Period.from_year_and_code(2026, "1T")
    snapshot = operation.snapshot("303", filing_year=2026, period=period.code, on=date(2026, 4, 1))
    casilla = next(c for c in snapshot.revision.casillas if c.id == casilla_id)
    if reference_kind == "printed_number":
        input_key = casilla.number
        assert input_key != casilla.id
    else:
        input_key = next(ref for ref in casilla.export_refs if ref != casilla.id)

    with pytest.raises(
        ModeloBuilderError, match=re.escape("application.filing.build_draft.errors.input_key_noncanonical_casilla")
    ) as exc_info:
        build_draft(
            operation=pinned_operation_for_tests(),
            modelo="303",
            period=period,
            profile=_profile(),
            inputs={
                input_key: Decimal("100.00"),
            },
            schema_provider=_schema_provider(modelos=("303",), filing_year=2026, period=period, operation=operation),
        )

    # The refusal renders through the locale catalogue, so the offending token
    # and the canonical casilla it should have named live in the TYPED context,
    # not in str(exc) -- which is only the message key.
    assert exc_info.value.context is not None
    context = dict(exc_info.value.context)
    input_keys = context["input_keys"]
    assert isinstance(input_keys, tuple)
    assert input_key in input_keys
    noncanonical_references = context["noncanonical_references"]
    assert isinstance(noncanonical_references, tuple)
    reference = next(ref for ref in noncanonical_references if isinstance(ref, dict) and ref["token"] == input_key)
    assert isinstance(reference, dict)
    canonical_casilla_ids = reference["canonical_casilla_ids"]
    assert isinstance(canonical_casilla_ids, tuple)
    assert casilla.id in canonical_casilla_ids
    assert expected_fragment in (casilla.id, *canonical_casilla_ids)


def _reused_printed_number(revision: ModeloRevision) -> tuple[str, tuple[CasillaId, ...]]:
    """Return a printed number the revision genuinely reuses, with its candidates.

    Re-sourced from the live revision rather than transcribed, so that if the
    reuse is ever resolved this test fails loudly instead of asserting a
    condition the registry no longer has.
    """
    by_number: dict[str, list[CasillaId]] = {}
    for casilla in revision.casillas:
        if casilla.number and casilla.number != casilla.id:
            by_number.setdefault(casilla.number, []).append(casilla.id)
    reused = {number: tuple(sorted(ids)) for number, ids in by_number.items() if len(ids) > 1}
    assert reused, "revision no longer reuses any printed number across casillas"
    number = sorted(reused)[0]
    return number, reused[number]


def test_build_draft_rejects_ambiguous_reused_printed_number(operation: PinnedAuthorityOperation) -> None:
    """A reused printed number must fail before any filing calculation can run.

    The invariant is the AMBIGUITY, not the modelo: when one printed number
    names two casillas, build_draft cannot infer which the operator meant, so
    it must refuse rather than silently pick one. What separates this from the
    single-candidate refusal next door is that the typed context names MORE
    THAN ONE canonical candidate -- that is the ambiguity, asserted here.
    """
    period = Period.from_year_and_code(_REUSED_NUMBER_FILING_YEAR, _REUSED_NUMBER_PERIOD_CODE)
    snapshot = operation.snapshot(
        _REUSED_NUMBER_MODELO,
        filing_year=_REUSED_NUMBER_FILING_YEAR,
        period=_REUSED_NUMBER_PERIOD_CODE,
    )
    printed_number, candidates = _reused_printed_number(snapshot.revision)
    assert len(candidates) > 1

    with pytest.raises(
        ModeloBuilderError, match=re.escape("application.filing.build_draft.errors.input_key_noncanonical_casilla")
    ) as exc_info:
        build_draft(
            operation=pinned_operation_for_tests(),
            modelo=_REUSED_NUMBER_MODELO,
            period=period,
            profile=_profile(),
            inputs={
                printed_number: Decimal("100.00"),
            },
            schema_provider=_schema_provider(
                modelos=(_REUSED_NUMBER_MODELO,),
                filing_year=_REUSED_NUMBER_FILING_YEAR,
                period=period,
                operation=operation,
            ),
        )

    # The refusal renders through the locale catalogue, so the ambiguity lives
    # in the TYPED context rather than in str(exc), which is only the key.
    assert exc_info.value.context is not None
    context = dict(exc_info.value.context)
    input_keys = context["input_keys"]
    assert isinstance(input_keys, tuple)
    assert printed_number in input_keys
    noncanonical_references = context["noncanonical_references"]
    assert isinstance(noncanonical_references, tuple)
    reference = next(ref for ref in noncanonical_references if isinstance(ref, dict) and ref["token"] == printed_number)
    canonical_casilla_ids = reference["canonical_casilla_ids"]
    assert isinstance(canonical_casilla_ids, tuple)
    # Every casilla the registry says shares the number is offered back, so the
    # operator can disambiguate. Dropping one would make the refusal a guess.
    assert canonical_casilla_ids == candidates

    # The shared vocabulary for that same real token renders as an ambiguity
    # rather than as a single-candidate correction.
    rendered = format_noncanonical_casilla_reference(printed_number, canonical_casilla_ids)
    assert rendered == f"{printed_number!r} is ambiguous; candidate casilla.id values: {', '.join(candidates)}"


def test_typed_extended_and_event_periods_resolve_filing_date_context() -> None:
    """Typed non-standard registry periods still supply the calculation date axis."""

    assert filing_period_date(
        Period.from_year_and_code(2025, "EXT-1T"), authority=pinned_operation_for_tests()
    ) == date(2025, 3, 31)
    assert filing_period_date(
        Period.from_year_and_code(2025, "EXT-4T"), authority=pinned_operation_for_tests()
    ) == date(2025, 12, 31)
