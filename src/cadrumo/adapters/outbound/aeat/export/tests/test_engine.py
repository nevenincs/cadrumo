"""Real-boundary tests for the read-only submission engine."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......core.config import Settings
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ......domain.submission.engine import SubmissionEngine
from ......domain.submission.models import ModeloPresentado, SubmissionAttempt, SubmissionStatus
from .....persistence.profile.submission import SubmissionRepository
from .....persistence.storage.tests.secure_sql import isolated_runtime_profile
from .preflight_support import clave_movil_provider, deadline_checker, modelo_draft

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]
_YEAR = filing_year_envelope().horizon


_SUBMITTED_AT = datetime(_YEAR, 5, 28, 12, 55, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _secure_database(tmp_path: Path) -> Iterator[None]:
    """Run historical-record tests against a real active profile runtime."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="32c5a791-4b7d-4347-bae1-8d3c84e15ce0"):
        yield


def _engine_root(tmp_path: Path) -> Path:
    """Storage root the engine under test is configured with; nothing may create it."""
    return tmp_path / "engine-storage"


def _build_engine(tmp_path: Path) -> SubmissionEngine:
    """Compose the engine with production persistence, deadline, and auth boundaries."""
    with bundled_indexed_authority().operation() as operation:
        return SubmissionEngine(
            auth_provider=clave_movil_provider(identity="12345678Z", operation=operation),
            deadline_checker=deadline_checker(operation=operation),
            repository=SubmissionRepository(),
            settings=Settings(cadrumo_storage_root=_engine_root(tmp_path)),
        )


def _historical_filing(draft_label: str = "draft-1", modelo: str = "130") -> ModeloPresentado:
    """Build a production historical filing record for encrypted persistence."""
    submission_id = "0123456789abcdef"
    return ModeloPresentado(
        submission_id=submission_id,
        draft_id="draft-1",
        modelo=modelo,
        period=modelo_draft().period,
        profile_tax_id="X0001500M",
        status=SubmissionStatus.PENDIENTE_DE_PRESENTAR,
        submitted_at=_SUBMITTED_AT,
        attempts=(
            SubmissionAttempt(
                attempt_id=f"{submission_id}.1",
                started_at=_SUBMITTED_AT,
                ended_at=_SUBMITTED_AT,
                status=SubmissionStatus.PENDIENTE_DE_PRESENTAR,
            ),
        ),
    )


def test_engine_preflight_uses_real_production_boundaries(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    assert (
        _build_engine(tmp_path).preflight(modelo_draft(), today=modelo_draft().created_at.date(), authority=operation)
        is None
    )


def test_engine_exposes_no_remote_write_methods(tmp_path: Path) -> None:
    engine = _build_engine(tmp_path)

    assert not hasattr(engine, "submit_draft")
    assert not hasattr(engine, "submit_amendment")
    assert not _engine_root(tmp_path).exists()
