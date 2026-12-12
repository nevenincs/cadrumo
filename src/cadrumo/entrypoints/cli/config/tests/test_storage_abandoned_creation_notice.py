"""The storage listing counts abandoned profile creations in the grammatical number of the count."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from .....application.storage_management.models import AbandonedProfileCreationItem, StorageAreaInventoryReport
from .....core.config import override_settings
from ..storage_cli import _abandoned_creation_notices

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _report(count: int) -> StorageAreaInventoryReport:
    return StorageAreaInventoryReport(
        storage_root=Path("storage"),
        rows=(),
        abandoned_profile_creations=tuple(
            AbandonedProfileCreationItem(
                transaction_id=uuid4(), started_at=datetime.fromtimestamp(0, UTC), footprint_bytes=0
            )
            for _ in range(count)
        ),
    )


@pytest.mark.parametrize(
    ("count", "opening"),
    [
        (1, "1 profile creation stopped before it finished and is kept on disk."),
        (2, "2 profile creations stopped before they finished and are kept on disk."),
    ],
)
def test_the_abandoned_creation_notice_agrees_with_its_count(count: int, opening: str) -> None:
    with override_settings(cadrumo_output_language="en"):
        (notice,) = _abandoned_creation_notices(_report(count))

    assert notice.message.startswith(opening)
    assert notice.context == {"abandoned_profile_creations": str(count)}


@pytest.mark.parametrize(
    ("locale", "one", "other"),
    [
        ("es", "1 creación de perfil se detuvo", "2 creaciones de perfil se detuvieron"),
        ("ca", "1 creació de perfil es va aturar", "2 creacions de perfil es van aturar"),
        ("hu", "1 profillétrehozás leállt", "2 profillétrehozás leállt"),
    ],
)
def test_every_language_renders_the_singular_and_the_plural(locale: str, one: str, other: str) -> None:
    with override_settings(cadrumo_output_language=locale):
        (singular,) = _abandoned_creation_notices(_report(1))
        (plural,) = _abandoned_creation_notices(_report(2))

    assert singular.message.startswith(one)
    assert plural.message.startswith(other)
