"""Typed records for cross-period clean-state evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import InternalInvariantError, pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import CalculationRevisionId, FilingRecordId, WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import OperatorActionAxis
from ...core.period import Period
from ...domain.calculations.registry.applicability_modelo202 import Modelo202BaseBasis, Modelo202InstalmentGrounds
from ...domain.calculations.registry.bindings import RegistryModeloObservation
from ...domain.calculations.registry.ids import (
    BindingId,
    LegalRefId,
    RevisionId,
    SourceRefId,
)
from ...domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from ...domain.modelos.calculation_revision_operator_layer import AttestedSource
from ...domain.modelos.filing_kind_evidence import ObservedFilingKind
from ...domain.modelos.filing_record import ExternalEvidenceKind
from ...domain.modelos.verification_report import VerificationCompletenessStatus
from .observations_repository import ObservationSourceKind


def _require_period_year(period: Period, filing_year: int, *, field_name: str) -> None:
    if period.filing_year != filing_year:
        raise ValueError(f"{field_name}.filing_year must match filing_year")


class _ObservationPayload(Protocol):
    """Structural interface for the observation envelope payload consumed here.

    Matches the public attribute surface of
    :class:`~application.calculations.cross_period_models._ObservationPayload`
    without importing its private name.
    """

    observation: RegistryModeloObservation
    source_kind: ObservationSourceKind
    member_nif: str | None
    stamped_revision_id: RevisionId
    source_metadata: dict[str, str]

    @property
    def observed_filing_kind(self) -> ObservedFilingKind:
        """Return the observed filing kind, unknown when the envelope carries none."""
        ...


class CrossPeriodDependencyOrigin(StrEnum):
    """Registry source family that created a cross-period dependency."""

    PREVIOUS_FILING_BINDING = "previous_filing_binding"
    REGISTRY_RELATION = "registry_relation"


class CrossPeriodCleanStateBlocker(StrEnum):
    """Blocking reason codes for a cross-period clean-state verdict."""

    MISSING_OBSERVATION = "missing_observation"
    MISSING_OBSERVED_CASILLA = "missing_observed_casilla"
    MISSING_CURRENT_FILING_RECORD = "missing_current_filing_record"
    DUPLICATE_CURRENT_FILING_RECORD = "duplicate_current_filing_record"
    SUPERSEDED_DEPENDENCY = "superseded_dependency"
    MISSING_CALCULATION_REVISION = "missing_calculation_revision"
    UNFILED_CALCULATION_REVISION = "unfiled_calculation_revision"
    MISSING_COMPLETE_VERIFICATION_REPORT = "missing_complete_verification_report"
    LOCAL_FILING_MISSING_EXTERNAL_EVIDENCE = "local_filing_missing_external_evidence"
    MISSING_AEAT_ACCEPTANCE = "missing_aeat_acceptance"
    MISSING_EXTERNAL_EVIDENCE = "missing_external_evidence"
    MISSING_EXTERNAL_EVIDENCE_RECORD = "missing_external_evidence_record"
    MISMATCHED_EXTERNAL_EVIDENCE_RECORD = "mismatched_external_evidence_record"
    UNRESOLVED_TAXPAYER_IDENTITY = "unresolved_taxpayer_identity"
    """No taxpayer identity was resolvable, so the justificante could not be identity-checked.

    Distinct from :attr:`MISMATCHED_EXTERNAL_EVIDENCE_RECORD`, which asserts the
    stored receipt belongs to someone else. Both once reported the same code, so
    an operator whose profile simply carried no NIF was told their filed evidence
    was mismatched -- pointing them at the receipt rather than at the profile
    field they had not filled in. The check is still fail-closed: an
    unidentifiable receipt cannot satisfy the clean-state gate. Only the reason
    given to the operator changes, and it is the reason that tells them what to
    fix.
    """
    MISSING_JUSTIFICANTE_VERIFICATION = "missing_justificante_verification"
    OBSERVATION_REVISION_VALUE_DIVERGENCE = "observation_revision_value_divergence"
    INCOMPLETE_GROUP_MEMBER_COVERAGE = "incomplete_group_member_coverage"
    MISSING_EXPECTED_GROUP_MEMBER_ROSTER = "missing_expected_group_member_roster"
    UNEXPECTED_GROUP_MEMBER_SOURCE = "unexpected_group_member_source"
    FILING_KIND_DISAGREEMENT = "filing_kind_disagreement"
    """The source filing's kind evidence contradicts itself or a complementaria-only casilla.

    Either the readings of the filed declaration named different kinds, or an
    admitted original carries a nonzero value in a casilla only a complementaria
    fills. The requirement names the coordinate and its source casillas; the
    envelope keeps every reading and its basis. No side is allowed to win, so the
    kind stays unknown until the evidence is reconciled.
    """
    HELD_SOURCE_SET_ASIDE = "held_source_set_aside"
    """The current return marks a box under which the held source does not give the figure.

    The registry declares the box on the carry, as the grupo mercantil mark that
    measures the preceding turnover over the whole group. The held return's own
    figure is set aside, so only the filer's statement of the figure settles it.
    """
    REGISTRY_REVISION_DIVERGENCE = "registry_revision_divergence"
    """Stamped revision id does not re-confirm against the law-determined revision for the source.

    A prior observation captured under a revision that is no longer the
    law-determined revision for its source context, or whose source context
    cannot be resolved for re-confirmation, must not silently propagate its
    norms. The carry is refused until the operator re-files and re-stamps
    under the current revision.
    """


OPERATOR_ACTION_BY_CROSS_PERIOD_CLEAN_STATE_BLOCKER: Mapping[
    CrossPeriodCleanStateBlocker,
    OperatorActionAxis,
] = {
    CrossPeriodCleanStateBlocker.MISSING_OBSERVATION: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.MISSING_OBSERVED_CASILLA: OperatorActionAxis.CAPTURE_EXTERNAL_EVIDENCE,
    CrossPeriodCleanStateBlocker.MISSING_CURRENT_FILING_RECORD: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.DUPLICATE_CURRENT_FILING_RECORD: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
    CrossPeriodCleanStateBlocker.SUPERSEDED_DEPENDENCY: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.MISSING_CALCULATION_REVISION: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.UNFILED_CALCULATION_REVISION: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.MISSING_COMPLETE_VERIFICATION_REPORT: OperatorActionAxis.RE_VERIFY,
    CrossPeriodCleanStateBlocker.LOCAL_FILING_MISSING_EXTERNAL_EVIDENCE: (OperatorActionAxis.CAPTURE_EXTERNAL_EVIDENCE),
    CrossPeriodCleanStateBlocker.MISSING_AEAT_ACCEPTANCE: OperatorActionAxis.FILE_PRIOR_PERIOD,
    CrossPeriodCleanStateBlocker.MISSING_EXTERNAL_EVIDENCE: OperatorActionAxis.CAPTURE_EXTERNAL_EVIDENCE,
    CrossPeriodCleanStateBlocker.MISSING_EXTERNAL_EVIDENCE_RECORD: OperatorActionAxis.CAPTURE_EXTERNAL_EVIDENCE,
    CrossPeriodCleanStateBlocker.MISMATCHED_EXTERNAL_EVIDENCE_RECORD: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
    CrossPeriodCleanStateBlocker.UNRESOLVED_TAXPAYER_IDENTITY: OperatorActionAxis.RESOLVE_IDENTITY,
    CrossPeriodCleanStateBlocker.MISSING_JUSTIFICANTE_VERIFICATION: OperatorActionAxis.CAPTURE_EXTERNAL_EVIDENCE,
    CrossPeriodCleanStateBlocker.OBSERVATION_REVISION_VALUE_DIVERGENCE: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
    CrossPeriodCleanStateBlocker.INCOMPLETE_GROUP_MEMBER_COVERAGE: OperatorActionAxis.CONFIRM_GROUP_MEMBERSHIP,
    CrossPeriodCleanStateBlocker.MISSING_EXPECTED_GROUP_MEMBER_ROSTER: OperatorActionAxis.CONFIRM_GROUP_MEMBERSHIP,
    CrossPeriodCleanStateBlocker.UNEXPECTED_GROUP_MEMBER_SOURCE: OperatorActionAxis.CONFIRM_GROUP_MEMBERSHIP,
    CrossPeriodCleanStateBlocker.FILING_KIND_DISAGREEMENT: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
    CrossPeriodCleanStateBlocker.HELD_SOURCE_SET_ASIDE: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
    CrossPeriodCleanStateBlocker.REGISTRY_REVISION_DIVERGENCE: OperatorActionAxis.RESOLVE_REVISION_MISMATCH,
}
"""Total operator-action projection retaining each native clean-state blocker."""

if set(OPERATOR_ACTION_BY_CROSS_PERIOD_CLEAN_STATE_BLOCKER) != set(CrossPeriodCleanStateBlocker):
    _unmapped_cross_period_blockers = sorted(
        blocker.value
        for blocker in set(CrossPeriodCleanStateBlocker) - set(OPERATOR_ACTION_BY_CROSS_PERIOD_CLEAN_STATE_BLOCKER)
    )
    raise InternalInvariantError(
        "every CrossPeriodCleanStateBlocker must declare an OperatorActionAxis; "
        f"unmapped: {', '.join(_unmapped_cross_period_blockers)}",
    )


class NoPriorObligationProvenanceKind(StrEnum):
    """Provenance family for a no-prior-obligation pre-activity suppression.

    A cross-period dependency anchor whose period falls strictly before the
    taxpayer's recorded activity-start
    date is scoped out of the requirement graph. The scoping is stamped with the
    provenance of the activity-start date that justified it.

    The ``NO_PRIOR_OBLIGATION_PRE_ACTIVITY`` value is the facet-kind discriminator
    carried on the evidence row; it names a *suppression*, not an evidence source,
    and is therefore categorically never an official
    :class:`ObservationSourceKind` (which families a *filing's* AEAT evidence).
    The regression in
    ``test_cross_period_clean_state_enforcement.py`` pins that exclusion.
    """

    #: The facet-kind discriminator: this requirement was suppressed because its
    #: period is pre-activity (no prior obligation could have existed).
    NO_PRIOR_OBLIGATION_PRE_ACTIVITY = "no_prior_obligation_pre_activity"

    #: The facet-kind discriminator: this Modelo 202 pago-fraccionado requirement
    #: was suppressed because the taxpayer is a first-year Impuesto sobre
    #: Sociedades filer under modalidad cuota (LIS art. 40.2). The pago fraccionado
    #: in modalidad cuota is computed as a percentage of the cuota íntegra of the
    #: LAST IS return whose filing deadline has elapsed (LIS art. 40.2); a company
    #: whose first IS year is the target year has no such prior IS return, so the
    #: art. 40.2 modality produces no pago-fraccionado obligation and the
    #: cross-period dependency demanding evidence of a prior Modelo 200/202 that
    #: never existed is scoped out. This applies ONLY to art. 40.2 (cuota) — under
    #: art. 40.3 (base imponible, INCN > 6.000.000 €) the pago fraccionado is
    #: computed on the current year's running base and IS owed in the first year,
    #: so that modality is never suppressed.
    NO_FRACTIONAL_PAYMENT_OBLIGATION_FIRST_YEAR = "no_fractional_payment_obligation_first_year"

    #: The activity-start date is the operator-declared ``activity_start_date``
    #: field. Censal facts are operator-supplied through ``config profile edit``
    #: (the live Modelo 036 censo read was retired: AEAT exposes no read-only
    #: "Mis Datos Censales" projection), so this is the sole provenance kind for
    #: a scoped-out no-prior-obligation dependency. Carries the advisory.
    OPERATOR_DECLARED = "operator_declared"


class NoPriorObligationProvenance(BaseModel):
    """Typed marker that a dependency was scoped out as no-prior-obligation.

    Records the activity-start date that scoped a pre-activity dependency out
    of the requirement graph and the
    provenance kind of that date. The date is operator-declared — censal facts
    are operator-supplied through ``config profile edit`` since the live Modelo
    036 censo read was retired — so ``OPERATOR_DECLARED`` is the sole provenance
    kind. The suppression is an explicit, auditable outcome
    (``no-silent-under-declaration``), never a silent omission.
    """

    model_config = STRICT_FROZEN_CONFIG

    facet_kind: NoPriorObligationProvenanceKind = NoPriorObligationProvenanceKind.NO_PRIOR_OBLIGATION_PRE_ACTIVITY
    activity_start_date: date
    provenance_kind: NoPriorObligationProvenanceKind = NoPriorObligationProvenanceKind.OPERATOR_DECLARED

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _provenance_kind_is_a_source_kind(self) -> Self:
        if self.provenance_kind is not NoPriorObligationProvenanceKind.OPERATOR_DECLARED:
            raise ValueError(
                f"provenance_kind must be OPERATOR_DECLARED, got {self.provenance_kind.value!r}",
            )
        return self

    @property
    def is_operator_declared(self) -> bool:
        """True when the activity-start date is operator-declared (carries the advisory)."""
        return self.provenance_kind is NoPriorObligationProvenanceKind.OPERATOR_DECLARED


class Modelo202InstalmentNotOwedProvenance(BaseModel):
    """Why an unfiled Modelo 202 instalment counts as nothing paid: its own verdict.

    Below the LIS art. 40.3 threshold the Modelo 202 is presented only in an
    instalment where an ingreso results (Orden HFP/227/2017 art. 1.3), so an
    instalment whose verdict says nothing was owed was rightly never filed and
    contributes 0.00. The grounds carry the catalogue's served reason and legal
    references for that verdict, and the base fields name the art. 40.2 base
    and the return it was read from where the base decided it.
    """

    model_config = STRICT_FROZEN_CONFIG

    grounds: Modelo202InstalmentGrounds
    base_value: Decimal | None = None
    base_basis: Modelo202BaseBasis | None = None
    base_source_modelo: str | None = None
    base_source_period: Period | None = None


def _period_strictly_before_activity_start(period: Period, activity_start_date: date) -> bool:
    """Return whether ``period`` falls STRICTLY before the activity-start date.

    The ratified boundary semantics: the
    alta-CONTAINING period IS the first obligation; only STRICTLY-prior periods
    are suppressed. A period is strictly-prior when its entire inclusive span ends
    before the activity-start date - mirroring the deadline engine's pre-start
    gate (``closes_on < activity_start_date``,
    :func:`domain.deadlines.engine.window_outside_activity_period`) against
    the same operator-declared
    field. The comparison is routed through :class:`Period` boundary authority
    (:attr:`Period.end_date`) per ``aeat-registry-authority-flow`` - no
    parallel inclusion math.

    A period whose span contains the activity-start date returns ``False`` (it is
    the first obligation, in scope). A period with no calendar span
    (instalment/extended claves) cannot be positioned against a date and returns
    ``False`` (never suppressed), so the scoping never silently drops a
    non-calendar anchor.
    """
    if not period.has_date_span():
        return False
    return period.end_date < activity_start_date


ObservationPayload = _ObservationPayload


def period_strictly_before_activity_start(period: Period, activity_start_date: date) -> bool:
    """Report whether ``period`` closes before economic activity began."""
    return _period_strictly_before_activity_start(period, activity_start_date)


class CrossPeriodDependencyRequirement(BaseModel):
    """One upstream filed declaration required by a target registry snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    source_modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: Period
    source_casilla_ids: tuple[CasillaId, ...] = Field(min_length=1)
    required_source_casilla_ids: tuple[CasillaId, ...] | None = None
    source_presence_groups: tuple[tuple[CasillaId, ...], ...] = ()
    positive_part_casilla_ids: tuple[CasillaId, ...] = ()
    """The source casillas every reader takes only for what they hold above zero."""
    origin: CrossPeriodDependencyOrigin
    origin_ids: tuple[str, ...] = Field(min_length=1)
    legal_refs: tuple[LegalRefId, ...] = Field(min_length=1)
    source_refs: tuple[SourceRefId, ...] = Field(min_length=1)
    requires_member_fan_in: bool = False

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_matches_filing_year(self) -> Self:
        _require_period_year(self.period, self.filing_year, field_name="period")
        if self.required_source_casilla_ids is not None and not set(self.required_source_casilla_ids) <= set(
            self.source_casilla_ids
        ):
            raise ValueError("required_source_casilla_ids must be candidate source_casilla_ids")
        candidate_ids = set(self.source_casilla_ids)
        for group in self.source_presence_groups:
            if not group or not set(group) <= candidate_ids:
                raise ValueError("source_presence_groups must be non-empty subsets of source_casilla_ids")
        return self

    @property
    def enforced_source_casilla_ids(self) -> tuple[CasillaId, ...]:
        """Return mandatory source casillas, defaulting to every candidate."""
        if self.required_source_casilla_ids is None:
            return self.source_casilla_ids
        return self.required_source_casilla_ids

    @property
    def key(self) -> tuple[str, int, str, CrossPeriodDependencyOrigin, tuple[str, ...]]:
        """Return the identity tuple that distinguishes this dependency."""
        return (self.source_modelo, self.filing_year, self.period.registry_token, self.origin, self.origin_ids)


class CrossPeriodExpectedMemberSet(BaseModel):
    """Expected grupo-de-entidades members for one member fan-in dependency."""

    model_config = STRICT_FROZEN_CONFIG

    source_modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: Period
    member_nifs: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_matches_filing_year(self) -> Self:
        _require_period_year(self.period, self.filing_year, field_name="period")
        return self

    @property
    def requirement_key(self) -> tuple[str, int, str]:
        """Return the dependency key this expected member roster proves."""
        return (self.source_modelo, self.filing_year, self.period.registry_token)


class CrossPeriodDependencyInventoryItem(BaseModel):
    """Registry-derived cross-period dependency coverage for one target snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    target_modelo: str = Field(min_length=1, max_length=16)
    target_revision_id: RevisionId = Field(min_length=1)
    target_filing_year: FilingYear
    target_period: Period
    dependencies: tuple[CrossPeriodDependencyRequirement, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_matches_filing_year(self) -> Self:
        _require_period_year(
            self.target_period,
            self.target_filing_year,
            field_name="target_period",
        )
        return self

    @property
    def source_modelos(self) -> tuple[str, ...]:
        """Return the upstream modelos required by this target snapshot."""
        return tuple(sorted({requirement.source_modelo for requirement in self.dependencies}))


class CrossPeriodDependencyInventory(BaseModel):
    """Registry-derived inventory of all cross-period target snapshots for a filing year."""

    model_config = STRICT_FROZEN_CONFIG

    filing_year: FilingYear
    items: tuple[CrossPeriodDependencyInventoryItem, ...] = ()

    @property
    def target_modelos(self) -> tuple[str, ...]:
        """Return target modelos that declare filing-history dependencies."""
        return tuple(sorted({item.target_modelo for item in self.items}))

    @property
    def source_modelos(self) -> tuple[str, ...]:
        """Return upstream modelos required by the inventory."""
        return tuple(sorted({source_modelo for item in self.items for source_modelo in item.source_modelos}))


class OperatorAttestedValue(BaseModel):
    """One figure the operator stated for an earlier filing the product cannot hold."""

    model_config = STRICT_FROZEN_CONFIG

    binding_id: BindingId
    value: str = Field(min_length=1)
    sources: tuple[AttestedSource, ...] = Field(min_length=1)
    """Every earlier filing the statement covers: one for a previous-filing carry, each period of a relation."""
    taken_from_work_unit_id: WorkUnitId | None = None
    """The declaration of the ejercicio this figure was taken from when calculated; ``None`` when stated here."""

    def covers(self, *, source_modelo: str, filing_year: int, period_token: str) -> bool:
        """Report whether this statement names the given earlier filing."""
        return any(
            source.source_modelo == source_modelo
            and source.source_filing_year == filing_year
            and source.source_period == period_token
            for source in self.sources
        )


def operator_value_attestations(target: CalculationRevision | None) -> dict[str, OperatorAttestedValue]:
    """Return the figures the operator stated for earlier filings the product cannot hold.

    Only the target's operator layer is read: a value attestation is the
    operator's own statement, so a value a source tier merged into the
    revision's replay map can never stand for one. A revision with no layer, or
    a layer that attests nothing, yields none.

    Core types:
    :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
    """
    layer = None if target is None else target.operator_layer
    if layer is None:
        return {}
    return {
        binding_id: OperatorAttestedValue(
            binding_id=binding_id,
            value=layer.binding_overrides[binding_id],
            sources=attestation.sources,
            taken_from_work_unit_id=attestation.taken_from_work_unit_id,
        )
        for binding_id, attestation in layer.value_attestations.items()
    }


class OperatorStatementDrift(BaseModel):
    """A figure taken from another declaration of the ejercicio that this declaration now states differently.

    The target carries ``stated`` as it was when the target was calculated; the
    declaration it was taken from now states ``current_value`` for the same
    earlier filings. Calculating the target again takes the current figure.
    """

    model_config = STRICT_FROZEN_CONFIG

    stated: OperatorAttestedValue
    stated_on_period: str = Field(min_length=1)
    """The registry period token of the declaration the figure was taken from."""
    current_value: str = Field(min_length=1)
    """The figure that declaration states now."""


class StatedFigureGround(StrEnum):
    """Why the figure the filer stated for an earlier return stands in for that return."""

    SOURCE_ABSENT = "source_absent"
    """The application holds no work unit, filing record or observation of the earlier return."""

    SET_ASIDE_BY_MARKED_BOXES = "set_aside_by_marked_boxes"
    """Boxes the filer marked on this return set aside the earlier return the application may hold."""


class CrossPeriodDependencyEvidence(BaseModel):
    """Observed filing-state evidence for one dependency requirement.

    This model IS the clean-state verdict's evidence: a requirement whose
    evidence carries no blockers is reported :attr:`clean`, and a filing
    proceeds on that answer. Declaring the identities and provenance as bare
    strings therefore admitted evidence that could not exist -- an observation
    source outside the closed provenance taxonomy, filing-record and
    calculation-revision references that are not the canonical hex-64
    identities, an external-evidence kind naming no known evidence -- and the
    enclosing verdict still reported ``clean=True``, because nothing had put a
    blocker on it. Malformed evidence is not clean evidence; it is evidence
    that was never observed.

    Every identity and provenance field is now the canonical type its producer
    already holds, so a value the rest of the system could never have minted is
    refused at construction rather than laundered into a filing decision.
    """

    model_config = STRICT_FROZEN_CONFIG

    requirement: CrossPeriodDependencyRequirement
    observation_source_kind: ObservationSourceKind | None = None
    filing_record_id: FilingRecordId | None = None
    calculation_revision_id: CalculationRevisionId | None = None
    member_filing_record_ids: tuple[FilingRecordId, ...] = ()
    member_calculation_revision_ids: tuple[CalculationRevisionId, ...] = ()
    calculation_revision_state: CalculationRevisionState | None = None
    verification_status: VerificationCompletenessStatus | None = None
    aeat_accepted: bool | None = None
    external_evidence_kind: ExternalEvidenceKind | None = None
    observed_member_nifs: tuple[str, ...] = ()
    expected_member_nifs: tuple[str, ...] = ()
    missing_member_nifs: tuple[str, ...] = ()
    unexpected_member_nifs: tuple[str, ...] = ()
    blockers: tuple[CrossPeriodCleanStateBlocker, ...] = ()
    no_prior_obligation: NoPriorObligationProvenance | None = None
    """Typed marker that this dependency was scoped out as no-prior-obligation.

    When the requirement's period
    falls strictly before the taxpayer's recorded activity-start date, the
    dependency is suppressed (no prior obligation could have legally existed) and
    this facet records the activity-start date and provenance that justified it.
    A suppressed requirement carries no blockers and is :attr:`clean`, but the
    suppression is explicit and auditable here rather than a silent omission
    (``no-silent-under-declaration``). ``None`` for an in-scope dependency.
    """

    non_official_local_chain_advisory: bool = False
    """Non-blocking advisory: a same-year ``app_filing`` chain admitted, lacking only official AEAT evidence."""
    modelo_not_applicable_advisory: bool = False
    """Non-blocking advisory: a dependency on a modelo the taxpayer suffers but does not file (not-applicable)."""
    operator_hand_observation_advisory: bool = False
    """Non-blocking advisory: the source's figures are a return the operator recorded by hand.

    The hand record is the operator's attestation of that return, so it stands
    for the filing chain the application does not hold; it is never official
    evidence and is disclosed as an attested hand source.
    """
    zero_value_previous_filing_advisory: bool = False
    """Non-blocking advisory: an explicit zero previous-filing carry needed no source-filing proof.

    This is deliberately narrower than no-prior-obligation suppression: it applies
    only when the verification caller has proven that the target revision carries
    an operator-supplied zero for a whitelisted previous-filing binding whose
    positive value would be a taxpayer benefit. A nonzero carry still requires the
    prior filing evidence.
    """
    operator_stated_upstream: tuple[OperatorAttestedValue, ...] = ()
    """Non-blocking evidence: the dependency is clean on figures the operator stated for its source.

    One entry per origin binding of the requirement. No held filing proves the
    figure; it rests on the operator's word and is reported as such rather than as
    proof. :attr:`operator_stated_ground` says why no held return decides it.
    """
    operator_stated_ground: StatedFigureGround | None = None
    """Why the stated figures stand in for the source; set exactly when :attr:`operator_stated_upstream` is."""
    operator_attestation_conflict: tuple[OperatorAttestedValue, ...] = ()
    """Blocking evidence: the operator's recorded figure differs from the source that has since appeared.

    The dependency follows the source; the attestation is never preferred to it.
    """
    operator_statement_drift: tuple[OperatorStatementDrift, ...] = ()
    """Blocking evidence: a figure taken from another declaration of the ejercicio that it now states differently.

    The statement is about one earlier return, so the declaration carries a
    figure the filer has since corrected; calculating it again takes the current one.
    """
    attestation_admitted: bool = Field(default=False, exclude=True)
    """Whether the operator may state the figure of this unclean dependency's source.

    Set only on a blocked dependency whose every origin binding is a scalar carry
    the application holds no source of, so the statement is admitted for it.
    Derived from the repositories at evaluation, never stored.
    """

    modelo_202_instalment_not_owed: Modelo202InstalmentNotOwedProvenance | None = None
    """Clean evidence: an unfiled Modelo 202 instalment whose own verdict says none was owed.

    No filing of the instalment is held, and its verdict (Orden HFP/227/2017
    art. 1.3 below the LIS art. 40.3 threshold) says no ingreso resulted, so it
    contributes a proven 0.00 rather than an absent source. An instalment whose
    verdict is unknown, incomplete or owed never carries this.
    """

    m111_no_retenciones_no_obligation_advisory: bool = False
    """Non-blocking advisory: an M111 source period was explicitly attested as no-obligation.

    Modelo 111 instructions distinguish a negative return (subject payments made
    but no effective withholding) from a period with no subject payments at all.
    The latter must not be filed as an all-blank M111, so a cross-period
    dependency on that period can be scoped out only when the profile carries the
    explicit no-retenciones period token.
    """

    @field_validator("observation_source_kind", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_observation_source_kind(cls, value: object) -> object:
        """Lift a raw provenance token to the closed observation-source taxonomy.

        The strict model config does not coerce ``str`` -> ``StrEnum``, and the
        upstream filing-history readers hand the stored token through as text.
        An unknown token raises here rather than reaching a clean verdict as
        free-form provenance.
        """
        if isinstance(value, str) and not isinstance(value, ObservationSourceKind):
            return ObservationSourceKind(value)
        return value

    @field_validator("external_evidence_kind", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_external_evidence_kind(cls, value: object) -> object:
        """Lift a raw evidence token to the closed external-evidence catalogue."""
        if isinstance(value, str) and not isinstance(value, ExternalEvidenceKind):
            return ExternalEvidenceKind(value)
        return value

    @model_validator(mode="after")
    def _stated_figures_carry_their_ground(self) -> Self:
        if bool(self.operator_stated_upstream) != (self.operator_stated_ground is not None):
            raise ValueError("stated upstream figures and their ground must be given together")
        return self

    @property
    def operator_stated_upstream_advisory(self) -> bool:
        """True when this dependency is clean on the operator's stated figure for its source."""
        return bool(self.operator_stated_upstream)

    @property
    def clean(self) -> bool:
        """Report whether this dependency carries no blockers, no conflicting attestation and no stale statement."""
        return not self.blockers and not self.operator_attestation_conflict and not self.operator_statement_drift

    @property
    def suppressed_pre_activity(self) -> bool:
        """True when this dependency was scoped out as no-prior-obligation pre-activity.

        Scoped to the ``NO_PRIOR_OBLIGATION_PRE_ACTIVITY`` facet specifically: a
        dependency suppressed under the first-year Modelo 202 modalidad-cuota facet
        is NOT a pre-activity suppression and must not read as one (the two
        suppressions raise different advisories — see
        :attr:`suppressed_first_year_fractional`).
        """
        return (
            self.no_prior_obligation is not None
            and self.no_prior_obligation.facet_kind == NoPriorObligationProvenanceKind.NO_PRIOR_OBLIGATION_PRE_ACTIVITY
        )

    @property
    def suppressed_first_year_fractional(self) -> bool:
        """True when this dependency was scoped out as a first-year Modelo 202 modalidad-cuota.

        A first-year IS filer
        under modalidad cuota (LIS art. 40.2) has no Modelo 202 pago-fraccionado
        obligation, so the cross-period dependency demanding evidence of a prior
        Modelo 200/202 that never existed is scoped out under the
        ``NO_FRACTIONAL_PAYMENT_OBLIGATION_FIRST_YEAR`` facet.
        """
        return (
            self.no_prior_obligation is not None
            and self.no_prior_obligation.facet_kind
            == NoPriorObligationProvenanceKind.NO_FRACTIONAL_PAYMENT_OBLIGATION_FIRST_YEAR
        )

    @property
    def operator_declared_suppression_advisory(self) -> bool:
        """True when the PRE-ACTIVITY suppression rests on an operator-declared (uncorroborated) date.

        The verification caller raises a NON-BLOCKING advisory for this case
        (operator-declared now, censo-corroborated when the live censo surface
        is fixed). Scoped to the pre-activity facet only: the
        first-year Modelo 202 modalidad-cuota suppression carries its own distinct
        advisory (:attr:`suppressed_first_year_fractional`) and must not cross-fire
        this one.
        """
        return (
            self.suppressed_pre_activity
            and self.no_prior_obligation is not None
            and (self.no_prior_obligation.is_operator_declared)
        )


class CrossPeriodCleanStateVerdict(BaseModel):
    """Clean-state result for every cross-period dependency in a target snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    target_modelo: str = Field(min_length=1, max_length=16)
    target_filing_year: FilingYear
    target_period: Period
    dependencies: tuple[CrossPeriodDependencyEvidence, ...] = ()
    undecided_source_profile_fields: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    """Conditional source modelos whose applicability the profile leaves undecided, each with the
    canonical ``section.field`` profile addresses that decide it."""

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_matches_filing_year(self) -> Self:
        _require_period_year(
            self.target_period,
            self.target_filing_year,
            field_name="target_period",
        )
        return self

    @property
    def requires_clean_state(self) -> bool:
        """Report whether any dependency must reach a clean state."""
        return bool(self.dependencies)

    @property
    def clean(self) -> bool:
        """Report whether every dependency is clean."""
        return all(item.clean for item in self.dependencies)

    @property
    def blockers(self) -> tuple[CrossPeriodCleanStateBlocker, ...]:
        """Return the deduplicated blockers across every dependency."""
        return tuple(dict.fromkeys(blocker for item in self.dependencies for blocker in item.blockers))
