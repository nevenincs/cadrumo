"""Calculation-history scans refuse rows filed under a foreign key.

``CalculationObservationRepository.iter_modelo`` and
``IvaWalletDecisionRepository.list_decisions`` both filter on the DECRYPTED
payload's own coordinates, which trusts a record to describe the key it is
stored under. A genuine 303/2026/1T observation written under the canonical
``303:2025:1T`` key entered the 2025 window through ``iter_modelo`` and fed
carry-forward and aggregation readers; a wallet decision written under another
taxpayer/period hash sorted into ``list_decisions`` as that subject's latest
decision and entered reconciliation.

Both now scan through the repository base's verifying counterpart, which
recomputes each natural key from the payload and refuses a mismatch rather
than yielding it. The tests write through the real encrypted SQLite substrate
at the wrong key — no double stands between the assertion and the storage
behaviour it claims to check.

Anti-tautology: each case pairs the wrong-key refusal with a same-key scan
that must still yield the record, so a scan broken into refusing everything
fails the second assertion rather than passing the first.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.storage.envelope.contract import Envelope
from cadrumo.adapters.persistence.storage.errors import SecureObjectRowIdentityError
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.observations_repository import ObservationLayers, observation_key
from cadrumo.application.persistence_errors import PersistenceDegradationError
from cadrumo.core.external_constants import UTF_8_ENCODING
from cadrumo.core.observed_header_fact import ObservedHeaderFact
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from cadrumo.domain.calculations.registry.iva_compensation_annual_partition_bindings import (
    M303_COMPENSATION_RESULTADO_CASILLA as M303_RESULTADO_CASILLA,
)
from cadrumo.domain.calculations.registry.tests.registry_observations import revision_id_for_observation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CAPTURED_AT = datetime(2026, 5, 28, 11, 35, tzinfo=UTC)


def _observation(filing_year: int) -> RegistryModeloObservation:
    return RegistryModeloObservation(
        modelo="303",
        filing_year=filing_year,
        period="1T",
        observations=(
            CasillaObservation(
                casilla_id="iva.cuota-devengada-total",
                value=Decimal("20000.00"),
                legal_refs=("ley-37-1992:art-21",),
                source_refs=("aeat-iva-2026",),
            ),
            CasillaObservation(
                casilla_id=M303_RESULTADO_CASILLA,
                value=Decimal("1.00"),
                legal_refs=("ley-37-1992:art-21",),
                source_refs=("aeat-iva-2026",),
            ),
        ),
    )


def _write_under_key(
    repository: CalculationObservationRepository,
    observation: RegistryModeloObservation,
    *,
    object_key: str,
) -> None:
    """Persist canonical ``observation`` under an arbitrary key."""
    with bundled_indexed_authority().operation() as operation:
        payload = repository.prepare_observation_envelope(
            observation,
            captured_at=_CAPTURED_AT,
            source_kind="aeat_sede_justificante",
            source_headers=(
                ObservedHeaderFact(
                    header_key="filing.result_disposition",
                    value="I",
                    source_artefact_kind="submitted_file",
                    source_locator="test:observation-scan:declaration-type",
                ),
            ),
            stamped_revision_id=revision_id_for_observation(observation),
            operation=operation,
        )
    layers = ObservationLayers(
        modelo=str(observation.modelo),
        filing_year=observation.filing_year,
        period=observation.period,
        official=payload,
    )
    envelope = Envelope[ObservationLayers](
        schema_version=repository.schema_version,
        written_at=_CAPTURED_AT,
        classification=repository.sensitivity,
        payload=layers,
    )
    repository.secure_object_repository.save(
        namespace=repository.namespace,
        object_key=object_key,
        classification=repository.sensitivity,
        schema_version=repository.schema_version,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
    )


def test_iter_modelo_refuses_an_observation_filed_under_a_foreign_period_key(
    tmp_path: Path,
) -> None:
    """A 2026 observation stored under the 2025 key must not enter the scan."""
    with isolated_runtime_profile(tmp_path=tmp_path):
        repository = CalculationObservationRepository()
        _write_under_key(
            repository,
            _observation(2026),
            object_key=observation_key("303", Period.from_year_and_code(2025, "1T")),
        )

        # The scan reports the application-owned degradation; the storage
        # identity refusal it translates is carried as the cause.
        with pytest.raises(PersistenceDegradationError) as refusal:
            tuple(repository.iter_modelo("303"))

    assert isinstance(refusal.value.__cause__, SecureObjectRowIdentityError)


def test_iter_modelo_yields_an_observation_filed_under_its_own_key(
    tmp_path: Path,
) -> None:
    """Anti-vacuity: a correctly filed row still reaches the scan."""
    with isolated_runtime_profile(tmp_path=tmp_path):
        repository = CalculationObservationRepository()
        with bundled_indexed_authority().operation() as operation:
            repository.save(
                repository.prepare_observation_envelope(
                    _observation(2025),
                    source_kind="aeat_sede_justificante",
                    captured_at=_CAPTURED_AT,
                    source_headers=(
                        ObservedHeaderFact(
                            header_key="filing.result_disposition",
                            value="I",
                            source_artefact_kind="submitted_file",
                            source_locator="test:observation-scan:declaration-type",
                        ),
                    ),
                    stamped_revision_id=revision_id_for_observation(_observation(2025)),
                    operation=operation,
                ),
            )

        scanned = tuple(repository.iter_modelo("303"))

        assert [payload.observation.filing_year for payload in scanned] == [2025]
