"""End-to-end: M190 "número total de percepciones" resolves via the live withholding source (#28 P05).

Drives the REAL chain (no mocks): persist active quarterly Modelo 111
per-perceptor-clave WithholdingObservation rows into the encrypted store → the enrolled WithholdingSourceResolver materialises
the DISTINCT (perceptor, clave, subclave) count → the registry engine binds it onto
``decl.total-percepciones`` (now ``input_kind = "bound"`` after the P04 re-point,
replacing the nine op=sum quarterly relations). Proves percepciones > perceptores:
one perceptor under two claves counts as two percepciones.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.application.aggregation.tests.withholding_observation_support import perceptor_observation
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from .....application.aggregation.percepciones_observations_repository import PercepcionObservationPorts
from .....application.aggregation.retencion_observations_repository import RetencionObservationPorts
from .....application.aggregation.source_mesh import CalculationSourceContext
from .....application.aggregation.tests.withholding_filer_profile_support import withholding_work_profile
from .....application.aggregation.withholding_source import WithholdingSourceResolver
from .....core.aggregation import AggregationCaptureKind, RetencionClave
from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..percepciones_observations import PercepcionObservationRepositoryAdapter
from ..retencion_observations import RetencionObservationRepositoryAdapter
from .percepcion_observation_authoring import replace_percepcion_observations
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "36363636-3636-4363-8363-363636363636"
_TOTAL_PERCEPCIONES = validated_casilla_id("decl.total-percepciones", surface="test")


def test_m190_percepciones_count_resolves_distinct_from_store_to_bound_casilla(tmp_path: Path) -> None:
    """3 percepciones (one perceptor under 2 claves + a second) -> decl.total-percepciones == 3."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        annual_period = Period.from_year_and_code(2024, "0A")
        source_period = Period.from_year_and_code(2024, "2T")
        repository = PercepcionObservationRepositoryAdapter(objects=profile.repository)
        ports = PercepcionObservationPorts(repository=repository)
        replace_percepcion_observations(
            repository,
            modelo="111",
            filing_year=2024,
            period=source_period,
            source_kind=AggregationCaptureKind.AGGREGATE_PULL,
            observations=[
                perceptor_observation("00001500M", RetencionClave.from_registry("A")),
                perceptor_observation("00001500M", RetencionClave.from_registry("G")),
                perceptor_observation("00001501Y", RetencionClave.from_registry("A")),
            ],
        )
        snapshot = published_authority_operation().snapshot("190", filing_year=2024, period="0A")
        with bundled_indexed_authority().operation() as operation:
            resolution = WithholdingSourceResolver(
                ports=ports,
                retencion_ports=RetencionObservationPorts(
                    repository=RetencionObservationRepositoryAdapter(objects=profile.repository),
                ),
            ).resolve(
                CalculationSourceContext(
                    bucket_id=_BUCKET_ID,
                    modelo="190",
                    filing_year=2024,
                    period=annual_period,
                    revision=snapshot.revision,
                    profile=withholding_work_profile(published_authority_operation(), profile_id=_BUCKET_ID),
                    operation=operation,
                ),
            )
        binding_values = dict(resolution.binding_values)
        # The engine binds the resolved count onto the now-``bound`` casilla. We
        # assert the bound-input resolution (store -> resolver -> binding_values ->
        # decl.total-percepciones) rather than a full M190 calc, to keep the smoke
        # scoped to the percepciones box (the importe formulas need their own
        # relations, out of scope here).
        bound_inputs = resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values)

        # Distinct percepciones = 3 (distinct perceptores would be 2) — the #28 fix.
        assert bound_inputs[_TOTAL_PERCEPCIONES] == Decimal(3)
        assert resolution.diagnostics == ()
