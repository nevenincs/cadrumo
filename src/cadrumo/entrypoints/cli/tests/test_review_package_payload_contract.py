"""Contract parity between review-package application results and their CLI shells.

The registered ``modelo.review_package.*`` result schemas must refuse the
malformed identity, count, digest, and timestamp shapes the canonical
``ReviewPackageManifest`` / ``ReviewPackageBuildResult`` models already refuse.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ....core.period import Period
from ..modelo_review_package_results import (
    ModeloReviewPackageBuildResult,
    ModeloReviewPackageVerifyResult,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

_BUILT_AT = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)


def _build_kwargs(tmp_path: Path, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "work_unit_id": "b" * 64,
        "calculation_revision_id": "c" * 64,
        "modelo": "130",
        "filing_year": 2026,
        "period": Period.model_validate({"filing_year": 2026, "code": "1T"}),
        "revision_state": "VERIFICADO_COMPLETO",
        "has_ledger_evidence": True,
        "output_path": str(tmp_path / "review.zip"),
        "member_count": 3,
        "built_by": "operator",
        "built_at": _BUILT_AT,
    }
    base.update(overrides)
    return base


def test_build_result_accepts_a_real_projection(tmp_path: Path) -> None:
    """A genuine build result projects and validates cleanly."""
    result = ModeloReviewPackageBuildResult.model_validate(_build_kwargs(tmp_path))

    assert result.modelo == "130"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("modelo", ""),
        ("filing_year", 0),
        ("revision_state", ""),
        ("member_count", -1),
        ("built_by", ""),
        ("built_at", "not-a-date"),
        ("work_unit_id", "bad"),
        ("calculation_revision_id", "bad"),
    ],
)
def test_build_result_rejects_malformed_manifest_fields(tmp_path: Path, field: str, value: object) -> None:
    """Every malformed manifest field the finding's probe named is refused."""
    with pytest.raises(ValidationError):
        ModeloReviewPackageBuildResult.model_validate(_build_kwargs(tmp_path, **{field: value}))


def test_verify_result_rejects_malformed_manifest_fields(tmp_path: Path) -> None:
    """The verify envelope carries the same manifest fields and the same refusal."""
    kwargs = {
        "package_path": str(tmp_path / "review.zip"),
        "is_clean": True,
        "missing": [],
        "unexpected": [],
        "mismatched": [],
        **_build_kwargs(tmp_path),
    }
    del kwargs["output_path"]
    del kwargs["member_count"]
    ModeloReviewPackageVerifyResult.model_validate(kwargs)

    with pytest.raises(ValidationError):
        ModeloReviewPackageVerifyResult.model_validate({**kwargs, "modelo": ""})
