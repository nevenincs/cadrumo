"""Output projection helpers for Modelo review-package CLI commands.

See Also:
    :mod:`~entrypoints.cli.modelo_review_package_commands`
        Typer verb registrar that calls these projection helpers before emitting
        CLI envelopes.
    :mod:`~entrypoints.cli.modelo_review_package_results`
        Strict result schemas populated by this module for build and verify.
    :func:`~application.modelo.review_package.build_review_package`
        Application build primitive whose manifest is projected into build
        result payloads and text lines.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...domain.modelos.codes import ModeloCode
from .modelo_review_package_results import (
    ModeloReviewPackageBuildResult,
    ModeloReviewPackageVerifyResult,
)

if TYPE_CHECKING:
    from ...application.modelo.review_package import ReviewPackageBuildResult, ReviewPackageVerification


def review_package_build_result_payload(build_result: ReviewPackageBuildResult) -> ModeloReviewPackageBuildResult:
    """Project a review-package build result into the JSON envelope payload."""
    manifest = build_result.manifest
    return ModeloReviewPackageBuildResult(
        work_unit_id=manifest.work_unit_id,
        calculation_revision_id=manifest.calculation_revision_id,
        modelo=ModeloCode(manifest.modelo),
        filing_year=manifest.filing_year,
        period=manifest.period,
        revision_state=manifest.revision_state,
        has_ledger_evidence=manifest.has_ledger_evidence,
        output_path=str(build_result.output_path),
        member_count=build_result.member_count,
        built_by=manifest.built_by,
        built_at=manifest.built_at,
    )


def review_package_build_result_lines(
    build_result: ReviewPackageBuildResult,
    *,
    export_bucket_event_id: str,
) -> list[str]:
    """Project a review-package build result into text output lines."""
    manifest = build_result.manifest
    return [
        "operation\tmodelo.review_package.build",
        f"work_unit_id\t{manifest.work_unit_id}",
        f"calculation_revision_id\t{manifest.calculation_revision_id}",
        f"modelo\t{manifest.modelo}",
        f"filing_year\t{manifest.filing_year}",
        f"period\t{manifest.period}",
        f"output_path\t{build_result.output_path}",
        f"member_count\t{build_result.member_count}",
        f"has_ledger_evidence\t{manifest.has_ledger_evidence}",
        f"export_bucket_event_id\t{export_bucket_event_id}",
    ]


def review_package_verify_result(
    package: Path,
    verification: ReviewPackageVerification,
) -> tuple[ModeloReviewPackageVerifyResult, list[str]]:
    """Project a review-package integrity verification into envelope output."""
    manifest = verification.manifest
    result = ModeloReviewPackageVerifyResult(
        package_path=str(package),
        is_clean=verification.is_clean,
        missing=list(verification.missing),
        unexpected=list(verification.unexpected),
        mismatched=list(verification.mismatched),
        work_unit_id=manifest.work_unit_id,
        calculation_revision_id=manifest.calculation_revision_id,
        modelo=ModeloCode(manifest.modelo),
        filing_year=manifest.filing_year,
        period=manifest.period,
        revision_state=manifest.revision_state,
        has_ledger_evidence=manifest.has_ledger_evidence,
        built_by=manifest.built_by,
        built_at=manifest.built_at,
    )
    lines = [
        "operation\tmodelo.review_package.verify",
        f"package_path\t{package}",
        f"is_clean\t{verification.is_clean}",
        f"missing\t{', '.join(verification.missing)}",
        f"unexpected\t{', '.join(verification.unexpected)}",
        f"mismatched\t{', '.join(verification.mismatched)}",
        f"calculation_revision_id\t{manifest.calculation_revision_id}",
        f"modelo\t{manifest.modelo}",
        f"built_by\t{manifest.built_by}",
    ]
    return result, lines


__all__ = [
    "review_package_build_result_lines",
    "review_package_build_result_payload",
    "review_package_verify_result",
]
