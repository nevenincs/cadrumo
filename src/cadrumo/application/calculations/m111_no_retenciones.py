"""Modelo 111 no-retenciones period attestations.

AEAT instructions say no Modelo 111 is presented for a period in which no
subject rents were paid. A later fold may therefore skip such a period, but
only when the taxpayer has attested it explicitly and only for Modelo 111
sources; every other dependency keeps its full evidence requirement.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistrySnapshotError, RegistryValidationError
from ...domain.calculations.registry.form_codes import form_for_role
from ..user_profile.profile_read_ports import ProfilePathValuesReadPort
from .attested_period_tokens import parse_attested_period_keys

M111_NO_RETENCIONES_PROFILE_PATH: Final = "withholding.modelo_111_no_retenciones_periods"
"""Profile fact carrying comma-separated ``YYYY:PERIOD`` no-obligation Modelo 111 periods."""


def m111_no_retenciones_periods_from_profile_values(values: Mapping[str, str] | None) -> frozenset[tuple[int, str]]:
    """Return attested Modelo 111 no-retenciones periods from a profile projection."""
    if values is None:
        return frozenset[tuple[int, str]]()
    # Invalid tokens are ignored fail-closed: they never suppress a dependency, so
    # verification still asks for the missing filing or evidence.
    return parse_attested_period_keys(values.get(M111_NO_RETENCIONES_PROFILE_PATH))


def m111_no_retenciones_periods_for_bucket(
    bucket_id: str,
    *,
    profile_path_values_reader: ProfilePathValuesReadPort,
) -> frozenset[tuple[int, str]]:
    """Load the attested periods for ``bucket_id``; a missing profile attests nothing."""
    return m111_no_retenciones_periods_from_profile_values(
        profile_path_values_reader.load_path_values(bucket_id=bucket_id),
    )


def _registry_declares_period(
    *,
    modelo: str,
    filing_year: int,
    period_token: str,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether the selected revision schedules ``period_token`` for ``modelo``."""
    try:
        snapshot = operation.snapshot(modelo, filing_year=filing_year, period=period_token)
    except (RegistrySnapshotError, RegistryValidationError):
        return False
    return any(period_token in schedule.periods for schedule in snapshot.filing_schedules.values())


def is_m111_no_retenciones_period(
    *,
    source_modelo: str,
    filing_year: int,
    period_token: str,
    attested_periods: frozenset[tuple[int, str]],
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether a source requirement is an attested no-obligation Modelo 111 period."""
    if (
        source_modelo != form_for_role("withholding.work_periodic", authority=operation)
        or (filing_year, period_token) not in attested_periods
    ):
        return False
    return _registry_declares_period(
        modelo=source_modelo,
        filing_year=filing_year,
        period_token=period_token,
        operation=operation,
    )


__all__ = [
    "M111_NO_RETENCIONES_PROFILE_PATH",
    "is_m111_no_retenciones_period",
    "m111_no_retenciones_periods_for_bucket",
    "m111_no_retenciones_periods_from_profile_values",
]
