"""The WithholdingSourceResolver materialises the M190 percepciones count.

Drives the REAL encrypted store plus a typed registry-shaped revision:
the resolver reads persisted per-perceptor-clave
:class:`WithholdingObservation` records and materialises the DISTINCT
(perceptor, clave, subclave) count for a ``percepcion_count`` binding. Empty
store -> zero count + a non-blocking advisory (a nil filer must still
calculate), never a hard refusal. A filer whose schedule makes Modelo 111
monthly is refused instead of receiving a quarterly-only count.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import NoReturn

import pytest

from ....core.aggregation import (
    AggregationCaptureKind,
    BindingAggregation,
    BindingAggregationOp,
    BindingSourceKind,
    RetencionClave,
)
from ....core.modelo import Modelo
from ....core.period import Period
from ....domain.calculations.registry import authority as registry_authority
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema import BindingDefinition, ModeloRevision
from ....domain.calculations.registry.schema_references import PeriodSelector
from ....domain.calculations.registry.withholding_bindings import WithholdingObservation
from ....domain.user_profile.values import UserProfileFact
from ...modelo.work_profile import ModeloWorkProfile
from .. import withholding_source
from ..percepciones_observations_repository import PercepcionObservationPorts
from ..retencion_observations_repository import RetencionObservationPorts
from ..retenciones import RetencionObservation
from ..source_mesh import CalculationSourceContext
from ..withholding_filing_cadence import WithholdingFilingCadenceError
from ..withholding_source import WithholdingSourceResolver, annual_withholding_periodic_source
from .withholding_filer_profile_support import (
    LARGE_COMPANY_FACTS,
    PUBLIC_ADMINISTRATION_FACTS,
    withholding_work_profile,
)
from .withholding_observation_support import perceptor_observation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_PERCEPCION_BINDING_ID = "modelo-190-percepciones-anual"
_M190_WITHHOLDING_LEGAL_REFS = (
    "ley-35-2006:art-99",
    "orden-eha-3127-2009:art-1",
    "orden-hac-1431-2025:art-2",
    "rd-439-2007:art-108",
    "rd-439-2007:art-80",
    "ley-35-2006:art-101",
    "rd-439-2007:art-86",
    "ley-58-2003:art-93",
)
_M190_WITHHOLDING_SOURCE_REFS = (
    "aeat-dr-190-2025",
    "aeat-modelo-190-instructions-2025",
    "boe-modelo-190-2025-form",
)


class _InMemoryPercepcionObservationRepository:
    """Protocol-conforming inward fake for resolver behavior tests."""

    def __init__(self) -> None:
        self._windows: dict[tuple[str, int, str], tuple[WithholdingObservation, ...]] = {}

    def replace_observations(
        self,
        *,
        modelo: str,
        filing_year: int,
        period: Period,
        observations: Sequence[WithholdingObservation],
        source_kind: AggregationCaptureKind,
        captured_at: datetime | None = None,
        source_metadata: Mapping[str, str] | None = None,
    ) -> None:
        del source_kind, captured_at, source_metadata
        self._windows[(modelo, filing_year, period.registry_token)] = tuple(observations)

    def load_observations(self, modelo: str, period: Period) -> tuple[WithholdingObservation, ...]:
        return self._windows.get((modelo, period.filing_year, period.registry_token), ())

    def load_annual_source_observations(
        self,
        source_modelo: str,
        filing_year: int,
    ) -> tuple[WithholdingObservation, ...]:
        return tuple(
            observation
            for (modelo, year, period), observations in self._windows.items()
            if modelo == source_modelo and year == filing_year and period.endswith("T")
            for observation in observations
        )


class _EmptyRetencionObservationRepository:
    """Protocol-conforming inward fake: no captured retención allocations."""

    def replace_observations(
        self,
        *,
        modelo: str,
        filing_year: int,
        period: Period,
        observations: Sequence[RetencionObservation],
        source_kind: AggregationCaptureKind,
        captured_at: datetime | None = None,
        source_metadata: Mapping[str, str] | None = None,
    ) -> None:
        del modelo, filing_year, period, observations, source_kind, captured_at, source_metadata

    def load_observations(self, modelo: str, period: Period) -> tuple[RetencionObservation, ...]:
        del modelo, period
        return ()

    def load_annual_source_observations(self, source_modelo: str, filing_year: int) -> tuple[RetencionObservation, ...]:
        del source_modelo, filing_year
        return ()

    def load_source_observations_through_year(
        self,
        source_modelo: str,
        last_filing_year: int,
    ) -> tuple[RetencionObservation, ...]:
        del source_modelo, last_filing_year
        return ()


def _resolver(repository: _InMemoryPercepcionObservationRepository) -> WithholdingSourceResolver:
    return WithholdingSourceResolver(
        ports=PercepcionObservationPorts(repository=repository),
        retencion_ports=RetencionObservationPorts(repository=_EmptyRetencionObservationRepository()),
    )


def _revision_with(*bindings: BindingDefinition) -> ModeloRevision:
    return ModeloRevision(
        id="2024-y-siguientes",
        localization_key="test.schema.revision.2024-y-siguientes.label",
        valid_from=date(2024, 1, 1),
        period_selector=PeriodSelector(year_from=2024, periods=("0A",)),
        legal_refs=_M190_WITHHOLDING_LEGAL_REFS,
        source_refs=_M190_WITHHOLDING_SOURCE_REFS,
        bindings=bindings,
    )


def _percepcion_binding() -> BindingDefinition:
    return BindingDefinition(
        id=_PERCEPCION_BINDING_ID,
        provider={"kind": "withholding", **{"fact": "percepcion_count"}},
        value={"data_type": "money", "channel": "decimal"},
        aggregation=BindingAggregation(op=BindingAggregationOp.COUNT_DISTINCT),
        legal_refs=_M190_WITHHOLDING_LEGAL_REFS,
        source_refs=_M190_WITHHOLDING_SOURCE_REFS,
    )


def _non_withholding_revision() -> ModeloRevision:
    return ModeloRevision(
        id="303-no-withholding-test",
        localization_key="test.schema.revision.303-no-withholding-test.label",
        valid_from=date(2024, 1, 1),
        period_selector=PeriodSelector(years=(2024,), periods=("1T",)),
        legal_refs=("ley-37-1992:art-1",),
        source_refs=("test-no-withholding-binding",),
    )


def _context(
    revision: ModeloRevision,
    profile: ModeloWorkProfile | None,
    *,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceContext:
    return CalculationSourceContext(
        operation=operation,
        bucket_id="operator",
        modelo="190",
        filing_year=2024,
        period=Period.from_year_and_code(2024, "0A"),
        revision=revision,
        profile=profile,
    )


def test_resolver_materialises_distinct_percepcion_count(authority_operation: PinnedAuthorityOperation) -> None:
    """One perceptor under two claves -> percepciones count of 2 from the store."""
    binding = _percepcion_binding()
    period = Period.from_year_and_code(2024, "1T")
    repository = _InMemoryPercepcionObservationRepository()
    repository.replace_observations(
        modelo="111",
        filing_year=2024,
        period=period,
        observations=[
            perceptor_observation("00001500M", RetencionClave.from_registry("A")),
            perceptor_observation("00001500M", RetencionClave.from_registry("G")),
            perceptor_observation("00001501Y", RetencionClave.from_registry("A")),
        ],
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    resolution = _resolver(repository).resolve(
        _context(_revision_with(binding), withholding_work_profile(authority_operation), operation=authority_operation),
    )

    assert resolution.binding_values == {binding.id: Decimal(3)}
    assert resolution.diagnostics == ()


def _two_quarter_repository() -> _InMemoryPercepcionObservationRepository:
    repository = _InMemoryPercepcionObservationRepository()
    repository.replace_observations(
        modelo="111",
        filing_year=2024,
        period=Period.from_year_and_code(2024, "1T"),
        observations=[perceptor_observation("00001500M", RetencionClave.from_registry("A"))],
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    repository.replace_observations(
        modelo="111",
        filing_year=2024,
        period=Period.from_year_and_code(2024, "2T"),
        observations=[
            perceptor_observation("00001500M", RetencionClave.from_registry("A")).model_copy(
                update={"transaction_date": date(2024, 4, 2)}
            ),
            perceptor_observation("00001501Y", RetencionClave.from_registry("G")),
        ],
        source_kind=AggregationCaptureKind.AGGREGATE_PULL,
    )
    return repository


def test_m190_resolver_folds_active_quarterly_m111_detail(authority_operation: PinnedAuthorityOperation) -> None:
    """Annual Modelo 190 reads its own detail from the active 111 projections."""
    binding = _percepcion_binding()

    resolution = _resolver(_two_quarter_repository()).resolve(
        _context(_revision_with(binding), withholding_work_profile(authority_operation), operation=authority_operation)
    )

    assert resolution.binding_values == {binding.id: Decimal(2)}
    assert len(resolution.provenance) == 3


@pytest.mark.parametrize(
    "facts",
    [LARGE_COMPANY_FACTS, PUBLIC_ADMINISTRATION_FACTS],
    ids=["large-company", "public-administration"],
)
def test_m190_refuses_a_monthly_m111_filer_instead_of_a_quarterly_only_count(
    authority_operation: PinnedAuthorityOperation,
    facts: tuple[UserProfileFact, ...],
) -> None:
    """Quarterly windows cannot hold a monthly filer's Modelo 111 detail, so no total is produced."""
    with pytest.raises(WithholdingFilingCadenceError) as raised:
        _resolver(_two_quarter_repository()).resolve(
            _context(
                _revision_with(_percepcion_binding()),
                withholding_work_profile(authority_operation, facts=facts),
                operation=authority_operation,
            )
        )

    assert raised.value.refusal_code == "withholding_annual_source_not_quarterly"
    context = raised.value.context
    assert context is not None
    assert context["annual_modelo"] == "190"
    assert context["modelo"] == "111"
    assert context["scheduled_periods"] == "01|02|03|04|05|06|07|08|09|10|11|12"
    assert context["unscheduled_quarters"] == "1T|2T|3T|4T"


def test_m190_refuses_when_no_filer_profile_was_loaded(authority_operation: PinnedAuthorityOperation) -> None:
    """An unknown cadence is refused rather than read as quarterly."""
    with pytest.raises(WithholdingFilingCadenceError) as raised:
        _resolver(_two_quarter_repository()).resolve(
            _context(_revision_with(_percepcion_binding()), None, operation=authority_operation)
        )

    assert raised.value.refusal_code == "withholding_filer_profile_absent"


def test_resolver_materialises_zero_with_advisory_on_empty_store(authority_operation: PinnedAuthorityOperation) -> None:
    """Empty store -> zero count materialised + a non-blocking advisory (not a refusal)."""
    binding = _percepcion_binding()
    resolution = _resolver(_InMemoryPercepcionObservationRepository()).resolve(
        _context(_revision_with(binding), withholding_work_profile(authority_operation), operation=authority_operation)
    )

    assert resolution.binding_values == {binding.id: Decimal(0)}
    assert len(resolution.diagnostics) == 1
    assert resolution.diagnostics[0].source_kind == "withholding"
    assert "materialised as zero" in resolution.diagnostics[0].message


def test_empty_store_advisory_is_routable_and_grounded(authority_operation: PinnedAuthorityOperation) -> None:
    """The empty-store advisory carries the durable reason, a remedy and the binding's own refs.

    A verification gate has to route on the reason rather than on prose, and the
    advisory must survive onto the persisted revision, so the reason is the
    dedicated ``withholding_detail_absent`` member rather than the shared
    ``source_issue``.
    """
    binding = _percepcion_binding()
    resolution = _resolver(_InMemoryPercepcionObservationRepository()).resolve(
        _context(_revision_with(binding), withholding_work_profile(authority_operation), operation=authority_operation)
    )

    diagnostic = resolution.diagnostics[0]
    assert diagnostic.reason == "withholding_detail_absent"
    assert diagnostic.binding_source is BindingSourceKind.WITHHOLDING
    assert diagnostic.remedy is not None
    assert "modelo aggregate surface" in diagnostic.remedy
    assert "attest every periodic window" in diagnostic.remedy
    assert diagnostic.legal_refs == tuple(sorted(_M190_WITHHOLDING_LEGAL_REFS))
    assert diagnostic.source_refs == tuple(sorted(_M190_WITHHOLDING_SOURCE_REFS))


def test_a_populated_store_raises_no_absence_advisory(authority_operation: PinnedAuthorityOperation) -> None:
    """The routable absence reason is raised only for a genuinely empty window."""
    resolution = _resolver(_two_quarter_repository()).resolve(
        _context(
            _revision_with(_percepcion_binding()),
            withholding_work_profile(authority_operation),
            operation=authority_operation,
        )
    )

    assert not [diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "withholding_detail_absent"]


def test_annual_withholding_periodic_source_reads_the_composition_table(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The gate's view of the folded periodic modelo is the resolver's own composition."""
    assert annual_withholding_periodic_source("190", authority=authority_operation) == Modelo("111")
    assert annual_withholding_periodic_source("193", authority=authority_operation) == Modelo("123")
    assert annual_withholding_periodic_source("115", authority=authority_operation) is None


def test_resolver_silent_when_revision_declares_no_withholding_binding() -> None:
    """A revision with no withholding binding resolves empty (no false advisory)."""
    with bundled_indexed_authority().operation() as operation:
        resolution = _resolver(_InMemoryPercepcionObservationRepository()).resolve(
            CalculationSourceContext(
                bucket_id="operator",
                modelo="303",
                filing_year=2024,
                period=Period.from_year_and_code(2024, "1T"),
                revision=_non_withholding_revision(),
                operation=operation,
            ),
        )

    assert resolution.binding_values == {}
    assert resolution.diagnostics == ()


def _forbid_default_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any default-generation opening fail, wherever the name is looked up."""

    def refuse() -> NoReturn:
        pytest.fail("a withholding helper opened the bundled default authority instead of the caller's pinned one")

    monkeypatch.setattr(registry_authority, "bundled_indexed_authority", refuse)


def test_withholding_helpers_do_not_name_the_default_authority() -> None:
    """The helper module has no handle on the shared default authority at all."""
    assert not hasattr(withholding_source, "bundled_indexed_authority")


def test_resolve_decides_cadence_and_disclosure_years_from_the_supplied_operation(
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both withholding authority reads receive the context's own pinned operation."""
    seen: list[tuple[str, object]] = []
    real_cadence = withholding_source.withholding_filer_cadence_for_work_profile
    real_years = withholding_source.modelo_193_pending_disclosure_years

    def cadence_spy(profile: ModeloWorkProfile | None, *, filing_year: int, operation: PinnedAuthorityOperation):
        seen.append(("cadence", operation))
        return real_cadence(profile, filing_year=filing_year, operation=operation)

    def years_spy(operation: PinnedAuthorityOperation):
        seen.append(("disclosure_years", operation))
        return real_years(operation)

    monkeypatch.setattr(withholding_source, "withholding_filer_cadence_for_work_profile", cadence_spy)
    monkeypatch.setattr(withholding_source, "modelo_193_pending_disclosure_years", years_spy)
    _forbid_default_authority(monkeypatch)
    profile = withholding_work_profile(authority_operation)

    binding = _percepcion_binding()
    resolution = _resolver(_two_quarter_repository()).resolve(
        _context(_revision_with(binding), profile, operation=authority_operation)
    )
    assert resolution.binding_values == {binding.id: Decimal(2)}

    resolver = _resolver(_InMemoryPercepcionObservationRepository())
    cadence = withholding_source.withholding_filer_cadence_for_work_profile(
        profile, filing_year=2024, operation=authority_operation
    )
    detail = resolver.load_calculation_detail(
        bucket_id="operator",
        modelo="193",
        period=Period.from_year_and_code(2024, "0A"),
        revision=_revision_with(binding),
        cadence=lambda: cadence,
        operation=authority_operation,
    )
    assert detail is not None

    assert [name for name, _ in seen].count("cadence") >= 1
    assert "disclosure_years" in [name for name, _ in seen]
    assert all(operation is authority_operation for _, operation in seen)
