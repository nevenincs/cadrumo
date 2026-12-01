"""Review-package build/verify CLI payload schemas.

Strict :class:`~core.json_contract.OutputSchema` subclasses referenced
as deferred public schema targets through production-authored CommandSpec for the ``aeat app
modelo review-package build`` and ``aeat app modelo review-package verify``
verbs. Kept in its own module (mirroring the ``_modelo_aux_payloads`` split
for the evidence-bundle audit payloads) so the review-package CLI surface has
one dedicated payload home.

See Also:
    :mod:`~entrypoints.cli.modelo_review_package_commands`
        CLI transport that populates these result payloads.
    :func:`~application.modelo.review_package.build_review_package`
        Application build primitive represented by
        :class:`ModeloReviewPackageBuildResult`.
"""

from __future__ import annotations

from datetime import datetime

from ...application.modelo.review_package import ReviewPackageActor
from ...core.filing_year import FilingYear
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.json_contract import OutputSchema
from ...core.period import Period
from ...core.text_bounds import NonEmptyStr, PositiveCount
from ...domain.modelos.codes import ModeloCode


class ModeloReviewPackageBuildResult(OutputSchema):
    """Review-package build result (path reference only — no raw bytes in envelope).

    Identity, count, and timestamp fields mirror
    :class:`~cadrumo.application.modelo.review_package.ReviewPackageManifest` /
    :class:`~cadrumo.application.modelo.review_package.ReviewPackageBuildResult` so a
    malformed manifest field is refused at the CLI boundary too.
    """

    operation: str = "modelo.review_package.build"
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period
    revision_state: NonEmptyStr
    has_ledger_evidence: bool
    output_path: str
    member_count: PositiveCount
    built_by: ReviewPackageActor
    built_at: datetime


class ModeloReviewPackageVerifyResult(OutputSchema):
    """Review-package integrity-verification result.

    ``is_clean`` summarises ``missing`` / ``unexpected`` / ``mismatched``
    (empty across all three iff clean). This is an INTEGRITY check only —
    it does not assert who built the package.
    Identity and timestamp fields mirror
    :class:`~cadrumo.application.modelo.review_package.ReviewPackageManifest`.
    """

    operation: str = "modelo.review_package.verify"
    package_path: str
    is_clean: bool
    missing: list[str]
    unexpected: list[str]
    mismatched: list[str]
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    modelo: ModeloCode
    filing_year: FilingYear
    period: Period
    revision_state: NonEmptyStr
    has_ledger_evidence: bool
    built_by: ReviewPackageActor
    built_at: datetime


__all__ = [
    "ModeloReviewPackageBuildResult",
    "ModeloReviewPackageVerifyResult",
]
