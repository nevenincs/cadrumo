"""A Modelo 130 quarter whose presented earlier quarters paid nothing deducts nothing, and is not told otherwise.

Casilla 05 carries the positive casilla 07 amounts of the earlier quarters of the
ejercicio, minored by their casilla 16 (AEAT Modelo 130 instructions, casilla 05;
RD 439/2007 art. 110.3). A presented first quarter whose casilla 07 is zero paid
nothing, so a second quarter's casilla 05 of zero is right: the advisory that a
presented earlier quarter's payment is not deducted must stay silent then, and
still fire when that quarter paid something. Proven through the real advisory
over a real encrypted store, for every year of the registry's support envelope.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.observations_repository import APP_FILING_SOURCE_KIND
from ....application.modelo.prior_payment_advisory import collect_prior_payment_not_deducted_diagnostics
from ....core.casilla_id import validated_casilla_id
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.bindings import RegistryModeloObservation
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from .observation_seeding_support import save_stamped_observation

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET: Final = "00000000-0000-4000-8000-000000001930"
_INGRESOS: Final = validated_casilla_id("01")
_RENDIMIENTO: Final = validated_casilla_id("04")
_PRIOR_PAYMENT: Final = validated_casilla_id("05")
_PAGO_FRACCIONADO: Final = validated_casilla_id("07")
_MINORACION: Final = validated_casilla_id("16")
_RESULTADO: Final = validated_casilla_id("19")
_SECOND_QUARTER: Final = "2T"


@pytest.fixture
def objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET, label="M130 paid nothing") as profile:
        seed_ready_profile(bucket_id=_BUCKET, at=datetime.now(UTC))
        yield profile.repository


def _envelope_years() -> tuple[int, ...]:
    operation = published_authority_operation()
    return tuple(operation.supported_filing_years().years)


def _present_first_quarter(repository: CalculationObservationRepository, year: int, *, paid: Decimal) -> None:
    casillas = {
        _INGRESOS: Decimal("1000"),
        _RENDIMIENTO: paid,
        _PAGO_FRACCIONADO: paid,
        _MINORACION: Decimal("0"),
        _RESULTADO: paid,
    }
    save_stamped_observation(
        repository,
        RegistryModeloObservation(
            modelo="130",
            filing_year=year,
            period="1T",
            observations=registry_grounded_observations(
                modelo="130", filing_year=year, period="1T", casilla_values=casillas
            ),
        ),
        source_kind=APP_FILING_SOURCE_KIND,
        captured_at=datetime.now(UTC),
    )


def _second_quarter_advisories(repository: CalculationObservationRepository, year: int) -> tuple[str, ...]:
    revision = published_authority_operation().snapshot("130", filing_year=year, period=_SECOND_QUARTER).revision
    with bundled_indexed_authority().operation() as operation:
        diagnostics = collect_prior_payment_not_deducted_diagnostics(
            revision,
            {_INGRESOS: Decimal("2000"), _PRIOR_PAYMENT: Decimal("0")},
            modelo="130",
            period_token=_SECOND_QUARTER,
            filing_year=year,
            observation_repository=repository,
            operation=operation,
        )
    return tuple(diagnostic.reason for diagnostic in diagnostics)


def test_a_presented_first_quarter_that_paid_nothing_leaves_a_zero_carry_unflagged(
    objects: SecureObjectRepository,
) -> None:
    years = _envelope_years()
    assert years, "the support envelope holds no year, so this proves nothing"
    repository = CalculationObservationRepository(objects=objects)
    for year in years:
        _present_first_quarter(repository, year, paid=Decimal("0"))

        assert _second_quarter_advisories(repository, year) == (), year


def test_a_presented_first_quarter_that_paid_still_flags_a_zero_carry(objects: SecureObjectRepository) -> None:
    years = _envelope_years()
    assert years, "the support envelope holds no year, so this proves nothing"
    repository = CalculationObservationRepository(objects=objects)
    for year in years:
        _present_first_quarter(repository, year, paid=Decimal("142.50"))

        assert _second_quarter_advisories(repository, year) == ("prior_payment_not_deducted",), year
