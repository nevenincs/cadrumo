"""Derive verification report identity, completeness, and bounded source findings."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId
from ...core.hashing import content_hash_hex
from ...core.hex import Hex64Str
from ...core.identity.hex_ids import CalculationRevisionId
from ...domain.calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
    VerificationReport,
    VerificationReportCatalogue,
    derive_verification_report_id,
)
from ...domain.modelos.verification_repository import revision_granting_reports
from .m210_rate import resolve_m210_rate
from .verification_finding_contracts import BLOCKED_VERDICT_KINDS, M210_UNRESOLVED_RATE_REASONS

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.calculation_revision import CalculationRevision
    from ...domain.transactions.models import TransactionCatalogue


def m210_unresolved_outcome_findings(
    unresolved_outcomes: tuple[RegistryCalculationUnresolvedOutcome, ...],
    *,
    profile: TaxpayerProfile,
    snapshot: RegistrySnapshot,
    year: int,
    devengo_date: date,
    tipo_renta: str,
    blocking_finding_observer: Callable[
        [ModeloVerificationFinding, RegistryCalculationUnresolvedOutcome],
        None,
    ]
    | None = None,
    operation: PinnedAuthorityOperation,
) -> list[ModeloVerificationFinding]:
    """Convert typed M210 unresolved engine outcomes into verification findings.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`,
    :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
    """
    findings: list[ModeloVerificationFinding] = []
    for outcome in unresolved_outcomes:
        if outcome.reason not in M210_UNRESOLVED_RATE_REASONS:
            continue
        resolved_tipo_renta = tipo_renta or outcome.context.get("tipo_renta", "")
        _rate, obs_findings = resolve_m210_rate(
            profile,
            resolved_tipo_renta,
            year,
            snapshot,
            devengo_date=devengo_date,
            casilla_id=outcome.casilla_id,
            operation=operation,
        )
        findings.extend(obs_findings)
        if blocking_finding_observer is not None:
            for finding in obs_findings:
                blocking_finding_observer(finding, outcome)
    return findings


def granting_verification_report(
    catalogue: VerificationReportCatalogue,
    revision: CalculationRevision,
) -> VerificationReport | None:
    """Return the granting verification report that stands for ``revision``, or ``None``.

    Used by the idempotent re-verify no-op: a revision that has transitioned out
    of ``BORRADOR`` (``VERIFICADO_COMPLETO`` / ``PRESENTADO``) was granted
    verification, and its lock names the one granting
    :class:`VerificationReport` that witnesses it; ``None`` flags an
    inconsistent state (a non-draft revision whose lock no grant matches) that
    the caller refuses rather than papering over.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    grants = revision_granting_reports(catalogue, revision)
    return grants[-1] if grants else None


def verification_sources_digest(revision: CalculationRevision, catalogue: TransactionCatalogue) -> Hex64Str:
    """The digest of what a check of ``revision`` reads from the ledger, as it stands now.

    It covers each source movement whole, its evidence included, naming one that
    is gone as absent, and the ledger anchor the calculation last took, so a
    change to a movement or a new calculation over them both move it.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`),
    ``catalogue`` (:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`).
    """
    movements: dict[str, object] = {}
    for transaction_id in sorted(revision.source_transaction_ids):
        movement = catalogue.get(transaction_id)
        movements[transaction_id] = None if movement is None else movement.model_dump(mode="json")
    anchor = revision.ledger_filing_snapshot
    return content_hash_hex(
        {"movements": movements, "anchor": None if anchor is None else anchor.model_dump(mode="json")}
    )


def build_verification_report(
    *,
    calculation_revision_id: CalculationRevisionId,
    registry_snapshot_ref: RegistrySnapshotRef,
    findings: Iterable[ModeloVerificationFinding],
    resolved_casilla_ids: Iterable[CasillaId],
    missing_required_casilla_ids: Iterable[CasillaId],
    completeness: VerificationCompletenessStatus,
    granted: bool,
    actor: str,
    run_at: datetime,
    source_transactions_digest: Hex64Str | None,
) -> VerificationReport:
    """Build the immutable, content-addressed verification report."""
    frozen_findings = tuple(findings)
    verified_by = actor.strip()
    return VerificationReport(
        verification_report_id=derive_verification_report_id(
            calculation_revision_id=calculation_revision_id,
            completeness_status=completeness,
            findings=frozen_findings,
            verified_by=verified_by,
        ),
        calculation_revision_id=calculation_revision_id,
        registry_snapshot_ref=registry_snapshot_ref,
        completeness_status=completeness,
        findings=frozen_findings,
        resolved_casilla_ids=tuple(resolved_casilla_ids),
        missing_required_casilla_ids=tuple(missing_required_casilla_ids),
        run_at=run_at,
        verified_by=verified_by,
        granted_verificado_completo=granted,
        source_transactions_digest=source_transactions_digest,
    )


def classify_verification_outcome(
    *,
    findings: list[ModeloVerificationFinding],
    missing_required: list[CasillaId],
) -> tuple[VerificationCompletenessStatus, bool]:
    """Compute the completeness status + granted flag from finding shape.

    With no BLOCKING-severity finding, the report is COMPLETE and the
    verified-complete transition is granted, even if WARNING ADVISORY findings
    are present. With at least one BLOCKING_RULE finding, or a calculation the
    records changed under (STALE_CALCULATION), the report is BLOCKED: completing
    inputs cannot release a calculation that must be run again. With BLOCKING
    findings that are exclusively MISSING_REQUIRED_CASILLA, the report is
    INCOMPLETE so the operator sees that completing the inputs unblocks the
    transition.
    """
    has_blocking = any(f.severity is ModeloVerificationFindingSeverity.BLOCKING for f in findings)
    if not has_blocking:
        return VerificationCompletenessStatus.COMPLETE, True
    has_blocking_rule = any(f.kind in BLOCKED_VERDICT_KINDS for f in findings)
    if missing_required and not has_blocking_rule:
        return VerificationCompletenessStatus.INCOMPLETE, False
    return VerificationCompletenessStatus.BLOCKED, False
