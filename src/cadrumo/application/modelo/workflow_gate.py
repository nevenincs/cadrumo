"""Workflow-gate support for modelo calculation revisions.

This module owns the application orchestration that lets immutable calculation
revisions participate in the filing workflow engine. Persistence capabilities
arrive through :class:`WorkflowGatePorts`; their concrete adapters are composed
outside the application layer. The public application facade continues to export the operator-facing services from
:mod:`~cadrumo.application.modelo`.

The gate adapts one persisted
:class:`CalculationRevision` and its
:class:`WorkUnit` into
:class:`~cadrumo.application.workflow.engine.WorkflowEngine` inputs. It scopes deadline
and filing-window checks with :class:`TaxpayerProfile`,
and locally approves filing drafts through the transient
:class:`TransactionCatalogue` used by the filing
surface.

The gate is a precondition runner, not the owner of verification reports or
filing records. :mod:`~cadrumo.application.modelo.verification_actions` invokes it
with :class:`~cadrumo.application.workflow.run_models.WorkflowPurpose.VERIFY` after local
verification findings have granted, while
:mod:`~cadrumo.application.modelo.filing_actions` invokes it with
:class:`~cadrumo.application.workflow.run_models.WorkflowPurpose.FILE` before local
mark-as-filed persistence. Aborted workflow runs are persisted for audit and then
surfaced as :class:`~cadrumo.application.modelo.action_errors.ModeloWorkflowGateError`.

See Also:
    :mod:`~cadrumo.application.workflow.engine`:
        Owns deadline-independence for VERIFY and late-local FILE behavior.
    :mod:`~cadrumo.application.workflow.deadline_stage`:
        Selects the workflow obligation before submission preflight is reached.
    :class:`~cadrumo.domain.submission.engine.SubmissionEngine`:
        Runs the read-only preflight gates using the deadline-window checker
        configured here.
    :class:`~cadrumo.domain.submission.protocols.DeadlineWindowChecker`:
        Protocol satisfied by the revision deadline-window adapter below.
    :class:`~cadrumo.application.modelo.workflow_gate_ports.WorkflowGatePorts`:
        Required application-owned persistence capabilities for this gate.
    :mod:`~cadrumo.application.modelo.verification_actions`:
        Owns verification finding/report persistence around this gate.
    :mod:`~cadrumo.application.modelo.filing_actions`:
        Owns local filing-record persistence after this gate succeeds.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.auth_provider import AuthProviderKind
from ...core.config import Settings, load_settings
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.deadlines.engine import DeadlineEngine
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.deadlines.plazo import resolve_filing_window
from ...domain.filing.protocols import ModeloInputs
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ...domain.submission.engine import SubmissionEngine
from ...domain.submission.models import ModeloDraftStatus
from ...domain.submission.protocols import DeadlineWindowChecker
from ..auth.certificate_secret_backend import CertificateSecretBackendFactory
from ..auth.providers import select_provider
from ..filing.draft_construction import build_draft
from ..filing.draft_review import approve_draft
from ..filing.draft_review_ports import DraftReviewPorts
from ..filing.runtime import build_runtime_schema_provider, filing_profile_from_taxpayer
from ..workflow.adapters import DeadlineEngineAdapter
from ..workflow.engine import WorkflowEngine
from ..workflow.errors import WorkflowInputMismatchError
from ..workflow.protocols import RegistryModeloDraftProtocol
from ..workflow.run_models import WorkflowPurpose, WorkflowResult, WorkflowStage
from .action_errors import ModeloWorkflowGateError
from .refusal_door_verdicts import caller_defect_verdict
from .revision_replay_inputs import revision_filing_replay_inputs
from .row_source_identity_replay import attach_revision_row_source_identities
from .verification_repository_ports import WorkflowRunRepositoryProtocol
from .workflow_gate_ports import WorkflowGateDraftRepositoryProtocol, WorkflowGatePorts

if TYPE_CHECKING:
    from ..auth.operator_scope_ports import OperatorScopePorts


def _deadline_window_period_for_registry_period(
    *,
    modelo: str,
    filing_year: int,
    registry_period: str,
    operation: PinnedAuthorityOperation,
) -> Period | None:
    """Return the typed :class:`~cadrumo.core.period.Period` declared by the registry deadline window.

    Delegates entirely to :func:`~cadrumo.domain.deadlines.plazo.resolve_filing_window`,
    the single matching authority for "which registry deadline window covers this
    filing target" — this helper only projects the matched window's
    :class:`~cadrumo.core.period.Period` rather than its dates. Returns ``None`` when the
    registry declares no window for the combination.

    ``operation`` keeps the lookup on the caller's pinned authority generation.
    The result is NOT memoised: a cache keyed on the modelo, year and period
    alone would serve one generation's answer to a caller pinned to another, and
    an authority generation is exactly what decides this answer.
    """
    target = Period.from_year_and_code(filing_year, registry_period)
    resolution = resolve_filing_window(modelo, filing_year, target, authority=operation)
    return None if resolution is None else resolution.period


def workflow_period_for_work_unit(
    work_unit: WorkUnit,
    *,
    operation: PinnedAuthorityOperation,
) -> Period:
    """Return the canonical :class:`~cadrumo.core.period.Period` consumed by the workflow engine.

    Quarterly work units use their registry token (for example ``"1T"``) but the
    deadline engine may declare a typed window period with a richer canonical
    shape. When the registry exposes such a deadline window, this helper returns
    that declared period so the workflow run addresses the same obligation the
    deadline engine will compute.

    ``operation`` keeps the window lookup on the caller's pinned generation.
    """
    if not work_unit.period.is_quarterly:
        return work_unit.period

    declared = _deadline_window_period_for_registry_period(
        modelo=work_unit.modelo,
        filing_year=work_unit.filing_year,
        registry_period=work_unit.period.registry_token,
        operation=operation,
    )
    return declared or work_unit.period


class RevisionInputsProvider:
    """Load immutable :class:`CalculationRevision` inputs for the workflow gate."""

    def __init__(
        self,
        *,
        revision: CalculationRevision,
        work_unit: WorkUnit,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Bind the revision, work unit and pinned authority the gate loads inputs on."""
        self._revision = revision
        self._work_unit = work_unit
        self._modelo = work_unit.modelo
        self._operation = operation
        self._period = workflow_period_for_work_unit(work_unit, operation=operation)

    def load_inputs(
        self,
        *,
        modelo: str,
        period: Period,
        profile: TaxpayerProfile,
    ) -> ModeloInputs:
        """Return the revision inputs when the workflow request matches it.

        The :class:`TaxpayerProfile` parameter comes from the workflow Protocol and
        is passed to :func:`revision_filing_replay_inputs` so applicability-driven
        relation zeroes can be derived after ``modelo`` and
        :class:`~cadrumo.core.period.Period` have matched the stored revision.
        """
        if modelo != self._modelo or period != self._period:
            raise WorkflowInputMismatchError(
                translated_message="application.modelo.errors.workflow_input_mismatch",
                precondition_verdict=caller_defect_verdict("workflow_input_coordinates"),
                context={
                    "expected_modelo": self._modelo,
                    "expected_period": str(self._period),
                    "requested_modelo": modelo,
                    "requested_period": str(period),
                },
            )
        return revision_filing_replay_inputs(
            revision=self._revision,
            work_unit=self._work_unit,
            workflow_profile=profile,
            # The caller's pin, so a verify or file run never replays a
            # revision's inputs against a generation other than its own.
            operation=self._operation,
        )


class _RevisionDraftBuilder:
    """Build and locally approve the draft backed by the target :class:`WorkUnit`."""

    def __init__(
        self,
        *,
        revision: CalculationRevision,
        work_unit: WorkUnit,
        actor: str,
        clock: datetime,
        draft_review_ports: DraftReviewPorts,
        draft_repository: WorkflowGateDraftRepositoryProtocol,
        operation: PinnedAuthorityOperation,
    ) -> None:
        self._revision = revision
        self._work_unit = work_unit
        self._actor = actor
        self._clock = clock
        self._draft_review_ports = draft_review_ports
        self._draft_repository = draft_repository
        self._operation = operation
        self._schema_provider = build_runtime_schema_provider(
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            modelos=(work_unit.modelo,),
            operation=operation,
        )

    def _drafts(self) -> WorkflowGateDraftRepositoryProtocol:
        """Return the composed filing-draft capability for this work unit."""
        return self._draft_repository

    def build(
        self,
        *,
        operation: PinnedAuthorityOperation,
        modelo: str,
        period: Period,
        profile: TaxpayerProfile,
        inputs: ModeloInputs,
        fail_on_warning: bool = False,
    ) -> RegistryModeloDraftProtocol:
        """Build a :class:`RegistryModeloDraftProtocol` and approve it when it is filing-ready.

        The :class:`TaxpayerProfile` is converted to the filing profile Protocol.

        The approval basis is computed against the bucket's OWN transaction
        catalogue rather than a transient empty one. The catalogue reaches
        approval as a fingerprint and nothing else, so this does not give the
        calculation revision's evidence a second owner -- but the digest is
        later recompared by the review queue against whatever the bucket holds,
        and a digest of an empty catalogue can only ever disagree with that.
        Stamping the empty one made every stored draft read as an aged-out
        approval the first time anyone opened the queue, which is a permanent
        high-severity row that is always wrong.

        An approved draft is persisted to the encrypted filing-draft store
        before it is returned. Nothing else in the application writes that
        namespace, so without this the review queue's draft rows, the workspace
        summary's draft count and the CLI's draft lookup all read an empty
        store and report zero forever -- an operator reads that as having no
        drafts rather than as the application not keeping them.
        :attr:`~domain.filing.schema.ModeloDraft.draft_id` is a content address, so
        re-running the gate over unchanged inputs rewrites the same row rather
        than accumulating near-duplicates.

        A persistence failure is raised, not swallowed: a filing artefact that
        silently failed to durably exist is exactly the absence this store's
        readers cannot distinguish from an empty workspace.
        """
        draft = build_draft(
            operation=operation,
            modelo=modelo,
            period=period,
            profile=filing_profile_from_taxpayer(profile),
            inputs=inputs,
            schema_provider=self._schema_provider,
            fail_on_warning=fail_on_warning,
            closed_record_row_sets=self._revision.closed_record_row_sets,
        )
        draft = attach_revision_row_source_identities(draft=draft, revision=self._revision)
        if draft.status is not ModeloDraftStatus.LISTO_PARA_PRESENTAR:
            return draft
        approved = approve_draft(
            draft,
            bucket_id=self._work_unit.bucket_id,
            approved_by=self._actor,
            schema_provider=self._schema_provider,
            ports=self._draft_review_ports,
            operation=operation,
            approved_at=self._clock,
        )
        self._drafts().save(approved)
        return approved


class _RevisionDeadlineWindowChecker:
    """Checks the same deadline schedule the workflow gate already computed.

    This adapter satisfies :class:`~cadrumo.domain.submission.protocols.DeadlineWindowChecker`
    and is passed to :class:`~cadrumo.domain.submission.engine.SubmissionEngine` for
    submission-preflight window checks. The workflow engine decides by
    :class:`~cadrumo.application.workflow.run_models.WorkflowPurpose` whether that preflight
    window check is relevant; this adapter only answers the raw "is the window
    open today?" question.
    """

    def __init__(self, *, profile: TaxpayerProfile, engine: DeadlineEngine) -> None:
        self._profile = profile
        self._engine = engine

    def is_window_open(self, modelo: str, period: Period, today: date) -> bool:
        """Return whether the taxpayer has an open filing window.

        The window runs to the close the filer actually has: a plazo ending on
        a non-business day runs to the next business day, and reading the
        nominal close called the window shut on a day filing was still timely.
        """
        schedule = self._engine.compute(self._profile, period.filing_year, today=today)
        return any(
            obligation.modelo == modelo
            and obligation.period == period
            and obligation.opens_on <= today <= obligation.adjusted_closes_on
            for obligation in schedule.obligations
        )


def build_revision_deadline_window_checker(
    *,
    profile: TaxpayerProfile,
    engine: DeadlineEngine,
) -> DeadlineWindowChecker:
    """Build the revision filing-window checker for one taxpayer.

    The returned :class:`DeadlineWindowChecker` binds the supplied
    :class:`TaxpayerProfile` and :class:`DeadlineEngine`. It answers raw,
    inclusive window membership for an exact modelo and period; workflow
    purpose and skip policy remain owned by the workflow engine.

    Args:
        profile: Taxpayer facts used to compute the obligation schedule.
        engine: Registry-backed deadline engine used for that schedule.

    Returns:
        The production deadline-window checker bound to ``profile``.
    """
    return _RevisionDeadlineWindowChecker(profile=profile, engine=engine)


def build_revision_workflow_engine(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_scope_ports: OperatorScopePorts,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    profile: TaxpayerProfile,
    actor: str,
    clock: datetime,
    settings: Settings | None,
    draft_review_ports: DraftReviewPorts,
    workflow_gate_ports: WorkflowGatePorts,
    operation: PinnedAuthorityOperation,
) -> WorkflowEngine:
    """Build and return a :class:`WorkflowEngine` configured for one calculation revision.

    The engine is wired with:

    * a deadline adapter over :class:`~cadrumo.domain.deadlines.engine.DeadlineEngine`;
    * a revision-backed inputs provider that replays persisted calculation values;
    * a draft builder that validates and locally approves a registry draft;
    * a submission engine using the configured auth provider.

    The returned engine does not persist verification reports or filing records;
    callers decide the :class:`WorkflowPurpose` and perform state mutation only
    after :func:`run_revision_workflow_gate` returns successfully.

    Args:
        certificate_secret_backend_factory: Factory for the certificate-secret
            capability used by the selected authentication provider.
        operator_scope_ports: Operator-scope capabilities supplied to the
            authentication provider.
        revision: The immutable :class:`CalculationRevision` whose persisted
            values are replayed into the workflow draft.
        work_unit: The :class:`WorkUnit` that
            supplies modelo, filing year, period, and bucket identity.
        profile: The :class:`TaxpayerProfile` used for deadline and applicability
            scoping inside the workflow engine.
        actor: Operator label used when locally approving the transient draft.
        clock: Timestamp used for local draft approval metadata.
        settings: Optional runtime :class:`~cadrumo.core.config.Settings`; defaults
            to :func:`~cadrumo.core.config.load_settings`.
        draft_review_ports: Required application-owned capabilities used to approve
            the transient filing draft.
        workflow_gate_ports: Required application-owned draft persistence and
            submission-history capabilities.
        operation: Caller-owned generation-pinned indexed authority operation.
    """
    cfg = settings or load_settings()
    deadline_engine = DeadlineEngine(authority=operation)
    provider_kind = cfg.cadrumo_auth_provider if cfg.cadrumo_auth_provider is not None else AuthProviderKind.CERTIFICATE
    submission_engine = SubmissionEngine(
        auth_provider=select_provider(
            provider_kind,
            settings=cfg,
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            operator_scope_ports=operator_scope_ports,
            operation=operation,
        ),
        deadline_checker=build_revision_deadline_window_checker(profile=profile, engine=deadline_engine),
        settings=cfg,
        repository=workflow_gate_ports.submission_repository,
    )
    return WorkflowEngine(
        deadline_engine=DeadlineEngineAdapter(deadline_engine),
        filing_draft_builder=_RevisionDraftBuilder(
            revision=revision,
            work_unit=work_unit,
            actor=actor,
            clock=clock,
            draft_review_ports=draft_review_ports,
            draft_repository=workflow_gate_ports.draft_repository,
            operation=operation,
        ),
        submission_engine=submission_engine,
        session=None,
        certificate_bundle=None,
        inputs_provider=RevisionInputsProvider(
            revision=revision,
            work_unit=work_unit,
            operation=operation,
        ),
        settings=cfg,
        authority_operation=operation,
    )


def run_revision_workflow_gate(
    *,
    engine: WorkflowEngine,
    profile: TaxpayerProfile,
    work_unit: WorkUnit,
    today: date,
    runs_dir: Path | None,
    run_repository: WorkflowRunRepositoryProtocol,
    operation: PinnedAuthorityOperation,
    resumed_from: str | None = None,
    purpose: WorkflowPurpose = WorkflowPurpose.FILE,
) -> WorkflowResult:
    """Run and persist the workflow gate for one modelo work unit and return a :class:`WorkflowResult`.

    ``purpose`` selects the workflow policy: VERIFY validates the calculation
    independently of the filing-window calendar, while FILE retains the local
    filing obligation gate and late-filing handling. Every result is saved through
    ``run_repository`` before the caller sees it. If the workflow aborts, the
    persisted result is raised as :class:`ModeloWorkflowGateError`; no downstream
    verification or filing state should be written by the caller after that.

    Returns:
        The successful :class:`WorkflowResult`.

    Args:
        engine: The :class:`WorkflowEngine` configured for the target revision.
        profile: The :class:`TaxpayerProfile` used by the workflow run.
        work_unit: The :class:`WorkUnit` whose
            modelo and period select the workflow target.
        today: Reference date for deadline and preflight stages.
        runs_dir: Optional filesystem location for persisted workflow runs.
        run_repository: Repository that stores the resulting workflow run.
        operation: Caller-owned generation-pinned authority operation; the run
            addresses its obligation on the caller's generation.
        resumed_from: Optional workflow run id when this execution resumes a
            prior run.
        purpose: Workflow policy to apply, usually VERIFY or FILE.
    """
    result = asyncio.run(
        engine.run_for_period(
            profile,
            work_unit.modelo,
            workflow_period_for_work_unit(work_unit, operation=operation),
            today=today,
            resumed_from=resumed_from,
            purpose=purpose,
            authority=operation,
        ),
    )
    run_repository.save(result, runs_dir=runs_dir)
    if result.final_stage is WorkflowStage.ABORTED:
        raise ModeloWorkflowGateError(result, precondition_verdict=result.steps[-1].precondition_verdict)
    return result


__all__ = [
    "RevisionInputsProvider",
    "build_revision_deadline_window_checker",
    "build_revision_workflow_engine",
    "run_revision_workflow_gate",
    "workflow_period_for_work_unit",
]
