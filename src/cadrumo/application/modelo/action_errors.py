"""Typed exception vocabulary for modelo application actions.

The classes in this module are the stable application-layer errors raised by
modelo work-unit lifecycle, calculation, verification, filing, amendment,
external-import, and workflow-gate services. They all inherit from
:class:`cadrumo.domain.modelos.errors.ModeloError` so CLI and API error
boundaries can route them through the central error-code registry without
depending on the implementation module that raised them.

Most classes are deliberately thin taxonomy markers whose operator-facing code
and message key live in :mod:`cadrumo.core.errors.registry`. The richer
contracts are kept here when the exception must preserve domain context without
leaking it into rendered error payloads, as with
:class:`ModeloWorkflowGateError` and its private
:class:`~cadrumo.application.workflow.run_models.WorkflowResult`.

See Also:
    :mod:`cadrumo.application.modelo.action_errors`:
        Defining module for these action errors; the package initializer is inert.
    :mod:`cadrumo.core.errors.registry`:
        Maps these exception classes to stable error codes and message keys.
    :mod:`cadrumo.application.modelo.workflow_gate`:
        Raises :class:`ModeloWorkflowGateError` after persisting an aborted
        workflow run.
    :mod:`cadrumo.application.modelo.profile_readiness_gate`:
        Raises :class:`ModeloProfileReadinessError` for filing-grade profile
        preflight failures.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Final, Literal, override

from ...core.absence_attestation_family import PRIOR_CARRY_FAMILIES
from ...core.errors.hierarchy import CadrumoError, RecordedRegisteredError
from ...core.errors.not_found import CoreNotFoundError
from ...core.operator_action_enums import ActionEvidenceProvenance
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.filing_record import FilingDeclarationKind
from ..ledger.persistence_ports import LedgerPersistenceConflictError
from ..operations.next_step import OperationNextStepErrorMixin, OperationNextStepWording
from ..operator_actions.models import PreconditionVerdict
from ..workflow.abort import WorkflowAbortReason
from ..workflow.run_models import WorkflowResult
from .edit_downstream_refusal import downstream_refusal_error
from .edit_models import (
    ModeloEditCarryWithdrawalBlock,
    ModeloEditCompatibilityRefusalV1,
    ModeloEditDomainRefusalV1,
    ModeloEditParseRefusalV1,
    ModeloEditRefusalV1,
    ModeloEditStaleBaselineRefusalV1,
    ModeloEditUnsupportedIntentRefusalV1,
    ModeloEditVersionRefusalV1,
)
from .preconditions import ModeloPreconditionFailure, build_modelo_precondition_failure_for_scenario
from .work_lifecycle_refusal_failures import mutation_stale_failure, revision_state_failure, work_unit_absent_failure

WORKFLOW_GATE_LEGAL_REFS: tuple[str, ...] = (
    "ley-58-2003:art-119",
    "ley-58-2003:art-120",
    "ley-58-2003:art-122",
)
"""Evidence identifiers attached to workflow-gate refusal observations.

The cross-period clean-state finding keeps these centrally catalogued ids in
the workflow-gate provenance payload. They are evidence coordinates, not
branching rules or calculation inputs.
"""


class WorkUnitNotFoundError(ModeloError):
    """Raised when a work-unit lookup or mutation targets a missing id.

    The work list names each unit that exists, from which the operator can
    address one.
    """

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict:
        """Expose the door of an absent work unit."""
        return work_unit_absent_failure().verdict


if TYPE_CHECKING:
    # The mixin is always declared ahead of a registered ``ModeloError``, and
    # that sibling owns the initializer this one delegates to. Naming it here
    # types the delegation; inheriting it at runtime would bind an error code
    # to the mixin itself.
    _ModeloPreconditionErrorBase = ModeloError
else:
    _ModeloPreconditionErrorBase = object


class ModeloPreconditionErrorMixin(_ModeloPreconditionErrorBase):
    """Attach one locale-neutral application decision to a registered error."""

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_failure: ModeloPreconditionFailure | None = None,
        precondition_verdict: PreconditionVerdict | None = None,
    ) -> None:
        super().__init__(
            message,
            context=context,
            translated_message=translated_message,
            precondition_verdict=precondition_verdict,
        )
        self._precondition_failure = precondition_failure

    @property
    def precondition_failure(self) -> ModeloPreconditionFailure | None:
        """Return the failed-precondition carrier for a later transport."""
        return self._precondition_failure

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict | None:
        """Expose the one application-owned verdict to the generic CLI boundary."""
        failure = self.precondition_failure
        if failure is not None:
            return failure.verdict
        stated = super().terminal_precondition_verdict
        return stated if isinstance(stated, PreconditionVerdict) else None


class WorkUnitAlreadyDiscardedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when discard is invoked on a work unit already discarded."""


class WorkUnitMutationRefusedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a lifecycle mutation targets a rejected work-unit state.

    A raise site that knows a sharper door carries its own failure. Every other
    refusal means the unit changed after the request was read, so its status
    is the door, bound to the unit when the raise site states it in ``context``.
    """

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict:
        """Expose the carried verdict, or the status door of a unit that changed."""
        failure = self.precondition_failure
        return (failure or mutation_stale_failure(self.context)).verdict


class CalculationRevisionNotFoundError(ModeloPreconditionErrorMixin, ModeloError, CoreNotFoundError):
    """Raised when a calculation revision lookup fails.

    A raise site that knows a sharper door, such as the declaration an
    identifier turned out to name, carries its own failure. Every other lookup
    serves the default: the declarations list, from which the right revision
    can be addressed.
    """

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict:
        """Expose the carried verdict, or the default door of an absent revision."""
        failure = self.precondition_failure
        if failure is not None:
            return failure.verdict
        return build_modelo_precondition_failure_for_scenario(
            subject_leaf_key="modelo.work.revisions",
            scenario_id="modelo.work.revisions.calculation_revision.absent",
            evidence_id="modelo.work.revisions.calculation_revision",
            evidence_values={"stored": False},
            provenance=ActionEvidenceProvenance.PERSISTED_STATE,
        ).verdict


class CalculationRevisionStateError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a state transition is requested from an incompatible source state.

    A raise site that knows a sharper door carries its own failure. Every other
    refusal opens the unit's revisions, bound to the unit when the raise site
    states it in ``context``.
    """

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict | None:
        """Expose the carried verdict, or the revisions door of a state the request does not admit."""
        failure = self.precondition_failure
        return (failure or revision_state_failure(self.context)).verdict


class ModeloRevisionNotSealedError(OperationNextStepErrorMixin, CalculationRevisionStateError):
    """Refused: an artefact was asked of a calculation not yet verified, which checking the declaration settles."""

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict | None:
        """Serve the step the raise site chose, not the revisions door."""
        failure = self.precondition_failure
        return None if failure is None else failure.verdict


class ModeloVerificationRaceError(OperationNextStepErrorMixin, LedgerPersistenceConflictError):
    """Locked: another operation changed what a verification read before it could publish its result.

    Nothing was written. It stays a ledger persistence conflict, so a caller that
    replays a lost race still catches it; the raise site offers checking the
    declaration again, which reads the changed state afresh.
    """


class ModeloOperationSubjectNotWorkUnitError(OperationNextStepErrorMixin, ModeloError):
    """Refused: a request's subject is not the work unit that owns the stored record its payload names.

    An operation whose subject is a stored work unit is addressed by that unit,
    never by the record it acts on, so a calculation revision id or another
    unit's id is the wrong subject. The door opens the declaration that does
    own the record, from which the request can be made again.
    """


class ModeloRecordNotFoundError(ModeloError):
    """Raised when a filing record lookup fails."""


class VerificationReportNotFoundError(ModeloError):
    """Raised when a verification report lookup fails."""


class VerificationOutcomeIncompleteError(ModeloError):
    """Raised when a revision's granting report was saved but the revision was never marked verified.

    Verification persists its report before it locks the revision, so a run that
    stops between the two leaves a draft beside a grant. Its outcome is not known
    to have completed; running verification again settles it.
    """


class AmendmentEvidenceMissingError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when the modelo-amend path lacks imported official evidence."""


_AMENDMENT_EVIDENCE_MISSING_LOCALE_KEYS: Final[Mapping[FilingDeclarationKind, str]] = MappingProxyType(
    {
        FilingDeclarationKind.COMPLEMENTARIA: "errors.refused.refused_modelo_amendment_evidence_missing_complementaria",
        FilingDeclarationKind.SUSTITUTIVA: "errors.refused.refused_modelo_amendment_evidence_missing_sustitutiva",
        FilingDeclarationKind.RECTIFICATIVA: "errors.refused.refused_modelo_amendment_evidence_missing_rectificativa",
    }
)
_AMENDMENT_EVIDENCE_MISSING_LOCALE_KEY: Final = "errors.refused.refused_modelo_amendment_evidence_missing"


def amendment_evidence_missing_message_key(kind: FilingDeclarationKind) -> str:
    """The refusal sentence for a correction of ``kind`` that lacks official evidence, naming that kind."""
    return _AMENDMENT_EVIDENCE_MISSING_LOCALE_KEYS.get(kind, _AMENDMENT_EVIDENCE_MISSING_LOCALE_KEY)


def amendment_evidence_missing_precondition(
    *,
    subject_leaf_key: Literal["modelo.work.amend", "modelo.work.amend_wizard", "modelo.export"],
    work_unit_id: str,
    filing_record_id: str,
) -> ModeloPreconditionFailure:
    """Return the refusal for an amendment baseline AEAT has not attested.

    An amendment corrects a declaration AEAT received, so its baseline needs the
    imported justificante; the door is importing that evidence for the work unit.
    The evidence kind and its reference are on the operator's justificante, so
    the door asks for them.
    """
    return build_modelo_precondition_failure_for_scenario(
        subject_leaf_key=subject_leaf_key,
        scenario_id=f"{subject_leaf_key}.external_evidence.missing",
        evidence_id=f"{subject_leaf_key}.external_evidence",
        evidence_values={
            "work_unit_id": work_unit_id,
            "filing_record_id": filing_record_id,
            "external_evidence_present": False,
        },
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
        action_argument_values={"work_unit_id": work_unit_id},
        missing_action_arguments=("evidence_kind",),
    )


def modelo_work_wizard_retry_exhausted_precondition(
    *,
    work_unit_id: str,
    retry_limit: int,
) -> ModeloPreconditionFailure:
    """Return the declared no-action outcome after the wizard exhausts its retries."""
    return build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.work.wizard",
        scenario_id="modelo.work.wizard.inputs.retry_exhausted",
        evidence_id="modelo.work.wizard.retry_limit",
        evidence_values={"work_unit_id": work_unit_id, "retry_limit": retry_limit},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
    )


class AmendmentDetailRowsRequiredError(ModeloError):
    """Raised when an amendment omits detail rows that constitute the declaration.

    For M184, M232, M347 and M349 the per-counterpart rows ARE the return, so
    an amendment filed without them declares that there were none. That is a
    substantive statement about the period, and the two amendment kinds make
    opposite ones: LGT art. 122.2 para. 2 has a complementaria COMPLETE the
    original (its rows are the ones being ADDED) while a sustitutiva REPLACES
    it (its rows are the full corrected set). Nothing in the amendment call
    distinguishes them, and inheriting the baseline's rows would silently pick
    the second reading while the corrected aggregate totals were computed for
    neither. So the operator states the rows rather than the code guessing.
    """


class AmendmentM303RectificativaMotiveError(ModeloError):
    """Raised when the closed M303 rectificativa motive is missing or inapplicable."""


class AmendmentTargetStateError(ModeloError):
    """Raised when the modelo-amend path targets a non-current filing record."""


class AmendmentKindNotPermittedError(ModeloError):
    """Raised when the requested amendment kind is not legally available for the period.

    AEAT's amendment mechanism changed over time: the unified autoliquidación
    rectificativa (LGT art. 120.4, RD 117/2024) replaced the dual
    complementaria/solicitud-de-rectificación regime (LGT art. 122.2 /
    art. 120.3) only from the period each modelo's own orden establishes (see
    :mod:`cadrumo.core.amendment_kind_regime`). Requesting ``rectificativa`` for
    a pre-adoption period, or ``complementaria`` for a modelo/period where
    rectificativa has replaced it as the ordinary correction mechanism, is
    refused rather than silently accepted or silently downgraded — the accepted
    kind set for the resolved period is always named in the refusal.
    """


class AmendmentComplementariaLiabilityDecreaseError(ModeloError):
    """Raised when a pre-rectificativa complementaria would decrease liability.

    Before the autoliquidación rectificativa unification (LGT art. 120.4), a
    self-filed ``complementaria`` (LGT art. 122.2) can only ever RAISE the
    taxpayer's own declared tax due (or lower a requested devolución): "los
    obligados tributarios podrán presentar autoliquidaciones complementarias"
    when the new autoliquidación yields "un importe a ingresar superior... o
    una cantidad a devolver inferior". A correction that LOWERS the declared
    liability is not a complementaria in law; it requires the separate
    ``solicitud de rectificación`` procedure (LGT art. 120.3, developed by RGAT
    art. 126-128). Filing a liability-decreasing correction as a
    complementaria would silently misrepresent which legal procedure the
    taxpayer used, so it is refused with guidance toward the correct
    procedure rather than silently accepted.
    """


class StoredCalculationDriftError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a persisted calculation revision has drifted from its content-addressed id.

    The stored revision can no longer be trusted, and calculating the work unit
    again writes a fresh revision from its sources, so that is its door. The
    work unit is bound when the raise site states it in ``context``.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_failure: ModeloPreconditionFailure | None = None,
    ) -> None:
        """Carry the caller's verdict, or the recalculation door of the drifted work unit."""
        work_unit_id = None if context is None else context.get("work_unit_id")
        super().__init__(
            message,
            context=context,
            translated_message=translated_message,
            precondition_failure=precondition_failure
            or _stored_drift_failure(work_unit_id if isinstance(work_unit_id, str) else None),
        )


def _stored_drift_failure(work_unit_id: str | None) -> ModeloPreconditionFailure:
    return build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.work.calculate",
        scenario_id="modelo.work.calculate.stored_revision.drifted",
        evidence_id="modelo.work.calculate.stored_revision",
        evidence_values={"intact": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        action_argument_values=None if work_unit_id is None else {"work_unit_id": work_unit_id},
        missing_action_arguments=() if work_unit_id is not None else ("work_unit_id",),
    )


class StoredRowFieldScalarInputError(ModeloError):
    """Raised when a saved revision holds one scalar input for a casilla detail rows carry.

    Calculate refuses such an input; a revision saved before it did records an
    operator input with no observation behind it, which no evidence capture can
    explain. Recalculating the work unit replaces it.
    """


class LedgerEvidenceRecaptureRefusedError(ModeloError):
    """Raised when a sealed revision's evidence cannot be re-bundled from the live ledger.

    Recapture exists to pick up evidence attached AFTER a revision was sealed —
    an invoice linked to a row the filing gate refused — without disturbing the
    facts the filing asserts. That is only sound while the tax facts themselves
    are unchanged, because the revision's content address is derived from them
    and the bundle is pegged to their fingerprint.

    A moved row fingerprint therefore means something else happened: the ledger
    drifted, and the revision no longer describes it. That is staleness, whose
    remedy is a fresh calculation, not a re-bundle. Recapturing over it would
    silently swap the fact basis underneath a sealed filing while leaving its
    id and casilla values asserting the old one.
    """


class ExternalModeloImportError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when the external-filing import path cannot persist an imported baseline."""


class ModeloLocalObservationError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when an operator-supplied local observation cannot be persisted."""


class ModeloCrossPeriodCleanStateError(OperationNextStepErrorMixin, ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a filing-grade workflow lacks clean prior-filing proof.

    When the refusal knows which prior declaration to put right first, it
    serves that declaration's step.
    """


class ModeloWorkflowGateError(ModeloError):
    """Raised when the workflow gate refuses an internal file transition.

    The constructor stores the live :class:`~cadrumo.application.workflow.run_models.WorkflowResult`
    on a private attribute and exposes it through :attr:`result`. The rendered
    error context contains only primitive machine codes (``abort_code`` and
    ``stage``), which keeps CLI JSON/text payloads stable while allowing
    diagnostics and tests to inspect the full workflow run.

    See Also:
        :func:`cadrumo.application.modelo.workflow_gate.run_revision_workflow_gate`:
            Persists the workflow run and raises this error for aborted results.
        :func:`cadrumo.core.errors.error_codes.render_error_text`:
            Renders the primitive context without serialising the live result.
    """

    def __init__(self, result: WorkflowResult, *, precondition_verdict: PreconditionVerdict | None = None) -> None:
        """Initialize the error from the aborted workflow result, deriving its rendered context.

        ``precondition_verdict`` is the verdict the run already persisted; the error serves
        the run's own, so a raise site restating it changes nothing.
        """
        self._result = result
        reason = result.aborted_reason.value if result.aborted_reason is not None else "unknown"
        # An empty obligation window has its own registered copy, which says
        # the verified revision can still be exported; every other abort
        # renders the run's own summary.
        translated_message = (
            None if result.aborted_reason is WorkflowAbortReason.NO_PENDING_OBLIGATION else result.summary_locale_key
        )
        super().__init__(
            translated_message=translated_message,
            context={
                "abort_code": reason,
                "stage": result.final_stage.value,
            },
            precondition_verdict=precondition_verdict,
        )

    @property
    def result(self) -> WorkflowResult:
        """Return the live :class:`~cadrumo.application.workflow.run_models.WorkflowResult` that triggered the abort."""
        return self._result

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict:
        """Return the persisted terminal verdict without exposing the live run.

        The workflow-result model requires every aborted run to end in a failed
        step carrying this verdict.  Keeping the result private avoids a raw
        persistence-object leak through generic error context, while the CLI
        boundary can schema-resolve this exact application-owned decision.
        """
        verdict = self._result.steps[-1].precondition_verdict
        if verdict is None:  # defensive: WorkflowResult normally rejects this shape
            raise ValueError("aborted workflow gate result has no terminal precondition verdict")
        return verdict


class AmendmentOverrideCasillaError(ModeloError):
    """Raised when an amendment override targets an undeclared casilla id.

    Each raise site carries the verdict of its cause: the declared-casilla
    listing, the operator's decision for a row field, or a terminal authority.
    """


class AmendmentVerificationRefusedError(ModeloError):
    """Raised when the corrected casilla map fails verification."""


class CalculationRegistryUnavailableError(ModeloError):
    """Raised when the registry snapshot for a work unit cannot be resolved."""


class ModeloAggregationBindingError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when bucket-derived aggregation bindings conflict with caller input."""


class ModeloAggregationInputConflictError(ModeloAggregationBindingError):
    """Raised before anything is written when an input the filer supplied contradicts its own sources.

    A refusal the filer puts right, not a failure: a figure typed over a
    computed box, a Modelo 210 income type or manual rows chosen against the
    ledger route, detail rows that disagree with the rows the records give, or
    a Modelo 200 ledger without its accounting result. The base error remains
    for resolver wiring the filer never touches.
    """


class ModeloLedgerPreflightBlockedError(OperationNextStepErrorMixin, ModeloPreconditionErrorMixin, ModeloError):
    """Raised before anything is written when the period's ledger readiness blocks a calculation.

    A refusal, not a failure: the calculation stops on a movement the person can
    correct, and nothing has been recorded. Its words name that movement by its
    date, description and amount, never by its internal identifier. Its context
    carries one entry for each movement or invoice that blocks the period.
    """


class ModeloClearedCasillaSourceFedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised before persistence when an explicitly cleared casilla still receives a source value.

    Recording the clear would leave the revision saying "cleared" and carrying
    the source's value for the same casilla. Withdrawing a source value is not
    a clear; the operator restores the source instead.
    """


class ModeloRequiredBindingsMissingError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when Modelo 202 lifecycle work lacks required calculation bindings."""


class ModeloProfileReadinessError(OperationNextStepErrorMixin, ModeloPreconditionErrorMixin, ModeloError):
    """Raised when filing-grade modelo work starts with missing active-profile facts.

    Carries the declared precondition failure so the operator surface resolves
    the recovery from the scenario identity and its machine facts rather than
    from a rendered explanation.

    A refusal owned by the profile rather than by one modelo leaf - an
    unfinished profile setup, which every filing-grade verb re-checks - carries
    ``profile_precondition_verdict`` instead: the gate that raises it does not
    know which leaf called it, so it cannot honestly name a leaf scenario.

    ``next_step`` is the first operation the refusal offers for putting it right -
    filling in the first profile detail it names, or declaring the setup
    complete - chosen where the refusal is raised, because that is the only
    place that knows which of the two stopped the work. ``further_steps`` fill
    in each other detail it names.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_failure: ModeloPreconditionFailure | None = None,
        profile_precondition_verdict: PreconditionVerdict | None = None,
        next_step: OperationNextStepWording | None = None,
        further_steps: tuple[OperationNextStepWording, ...] = (),
    ) -> None:
        """Initialize the refusal with at most one leaf-scoped or profile-scoped decision."""
        if precondition_failure is not None and profile_precondition_verdict is not None:
            raise ValueError("a profile readiness refusal carries one precondition decision, not two")
        super().__init__(
            message,
            context=context,
            translated_message=translated_message,
            precondition_failure=precondition_failure,
            next_step=next_step,
            further_steps=further_steps,
        )
        self._profile_precondition_verdict = profile_precondition_verdict

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict | None:
        """Expose the leaf-scoped or profile-scoped decision to the generic boundary."""
        failure = self.precondition_failure
        return failure.verdict if failure is not None else self._profile_precondition_verdict


class M303FilingEvidenceError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when Modelo 303 filing-instance evidence fails its revision-time validation.

    Carries the declared precondition failure rather than a rendered
    explanation, so the operator surface resolves the recovery from the
    scenario identity and its machine facts.
    """


class M303Exonerado390AttestationUnadmissibleError(M303FilingEvidenceError):
    """Raised when the supplied Modelo 390 applicability attestation cannot back this Modelo 303.

    The identifier pair may be malformed, or the attestation it names may be
    unknown to this profile's custody, recorded for another profile or period,
    stale against the current profile, or contradicted by another attestation.
    Each is the operator's evidence being refused, not a storage fault.
    """


class CasillaProvenanceMissingError(ModeloError):
    """Raised when an engine-result casilla has no registry definition."""


class ModeloApplicabilityFilterError(ModeloError):
    """Raised when an unknown applicability filter name is encountered."""


class ModeloPredicateDateRequiredError(ModeloError):
    """Raised when a predicate reads a taxpayer fact that depends on a date and the caller holds none.

    EU/EEA membership is a fact of the date it is asked on. A verification run
    names the period it checks, so a missing date is a calling-code defect;
    the run date is never a substitute.
    """


class ModeloVerificationPredicateMalformedError(ModeloError):
    """Raised when a registry verification predicate cannot be admitted to its route.

    An unparseable expression, an operator without an evaluator on the route,
    a casilla count outside the operator's specification, or an unreadable
    registry-authored literal is a registry-authoring defect. Verification
    refuses rather than reading the predicate as holding or as not firing;
    the context names the operator, the refusal kind and the route.
    """


class ModeloRefundElectionNotEligibleError(ModeloError):
    """Raised when an operator elects a Modelo 303 refund for an ineligible period.

    A non-REDEME taxpayer may request a negative Modelo 303 result back as a refund
    (devolución, Tipo de declaración ``D``) only in the last filing period of the
    year (the annual liquidación, Ley 37/1992 art. 116). Electing ``devolver`` for
    any earlier period is refused rather than silently downgraded to compensación —
    a silent downgrade would hide that the operator's refund request was discarded,
    and a silent upgrade would file a refund the law does not permit for the period.
    The fix is operator-driven: carry the credit forward (``compensar``), or make
    the election in the year's last period.
    """


class ModeloPaymentElectionIncompatibleError(ModeloError):
    """Raised when a non-default payment election contradicts the result sign."""


class ModeloPaymentElectionCapabilityRefusedError(ModeloError):
    """Raised when a canonical payment election lacks a grounded capability.

    ``CUENTA_CORRIENTE`` remains typed so its future capability does not fork
    the contract, but is refused until officially grounded. It never infers or
    reuses a charge account.
    """


class ModeloInstalmentElectionRefusedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a two-instalment payment is elected where the law does not admit it.

    The split exists only for a modelo that declares it, only for a result to
    pay, never for a corrective declaration, and only when the declaration is
    filed within its period; a second instalment direct-debited needs a charge
    account. The context's ``reason`` names which condition failed.
    """


class ModeloResultDispositionUncodifiedError(ModeloError):
    """Raised when a layout declares "Tipo de declaración" but no code set is codified.

    The header is a filing fact whose closed code set comes from the modelo's
    record design. Without that codified set any value written there would be
    a guess, so the export or filing is refused rather than defaulted to ``I``.
    """


class ModeloPriorDomiciliationElectionRefusedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a prior-direct-debit election lacks legal, registry, or U-proof authority.

    Each raise site carries the door of its cause: importing the baseline's
    justificante, capturing its filed observation, the operator's decision, or
    a terminal fault of the stored baseline or the registry layout.
    """


class ModeloRefundAccountMissingError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a refund-disposition export has no refund account on file.

    When the determined disposition is a refund (devolución, ``D`` / ``V`` /
    ``X``) the fichero must carry the cuenta-devolución block AEAT pays into —
    the IBAN, plus the SWIFT-BIC and foreign-bank block for a non-SEPA account.
    If no own account resolves for the refund role (no per-filing choice and no
    REFUND designation in the ledger own-account register), or the one that
    resolves is closed, the export REFUSES rather than emitting an empty or
    partial DID block: an empty refund block produces a devolución fichero AEAT
    cannot pay — a silent, defective filing. The fix is operator-driven:
    designate a refund own account, choose one for the filing, or carry the
    credit forward (``compensar``) instead of requesting a refund.
    """


class ModeloChargeAccountMissingError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when a domiciliación export has no charge account on file.

    A ``U`` declaration instructs AEAT to debit the taxpayer's account. The
    DID page therefore needs an own account resolved for the charge role (a
    per-filing choice or a CHARGE designation); a refund designation is a
    destination for payments from AEAT and cannot satisfy a debit instruction.
    The export refuses rather than falling back to that separate account or
    writing an empty account page.
    """


_ACCOUNT_MISSING_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "charge": "errors.refused.refused_modelo_charge_account_missing",
        "refund": "errors.refused.refused_modelo_refund_account_missing",
    }
)


def own_account_missing_error(
    role: Literal["charge", "refund"],
    *,
    context: Mapping[str, object] | None = None,
) -> ModeloChargeAccountMissingError | ModeloRefundAccountMissingError:
    """Refuse an export that needs an own account of ``role`` the register does not give.

    The door is adding an own account. The account's label and holding are the
    operator's to state, and the number arrives on the secret channel, so the
    verdict binds neither. Which own account serves the role is a separate
    designation made once the account exists.
    """
    precondition_failure = build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.export",
        scenario_id=f"modelo.export.{role}_account.missing",
        evidence_id=f"modelo.export.{role}_account",
        evidence_values={"account_role": role, "own_account_registered": False},
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
        missing_action_arguments=("holding", "label"),
    )
    error_type = ModeloChargeAccountMissingError if role == "charge" else ModeloRefundAccountMissingError
    return error_type(
        translated_message=_ACCOUNT_MISSING_WORDS[role],
        context={**(context or {}), "account_role": role},
        precondition_failure=precondition_failure,
    )


def instalment_election_refusal(
    reason: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ModeloInstalmentElectionRefusedError:
    """Refuse a two-instalment payment the export cannot write, naming no action.

    Paying in one go is the filer's choice about the export, which no catalogued
    action states, so the verdict records an operator decision. ``reason`` names
    the condition of the split that failed.
    """
    precondition_failure = build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.export",
        scenario_id="modelo.export.instalment_election.refused",
        evidence_id="modelo.export.instalment_election",
        evidence_values={"reason": reason, "admitted": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
    )
    return ModeloInstalmentElectionRefusedError(
        translated_message="errors.refused.refused_modelo_instalment_election",
        context={**(context or {}), "reason": reason},
        precondition_failure=precondition_failure,
    )


class ModeloExportPeriodUnmappableError(ModeloPreconditionErrorMixin, ModeloError):
    """Refused: a declaration's stored period contradicts its filing year, so no filing period maps."""


def export_period_unmappable_error(*, work_unit_id: str, period: str) -> ModeloExportPeriodUnmappableError:
    """Refuse an export whose declaration holds a period that is not of its filing year."""
    precondition_failure = build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.export",
        scenario_id="modelo.export.period.unmappable",
        evidence_id="modelo.export.period",
        evidence_values={"work_unit_id": work_unit_id, "period": period, "maps_to_filing_period": False},
        provenance=ActionEvidenceProvenance.PERSISTED_STATE,
    )
    return ModeloExportPeriodUnmappableError(
        translated_message="application.modelo.errors.export_period_unmappable",
        context={"work_unit_id": work_unit_id, "period": period},
        precondition_failure=precondition_failure,
    )


class ModeloDomiciliationPastCutoffError(ModeloError):
    """Raised when a domiciliación export is dated after the window's payment cutoff.

    The filing window's ``payment_cutoff_on`` is the last day AEAT accepts a
    direct-debit instruction for the period, which closes before the plazo
    itself. After it, a ``U`` fichero states a payment AEAT will not take, so
    the export refuses and the operator settles the result another way.
    """


class WorkUnitRevisionDivergenceError(ModeloError):
    """Raised when the registry's law-determined revision diverges from the work unit's pinned revision.

    This can only happen when the registry's law-mapping was corrected after the
    work unit was created (the creation gate now enforces resolver-equality), or
    for work units persisted before the strengthened creation gate landed.  The
    resolution is to re-create the work unit so its identity reflects the
    corrected law-determined revision.
    """


class ModeloEditRefusedError(ModeloPreconditionErrorMixin, ModeloError):
    """Raised when an admitted modelo edit is refused at its commit point and nothing changed.

    Covers the domain refusals: a disallowed intent, a value that failed
    validation or parsing, or a conflict with the current declaration. The
    typed refusal stays with the caller that produced it; only the registered
    code travels with the operation, with the door of its refusal family. The
    door leaves the work unit and the value to the operator, because the
    refusal deliberately carries neither.
    """

    edit_condition: ClassVar[str] = "value"
    edit_scenario: ClassVar[str] = "refused"

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_failure: ModeloPreconditionFailure | None = None,
    ) -> None:
        """Carry the caller's verdict, or the declared door of this refusal family."""
        super().__init__(
            message,
            context=context,
            translated_message=translated_message,
            precondition_failure=precondition_failure or _edit_refusal_failure(type(self)),
        )


class ModeloEditBaselineStaleError(ModeloEditRefusedError):
    """Raised when the declaration changed after the edit's baseline was captured."""

    edit_condition: ClassVar[str] = "baseline"
    edit_scenario: ClassVar[str] = "stale"


class ModeloEditIntentUnsupportedError(ModeloEditRefusedError):
    """Raised when an admitted edit asks for a kind of change that cannot be applied yet."""

    edit_condition: ClassVar[str] = "intent"
    edit_scenario: ClassVar[str] = "unsupported"


class ModeloEditContractIncompatibleError(ModeloEditRefusedError):
    """Raised when an edit was prepared under an edit contract this version does not accept."""

    edit_condition: ClassVar[str] = "contract"
    edit_scenario: ClassVar[str] = "incompatible"


class ModeloEditCarryWithdrawalKeepsEntriesError(ModeloEditRefusedError):
    """Raised when withdrawing a carry statement would discard other values the filer entered.

    The withdrawal would return the declaration to no calculation, and the
    filer's other values live only on that calculation; the filer states the
    carried figures instead.
    """

    edit_condition: ClassVar[str] = "carry_withdrawal"
    edit_scenario: ClassVar[str] = "keeps_entries"


class ModeloEditCarryWithdrawalFiledError(ModeloEditRefusedError):
    """Raised when a carry statement is withdrawn from a declaration recorded as filed; an amendment corrects it."""

    edit_condition: ClassVar[str] = "carry_withdrawal"
    edit_scenario: ClassVar[str] = "filed"


class ModeloEditPreflightBlockedError(ModeloEditRefusedError):
    """Raised when a confirmed edit is refused because its check reported blocking findings; it names them."""

    def __init__(self, *, findings: Sequence[str]) -> None:
        """Carry the check's blocking findings, in the words the check served."""
        super().__init__(context={"findings": " ".join(findings)})


class ModeloEditPriorValueSourceHeldError(ModeloEditRefusedError):
    """Raised when a figure is stated for an earlier return the application holds, recorded as filed or observed.

    The held return decides the carry, so a statement over it would hide it.
    When the figures filed at the AEAT differ from the held ones, the filer
    records the filed return on that declaration's filing chain, which
    reconciles it with the held entry; the carry then reads the filed figures.
    The refusal names the earlier return and, when the application holds its
    declaration, binds that declaration to the door.
    """

    edit_condition: ClassVar[str] = "prior_value"
    edit_scenario: ClassVar[str] = "source_held"

    def __init__(self, *, source: str, held_work_unit_id: str | None) -> None:
        """Name the held return, and bind its declaration to the door where the application holds one."""
        super().__init__(
            context={"source": source},
            precondition_failure=prior_value_source_held_failure(held_work_unit_id),
        )


def prior_value_source_held_failure(held_work_unit_id: str | None) -> ModeloPreconditionFailure:
    """The door of a figure stated over a held earlier return: record the return the AEAT holds on its chain.

    The evidence kind is the filer's to give; the held
    declaration is bound when the application knows it.
    """
    known = {} if held_work_unit_id is None else {"work_unit_id": held_work_unit_id}
    return build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.work.set_value",
        scenario_id="modelo.work.edit.prior_value.source_held",
        evidence_id="modelo.work.edit.prior_value",
        evidence_values={"admitted": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        action_argument_values=known or None,
        missing_action_arguments=tuple(name for name in ("evidence_kind", "work_unit_id") if name not in known),
    )


_EDIT_MISSING_ACTION_ARGUMENTS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "value": ("work_unit_id", "casilla_id", "value"),
        "baseline": ("work_unit_id",),
        "carry_withdrawal.keeps_entries": ("binding_id", "modelo", "period", "value", "work_unit_id", "year"),
        "carry_withdrawal.filed": ("from_filing_record_id", "kind", "reason"),
    }
)

PRIOR_VALUE_SOURCE_HELD_FACT: Final[str] = "upstream_source_held"
"""The fact of a refused figure stated for an earlier return the application holds; its evidence names that return."""
_PRIOR_CARRY_CODE: Final[str] = "REFUSED_MODELO_PRIOR_CARRY_ABSENCE_UNSTATED"
_PRIOR_CARRY_EDIT_MESSAGE_KEY: Final[str] = "application.modelo.errors.edit_prior_carries_unstated"
_REQUIRED_BINDINGS_CODE: Final[str] = "REFUSED_MODELO_REQUIRED_BINDINGS_MISSING"
_REQUIRED_BINDINGS_EDIT_MESSAGE_KEY: Final[str] = "application.modelo.errors.edit_required_bindings_missing"
_PRIOR_CARRY_FAMILIES: Final[frozenset[str]] = frozenset(family.value for family in PRIOR_CARRY_FAMILIES)
_CARRY_WITHDRAWAL_ERRORS: Final[Mapping[str, type[ModeloEditRefusedError]]] = MappingProxyType(
    {
        ModeloEditCarryWithdrawalBlock.KEEPS_ENTRIES.value: ModeloEditCarryWithdrawalKeepsEntriesError,
        ModeloEditCarryWithdrawalBlock.FILED.value: ModeloEditCarryWithdrawalFiledError,
    }
)


def _edit_refusal_failure(error_type: type[ModeloEditRefusedError]) -> ModeloPreconditionFailure:
    condition, scenario = error_type.edit_condition, error_type.edit_scenario
    missing = _EDIT_MISSING_ACTION_ARGUMENTS.get(f"{condition}.{scenario}")
    return build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.work.set_value",
        scenario_id=f"modelo.work.edit.{condition}.{scenario}",
        evidence_id=f"modelo.work.edit.{condition}",
        evidence_values={"admitted": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        missing_action_arguments=_EDIT_MISSING_ACTION_ARGUMENTS.get(condition, ()) if missing is None else missing,
    )


def _prior_carry_edit_refusal(family: str) -> RecordedRegisteredError:
    """The refusal of an edit that leaves an earlier-ejercicio carry unstated, under that refusal's public code.

    It names no box, amount or binding: the door is the statement of the
    carries, which the declaration's form serves with its own words.
    """
    failure = build_modelo_precondition_failure_for_scenario(
        subject_leaf_key="modelo.work.calculate",
        scenario_id=f"modelo.work.calculate.prior_carries.{family}_unstated",
        evidence_id=f"modelo.work.calculate.prior_carries.{family}_unstated.observation",
        evidence_values={"family": family},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        missing_action_arguments=("work_unit_id",),
    )
    return RecordedRegisteredError(
        _PRIOR_CARRY_CODE, translated_message=_PRIOR_CARRY_EDIT_MESSAGE_KEY, precondition_verdict=failure.verdict
    )


def _required_bindings_edit_refusal(binding_ids: tuple[str, ...]) -> RecordedRegisteredError:
    """The refusal of an edit whose recalculation lacks required inputs, naming them, under that refusal's code.

    The binding ids are registry declarations, never the filer's values; the
    door is the edit itself, where the filer states an input's value.
    """
    return RecordedRegisteredError(
        _REQUIRED_BINDINGS_CODE,
        translated_message=_REQUIRED_BINDINGS_EDIT_MESSAGE_KEY,
        context={"bindings": ", ".join(binding_ids)},
        precondition_verdict=_edit_refusal_failure(ModeloEditRefusedError).verdict,
    )


def _domain_refusal_error(refusal: ModeloEditDomainRefusalV1) -> CadrumoError:
    """The registered refusal of a domain refusal.

    A named cause first; then the refusal a stage after value admission
    raised, settled as itself; else the value family.
    """
    if _REQUIRED_BINDINGS_CODE in refusal.facts and refusal.evidence:
        return _required_bindings_edit_refusal(refusal.evidence)
    for fact in refusal.facts:
        withdrawal = _CARRY_WITHDRAWAL_ERRORS.get(fact)
        if withdrawal is not None:
            return withdrawal()
    if _PRIOR_CARRY_CODE in refusal.facts:
        family = next((fact for fact in refusal.facts if fact in _PRIOR_CARRY_FAMILIES), None)
        if family is not None:
            return _prior_carry_edit_refusal(family)
    if refusal.downstream is not None:
        return downstream_refusal_error(refusal.downstream)
    if PRIOR_VALUE_SOURCE_HELD_FACT in refusal.facts and refusal.evidence:
        source, *held = refusal.evidence
        return ModeloEditPriorValueSourceHeldError(source=source, held_work_unit_id=held[0] if held else None)
    return ModeloEditRefusedError()


def modelo_edit_value_refusal_verdict() -> PreconditionVerdict:
    """Return the door of a refused edit value: state it again on the work unit."""
    return _edit_refusal_failure(ModeloEditRefusedError).verdict


def modelo_edit_refusal_error(refusal: ModeloEditRefusalV1) -> CadrumoError:
    """Return the registered refusal an edit's no-effect outcome settles under.

    One error per refusal family: the refusal's addresses, facts, and evidence
    are deliberately not carried, so none of them can reach operation
    persistence or a rendered message. Three causes are served by name: a
    withdrawn carry statement that cannot leave the declaration uncalculated;
    an edit that leaves an earlier-ejercicio carry unstated, which settles
    under that refusal's public code with the door to state the carries; and
    an edit whose recalculation lacks required inputs, which settles under the
    required-bindings code naming those inputs by their registry binding ids,
    never by a value. Any other refusal a stage after value admission raised
    settles under its own registered code, value-free words and value-free
    door; the value family is left for a refused value.
    """
    match refusal:
        case ModeloEditStaleBaselineRefusalV1():
            return ModeloEditBaselineStaleError()
        case ModeloEditUnsupportedIntentRefusalV1():
            return ModeloEditIntentUnsupportedError()
        case ModeloEditVersionRefusalV1() | ModeloEditCompatibilityRefusalV1():
            return ModeloEditContractIncompatibleError()
        case ModeloEditDomainRefusalV1():
            return _domain_refusal_error(refusal)
        case ModeloEditParseRefusalV1():
            return ModeloEditRefusedError()


__all__ = [
    "PRIOR_VALUE_SOURCE_HELD_FACT",
    "WORKFLOW_GATE_LEGAL_REFS",
    "AmendmentComplementariaLiabilityDecreaseError",
    "AmendmentDetailRowsRequiredError",
    "AmendmentEvidenceMissingError",
    "AmendmentKindNotPermittedError",
    "AmendmentOverrideCasillaError",
    "AmendmentTargetStateError",
    "AmendmentVerificationRefusedError",
    "CalculationRegistryUnavailableError",
    "CalculationRevisionNotFoundError",
    "CalculationRevisionStateError",
    "CasillaProvenanceMissingError",
    "ExternalModeloImportError",
    "LedgerEvidenceRecaptureRefusedError",
    "ModeloAggregationBindingError",
    "ModeloApplicabilityFilterError",
    "ModeloChargeAccountMissingError",
    "ModeloClearedCasillaSourceFedError",
    "ModeloCrossPeriodCleanStateError",
    "ModeloDomiciliationPastCutoffError",
    "ModeloEditBaselineStaleError",
    "ModeloEditCarryWithdrawalFiledError",
    "ModeloEditCarryWithdrawalKeepsEntriesError",
    "ModeloEditContractIncompatibleError",
    "ModeloEditIntentUnsupportedError",
    "ModeloEditPreflightBlockedError",
    "ModeloEditPriorValueSourceHeldError",
    "ModeloEditRefusedError",
    "ModeloExportPeriodUnmappableError",
    "ModeloInstalmentElectionRefusedError",
    "ModeloLocalObservationError",
    "ModeloOperationSubjectNotWorkUnitError",
    "ModeloPaymentElectionCapabilityRefusedError",
    "ModeloPaymentElectionIncompatibleError",
    "ModeloProfileReadinessError",
    "ModeloRecordNotFoundError",
    "ModeloRefundAccountMissingError",
    "ModeloRefundElectionNotEligibleError",
    "ModeloRequiredBindingsMissingError",
    "ModeloVerificationRaceError",
    "ModeloWorkflowGateError",
    "StoredCalculationDriftError",
    "VerificationOutcomeIncompleteError",
    "VerificationReportNotFoundError",
    "WorkUnitAlreadyDiscardedError",
    "WorkUnitMutationRefusedError",
    "WorkUnitNotFoundError",
    "WorkUnitRevisionDivergenceError",
    "amendment_evidence_missing_message_key",
    "amendment_evidence_missing_precondition",
    "export_period_unmappable_error",
    "instalment_election_refusal",
    "modelo_edit_refusal_error",
    "modelo_edit_value_refusal_verdict",
    "modelo_work_wizard_retry_exhausted_precondition",
    "own_account_missing_error",
    "prior_value_source_held_failure",
]
