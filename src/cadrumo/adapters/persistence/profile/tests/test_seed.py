"""Carried-prior-definitive seed coverage over real filed observations.

See Also:
    :func:`~application.prorrata_register.seed.evaluate_carried_prior_definitiva_seed_from_observations`
        Seed evaluator under test for happy-path and divergent-revision outcomes.
    :class:`~application.calculations.CalculationObservationRepository`
        Real encrypted observation repository that stores the prior Modelo 303
        settlement observation.
    :class:`~application.calculations.cross_period_models.CrossPeriodCleanStateBlocker`
        Blocking vocabulary asserted for registry-revision divergence findings.
    :func:`~domain.calculations.registry.tests.registry_observations.registry_grounded_modelo_observation`
        Test helper that builds registry-grounded Modelo 303 observation
        payloads instead of mirroring calculation logic.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from .....application.calculations.cross_period_models import CrossPeriodCleanStateBlocker
from .....application.prorrata_register.seed import evaluate_carried_prior_definitiva_seed_from_observations
from .....core.casilla_id import CasillaId, validated_casilla_id
from .....core.modelo import Modelo
from .....core.prorrata_register import ProrrataProvisionalProvenance
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.registry_observations import registry_grounded_modelo_observation
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..calculation_observations import CalculationObservationRepository
from .modelo_303_filed_disposition import modelo_303_filed_disposition
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SOURCE_KIND = "aeat_sede_justificante"
_CLOCK = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
_CURRENT_YEAR = 2026
_PRIOR_YEAR = 2025
_SETTLEMENT_PERIOD = "4T"
_DIVERGENT_REVISION_ID = "not-the-law-determined-m303-2025-4t-revision"

_PORCENTAJE_ID: CasillaId = validated_casilla_id("iva.prorrata-porcentaje", surface="test casilla id")


def _prior_revision_id(*, filing_year: int = _PRIOR_YEAR, period: str = _SETTLEMENT_PERIOD) -> str:
    snapshot = published_authority_operation().snapshot(Modelo("303").value, filing_year=filing_year, period=period)
    return str(snapshot.revision.id)


def _save_prior_prorrata_observation(
    repo: CalculationObservationRepository,
    *,
    percentage: Decimal,
    stamped_revision_id: str,
) -> None:
    casilla_values, source_headers = modelo_303_filed_disposition(
        {_PORCENTAJE_ID: percentage},
        source_locator="prior-settlement:declaration-type",
    )
    observation = registry_grounded_modelo_observation(
        modelo=Modelo("303").value,
        filing_year=_PRIOR_YEAR,
        period=_SETTLEMENT_PERIOD,
        casilla_values=casilla_values,
    )
    with bundled_indexed_authority().operation() as operation:
        envelope = repo.prepare_observation_envelope(
            observation,
            source_kind=_SOURCE_KIND,
            captured_at=_CLOCK,
            source_headers=source_headers,
            stamped_revision_id=_prior_revision_id(),
            operation=operation,
        )
    # Divergence is a read-side corruption scenario: canonical writes reject it.
    repo.save(envelope.model_copy(update={"stamped_revision_id": stamped_revision_id}))


def test_seed_happy_path_uses_prior_settlement_observation(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = CalculationObservationRepository(objects=profile.repository)
        _save_prior_prorrata_observation(repo, percentage=Decimal("87"), stamped_revision_id=_prior_revision_id())

        evaluation = evaluate_carried_prior_definitiva_seed_from_observations(
            ejercicio=_CURRENT_YEAR,
            observations=tuple(repo.iter_modelo(Modelo("303").value)),
            operation=operation,
        )

    assert not evaluation.blocked
    assert evaluation.findings == ()
    seed = evaluation.seed
    assert seed is not None
    assert seed.source_modelo == Modelo("303").value
    assert seed.source_filing_year == _PRIOR_YEAR
    assert seed.source_period == _SETTLEMENT_PERIOD
    assert seed.source_casilla_id == _PORCENTAJE_ID
    assert seed.stamped_revision_id == _prior_revision_id()
    assert seed.entry.ejercicio == _CURRENT_YEAR
    assert seed.entry.provisional_percentage == Decimal("87")
    assert seed.entry.provisional_provenance == ProrrataProvisionalProvenance.from_registry("carried_prior_definitiva")
    assert seed.entry.source_observation_ref == "303:2025:4T"


def test_seed_divergent_revision_stamp_blocks(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = CalculationObservationRepository(objects=profile.repository)
        _save_prior_prorrata_observation(
            repo,
            percentage=Decimal("91"),
            stamped_revision_id=_DIVERGENT_REVISION_ID,
        )

        evaluation = evaluate_carried_prior_definitiva_seed_from_observations(
            ejercicio=_CURRENT_YEAR,
            observations=tuple(repo.iter_modelo(Modelo("303").value)),
            operation=operation,
        )

    assert evaluation.seed is None
    assert evaluation.blocked
    assert len(evaluation.findings) == 1
    finding = evaluation.findings[0]
    assert finding.code == CrossPeriodCleanStateBlocker.REGISTRY_REVISION_DIVERGENCE.value
    assert finding.blocking
    assert not finding.advisory
    assert finding.source_modelo == Modelo("303").value
    assert finding.source_filing_year == _PRIOR_YEAR
    assert finding.source_period == _SETTLEMENT_PERIOD
    assert finding.stamped_revision_id == _DIVERGENT_REVISION_ID
    assert finding.selected_revision_id == _prior_revision_id()
