"""An empty withholding period calculates at zero, proven only once the profile states it paid nothing.

RIRPF art. 108.1 and the Modelo 111 instructions: no declaration is presented
for a period in which no income subject to retención was paid, while one is due
where such income was paid without retención. Empty records cannot tell the two
apart, so the zero is local preparation either way: stated, it rests on the
filer's own answer; unstated, it rests on nothing, and its note withholds
checking, exporting and filing until the profile question that settles it is
answered. A modelo with no such question is refused, since nothing could clear
its zero.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot

from ....core.aggregation import BindingSourceKind
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ....domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from ....domain.calculations.registry.form_codes import form_for_role
from ....domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.user_profile.labels import profile_field_label_key
from ...calculations.m111_no_retenciones import M111_NO_RETENCIONES_PROFILE_PATH
from ...calculations.m115_no_relevant_payments import M115_NO_RELEVANT_PAYMENT_PROFILE_PATH
from ...modelo.bucket_unrouted_source_issues import unrouted_source_issues
from ...modelo.calculation_note_gate import gate_refuses
from ...modelo.calculation_notes import CALCULATION_NOTE_ATTENTION, PROFILE_REASONS, note_fact_text
from ...modelo.printed_boxes import PrintedBoxes
from ...modelo.work_form_findings import ModeloFormAttention
from ..errors import RetencionesWindowEmptyError
from ..modelo_bindings_retenciones import RetencionesAggregationSourceResolver
from ..retencion_observations_repository import RetencionObservationPorts
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from ..terminal_origin_audit import collect_terminal_origin_diagnostics
from .received_invoice_withholding_support import (
    NATURAL_PERSON_PROFESSIONAL_NIF,
    EmptyRetencionStore,
    invoice_catalogue_ports,
    professional_fee_quarter,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbb0111"
_YEAR = filing_year_envelope().horizon
_STATED = frozenset({(_YEAR, "1T")})


def _context(
    modelo: str, period: str, operation: PinnedAuthorityOperation, *, year: int = _YEAR
) -> CalculationSourceContext:
    return CalculationSourceContext(
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=year,
        period=Period.from_year_and_code(year, period),
        revision=published_snapshot(modelo, filing_year=year, period=period).revision,
        operation=operation,
    )


def _resolver(
    *,
    m111: frozenset[tuple[int, str]] = frozenset(),
    m115: frozenset[tuple[int, str]] = frozenset(),
) -> RetencionesAggregationSourceResolver:
    return RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        m111_no_retenciones_periods=m111,
        m115_no_relevant_payment_periods=m115,
    )


def _assert_zero_resting_on(resolution: CalculationSourceResolution, *, modelo: str, path: str) -> None:
    assert resolution.binding_values
    assert set(resolution.binding_values.values()) == {Decimal("0")}
    (origin,) = resolution.provenance
    assert origin.source_ref == f"profile:{_BUCKET}:{path}:{_YEAR}:1T"
    assert origin.terminal_origin is TerminalOriginClass.PROFILE_FIELD
    assert origin.resolved_binding_source is BindingSourceKind.RETENCIONES_AGGREGATION
    (note,) = resolution.diagnostics
    assert note.reason == "withholding_period_attested_empty"
    # Stated, the zero is proven: nothing withholds checking, exporting or filing it.
    assert not gate_refuses(note.reason, None, None)
    assert note.legal_refs == ("rd-439-2007:art-108",)
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.WITHHOLDING_PERIOD_ATTESTED_EMPTY
    assert dict(note.fact.values) == {
        "modelo": modelo,
        "start": date(_YEAR, 1, 1).isoformat(),
        "end": date(_YEAR, 3, 31).isoformat(),
    }


def test_a_stated_modelo_111_quarter_without_retenciones_calculates_at_zero(
    operation: PinnedAuthorityOperation,
) -> None:
    context = _context("111", "1T", operation)
    resolver = _resolver(m111=_STATED)

    assert resolver.unworkable_window_refusal(context) is None
    resolution = resolver.resolve(context)

    _assert_zero_resting_on(resolution, modelo="111", path=M111_NO_RETENCIONES_PROFILE_PATH)
    # The profile is a declared origin of the family, so the route audit has nothing to report.
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def test_a_stated_modelo_115_quarter_rests_on_its_own_profile_answer(operation: PinnedAuthorityOperation) -> None:
    context = _context("115", "1T", operation)

    resolution = _resolver(m115=_STATED).resolve(context)

    _assert_zero_resting_on(resolution, modelo="115", path=M115_NO_RELEVANT_PAYMENT_PROFILE_PATH)
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def _assert_unstated_zero(resolution: CalculationSourceResolution, *, modelo: str, path: str, period: str) -> None:
    """The zero rests on no terminal origin, and its one note names the profile question that settles it."""
    assert resolution.binding_values
    assert set(resolution.binding_values.values()) == {Decimal("0")}
    assert resolution.unresolved_binding_ids == ()
    assert resolution.provenance == ()
    (note,) = resolution.diagnostics
    assert note.reason == "withholding_period_unstated_empty"
    assert note.legal_refs == ("rd-439-2007:art-108",)
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.WITHHOLDING_PERIOD_UNSTATED_EMPTY
    window = Period.from_year_and_code(_YEAR, period)
    assert dict(note.fact.values) == {
        "modelo": modelo,
        "start": window.start_date.isoformat(),
        "end": window.end_date.isoformat(),
        "field": path,
    }


@pytest.mark.parametrize(
    ("modelo", "period", "m111", "m115", "path"),
    (
        ("111", "2T", _STATED, frozenset(), M111_NO_RETENCIONES_PROFILE_PATH),
        ("111", "1T", frozenset({(_YEAR - 1, "1T")}), frozenset(), M111_NO_RETENCIONES_PROFILE_PATH),
        ("111", "1T", frozenset(), _STATED, M111_NO_RETENCIONES_PROFILE_PATH),
        ("115", "1T", _STATED, frozenset(), M115_NO_RELEVANT_PAYMENT_PROFILE_PATH),
    ),
    ids=("another-quarter", "another-year", "the-115-answer", "the-111-answer"),
)
def test_only_the_modelos_own_answer_for_that_period_proves_an_empty_window(
    modelo: str,
    period: str,
    m111: frozenset[tuple[int, str]],
    m115: frozenset[tuple[int, str]],
    path: str,
    operation: PinnedAuthorityOperation,
) -> None:
    resolution = _resolver(m111=m111, m115=m115).resolve(_context(modelo, period, operation))

    _assert_unstated_zero(resolution, modelo=modelo, path=path, period=period)


@pytest.mark.parametrize(
    ("modelo", "path"),
    (("111", M111_NO_RETENCIONES_PROFILE_PATH), ("115", M115_NO_RELEVANT_PAYMENT_PROFILE_PATH)),
)
def test_an_unstated_empty_quarter_calculates_at_zero_and_waits_on_the_profile_question(
    modelo: str, path: str, operation: PinnedAuthorityOperation
) -> None:
    context = _context(modelo, "2T", operation)
    resolver = _resolver()

    assert resolver.unworkable_window_refusal(context) is None
    resolution = resolver.resolve(context)

    _assert_unstated_zero(resolution, modelo=modelo, path=path, period="2T")
    # An empty fold: the zero claims no terminal origin, so the route audit has nothing to report.
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()
    (note,) = resolution.diagnostics
    (kept,) = unrouted_source_issues(resolution.diagnostics, PrintedBoxes(numbers={}))
    assert (kept.reason, kept.source_ref, kept.fact) == (note.reason, note.source_ref, note.fact)
    # It withholds checking, exporting and filing, and is put right in the profile.
    assert gate_refuses(note.reason, None, None)
    assert CALCULATION_NOTE_ATTENTION[note.reason] is ModeloFormAttention.BLOCKS
    assert note.reason in PROFILE_REASONS
    label = profile_field_label_key(*path.split(".", 1))
    assert note.fact is not None
    for language in OutputLanguage:
        words = note_fact_text(note.fact, locale=language.value)
        assert tr(label, locale=language.value) in words
        assert path not in words
        assert "{" not in words


def test_an_unstated_empty_modelo_111_quarter_fills_every_box_with_zero_in_every_supported_year(
    operation: PinnedAuthorityOperation,
) -> None:
    for year in filing_year_envelope().years:
        snapshot = published_snapshot("111", filing_year=year, period="2T")
        resolution = _resolver().resolve(_context("111", "2T", operation, year=year))
        result = calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, resolution.binding_values),
            binding_values=resolution.binding_values,
            date_context={"filing_period": Period.from_year_and_code(year, "2T").end_date},
        )

        assert [note.reason for note in resolution.diagnostics] == ["withholding_period_unstated_empty"], year
        assert result.values, year
        assert set(result.values.values()) == {Decimal("0")}, year


def test_a_withholding_modelo_without_a_profile_question_keeps_refusing_an_empty_window(
    operation: PinnedAuthorityOperation,
) -> None:
    """Modelo 180 reads the year's Modelo 115 windows and has no question that could clear an empty year."""
    context = _context(form_for_role("withholding.lease_annual", authority=operation), "0A", operation)
    resolver = _resolver()

    refusal = resolver.unworkable_window_refusal(context)
    with pytest.raises(RetencionesWindowEmptyError) as refused:
        resolver.resolve(context)

    assert refusal is not None
    assert (
        refusal.translated_message
        == refused.value.translated_message
        == "application.aggregation.retenciones.window_empty"
    )
    assert refused.value.operation_next_step(OutputLanguage.ES) is None


def test_a_recorded_retencion_is_declared_whatever_the_profile_states(operation: PinnedAuthorityOperation) -> None:
    """The statement only fills an empty window; it never removes a retención the records hold."""
    invoices, movements = professional_fee_quarter(
        _YEAR,
        tax_id=NATURAL_PERSON_PROFESSIONAL_NIF,
        irpf_category="actividad_economica",
        bucket_id=_BUCKET,
        authority=operation,
    )
    resolver = RetencionesAggregationSourceResolver(
        ports=RetencionObservationPorts(repository=EmptyRetencionStore()),
        m111_no_retenciones_periods=_STATED,
        invoice_catalogue=invoice_catalogue_ports(invoices, movements),
    )

    resolution = resolver.resolve(_context("111", "1T", operation))

    assert Decimal("45.00") in resolution.binding_values.values()
    assert resolution.diagnostics == ()
    assert {row.terminal_origin for row in resolution.provenance} == {TerminalOriginClass.PERCEPTOR_OBSERVATION}
