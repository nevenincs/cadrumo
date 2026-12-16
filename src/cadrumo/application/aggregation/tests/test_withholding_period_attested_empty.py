"""A withholding period the profile states paid nothing subject to retención calculates at zero, and no other does.

RIRPF art. 108.1 and the Modelo 111 instructions: no declaration is presented
for a period in which no income subject to retención was paid. The zero is
therefore local preparation, and it rests on the filer's own statement: an
empty window without one is refused, naming the question and its answer.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot

from ....core.aggregation import BindingSourceKind
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ....domain.modelos.calculation_revision_sources import CalculationNoteSentence
from ....domain.user_profile.labels import profile_field_label_key
from ...calculations.m111_no_retenciones import M111_NO_RETENCIONES_PROFILE_PATH
from ...calculations.m115_no_relevant_payments import M115_NO_RELEVANT_PAYMENT_PROFILE_PATH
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


def _context(modelo: str, period: str, operation: PinnedAuthorityOperation) -> CalculationSourceContext:
    return CalculationSourceContext(
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, period),
        revision=published_snapshot(modelo, filing_year=_YEAR, period=period).revision,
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

    assert resolver.empty_window_refusal(context) is None
    resolution = resolver.resolve(context)

    _assert_zero_resting_on(resolution, modelo="111", path=M111_NO_RETENCIONES_PROFILE_PATH)
    # The profile is a declared origin of the family, so the route audit has nothing to report.
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


def test_a_stated_modelo_115_quarter_rests_on_its_own_profile_answer(operation: PinnedAuthorityOperation) -> None:
    context = _context("115", "1T", operation)

    resolution = _resolver(m115=_STATED).resolve(context)

    _assert_zero_resting_on(resolution, modelo="115", path=M115_NO_RELEVANT_PAYMENT_PROFILE_PATH)
    assert collect_terminal_origin_diagnostics(context.revision, resolution) == ()


@pytest.mark.parametrize(
    ("modelo", "period", "m111", "m115"),
    (
        ("111", "2T", _STATED, frozenset()),
        ("111", "1T", frozenset({(_YEAR - 1, "1T")}), frozenset()),
        ("111", "1T", frozenset(), _STATED),
        ("115", "1T", _STATED, frozenset()),
    ),
    ids=("another-quarter", "another-year", "the-115-answer", "the-111-answer"),
)
def test_only_the_modelos_own_answer_for_that_period_stands_for_an_empty_window(
    modelo: str,
    period: str,
    m111: frozenset[tuple[int, str]],
    m115: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(RetencionesWindowEmptyError):
        _resolver(m111=m111, m115=m115).resolve(_context(modelo, period, operation))


@pytest.mark.parametrize(
    ("modelo", "path"),
    (("111", M111_NO_RETENCIONES_PROFILE_PATH), ("115", M115_NO_RELEVANT_PAYMENT_PROFILE_PATH)),
)
def test_an_unstated_empty_quarter_is_refused_naming_the_question_and_its_answer(
    modelo: str, path: str, operation: PinnedAuthorityOperation
) -> None:
    with pytest.raises(RetencionesWindowEmptyError) as refused:
        _resolver().resolve(_context(modelo, "2T", operation))

    facts = {key: str(value) for key, value in (refused.value.context or {}).items()}
    assert facts["profile_path"] == path
    assert facts["answer"] == f"{_YEAR}:2T"
    assert refused.value.translated_message is not None
    for language in OutputLanguage:
        words = tr(str(refused.value.translated_message), locale=language.value, **facts)
        assert facts["question"] in words
        assert facts["answer"] in words
        assert facts["period"] in words
    label = profile_field_label_key(*path.split(".", 1))
    assert facts["question"] in {tr(label, locale=language.value) for language in OutputLanguage}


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
