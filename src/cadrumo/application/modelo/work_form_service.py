"""Load one declaration's editor form, and say what a recalculation changed on it.

The form is a function of four reads: the canonical work review, the revision's
declared form layout, the operator layer recorded on the current calculation
head and the current edit admission. This module reads the first three from the
caller's pinned authority and repositories, takes the admission the caller
already holds, and hands everything to the form builder. It decides nothing the
builder does not.

The loader also reads the two facts the builder cannot: the last day of the
filing window, through the canonical deadline-window resolver and the
business-day shift the calendar applies, and when the AEAT tax data the
current calculation replays was imported, from that snapshot's own record.

Whether a value was entered by the filer is only ever claimed from the recorded
operator layer. A head calculated before operator layers existed, or a head the
calculation catalogue no longer resolves, gives an unknown layer -- never an
empty one -- so the form can say it cannot tell rather than guess.

The change query compares two forms of the same declaration, typically the one
shown before an apply and the one read after it, and lists every field whose
value or origin moved, so the filer sees what their change did to the rest of
the declaration.

See Also:
    :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`
        The stored calculation head carrying values, provenance and lifecycle facts.
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`
        The pinned registry snapshot supplying the selected modelo revision.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel

from ...core.aggregation import BindingSourceKind
from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import OutputLanguage
from ...core.filing_producer_key import FilingProducerKey
from ...core.identity.bucket import BucketId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import today_madrid
from ...domain.buckets.event import BucketEvent, BucketEventType, bucket_event_order_key
from ...domain.buckets.protocols import (
    BucketEventHistoryRepositoryProtocol,
    BucketEventKeyedReaderProtocol,
    BucketEventSelection,
)
from ...domain.calculations.registry.capture_scope import borrador_pdf_extraction_profile
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.form_context import resolve_form_context_field
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.iva_wallet_carry_targets import revision_offers_iva_wallet
from ...domain.calculations.registry.relations import relation_prefill_bindings_for_period
from ...domain.calculations.registry.schema_form_layouts import FormContextFieldBlock, FormLayoutDefinition
from ...domain.deadlines.effective_close import resolve_effective_filing_deadline
from ...domain.iva.refund_eligibility import RedemeEnrolmentState, redeme_enrolment_state
from ...domain.modelos.calculation_revision import (
    FILED_REVISION_STATES,
    SEALED_REVISION_STATES,
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
)
from ...domain.modelos.calculation_revision_operator_layer import CalculationOperatorLayer
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.protocols import (
    CalculationRevisionCatalogueRepositoryProtocol,
    VerificationReportCatalogueRepositoryProtocol,
)
from ...domain.modelos.verification_report import ModeloVerificationFinding
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ...domain.user_profile.errors import ProfileSchemaValidationError
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from ..aggregation.renta_imputation import revision_reads_imputation_criterion
from ..aggregation.source_mesh import CalculationSourceContext, CalculationSourceDiagnostic
from ..bucket_event_pages import keyed_bucket_event_reader
from ..filing.export_producer_m303 import (
    M303_LEXICAL_PRODUCER_KEYS,
    M303FilingLexicals,
    M303ProfileLexicals,
    m303_context_producer_values,
    m303_evidence_lexicals,
    m303_filing_lexicals,
)
from ..user_profile.profile_read_ports import ProfileReadPorts
from ..user_profile.projections import declared_redeme_enrolment, profile_path_values_for_bucket
from .calculation_note_gate import (
    NO_SOURCE_DISAGREEMENT_RESOLUTIONS,
    SourceDisagreementResolutions,
    calculation_filed_before_grade_cap,
    calculation_screen_outdated,
)
from .calculation_notes import CALCULATION_NOTES, read_element_names
from .caller_context import caller_context_of
from .credit_resolution import load_credit_resolutions
from .credit_resolution_repository import CreditResolutionReader
from .edit_models import ModeloEditAdmissionResultV1, ModeloEditAdmittedV1
from .export_accounts import resolve_m303_filing_facts_from_arrivals
from .export_cited_values import EXPORT_CITED_VALUES_DIGEST_KEY, ExportCitedValuesReader
from .export_ports import M303ArrivalPorts
from .profile_binding import resolve_profile_sourced_bindings
from .profile_drift_gate import filed_profile_superseded_findings
from .profile_export_binding import resolve_m303_profile_lexicals, resolve_profile_identity_producer_values
from .projection_declaration import modelo_projection_available
from .registry_input_refusals import registry_integrity_verdict
from .sealed_source_drift import SealedSourceReads, sealed_source_drift_findings
from .taxation_comparison import revision_compares_taxation
from .verification_report_facts import verification_sources_digest
from .work_addressing import law_selected_revision_for_work_target
from .work_form import build_modelo_work_form, summarize_modelo_work_form
from .work_form_declaration_facts import ModeloFormDeadline, ModeloFormExport, ModeloFormExportMatch
from .work_form_facts import ModeloWorkFormSummary
from .work_form_field_vocabulary import (
    ModeloFormAddressV1,
    ModeloFormOrigin,
    ModeloFormScalar,
    ModeloFormText,
    address_key,
)
from .work_form_journey import ModeloFormJourney, form_journey
from .work_form_models import (
    ModeloFormField,
    ModeloWorkForm,
)
from .work_review import ModeloWorkReview, build_modelo_work_review

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..calculations.observations_repository import CalculationObservationRepositoryProtocol
    from ..live.borrador_100 import Borrador100SnapshotRepository


class ModeloWorkFormLoadV1(BaseModel):
    """One declaration's form with how far its filing has got."""

    model_config = STRICT_FROZEN_CONFIG

    form: ModeloWorkForm
    verified: bool
    filed: bool
    #: Where the declaration stands on the filing journey, decided once for every frontend.
    journey: ModeloFormJourney


def modelo_work_form_load(form: ModeloWorkForm, *, verified: bool, filed: bool) -> ModeloWorkFormLoadV1:
    """One declaration's form with its lifecycle facts and the journey they place it on."""
    return ModeloWorkFormLoadV1(
        form=form, verified=verified, filed=filed, journey=form_journey(form, verified=verified, filed=filed)
    )


class ModeloFormValueChangeV1(BaseModel):
    """One field whose value or origin differs between two reads of a form."""

    model_config = STRICT_FROZEN_CONFIG

    address: ModeloFormAddressV1
    box: str | None
    label: ModeloFormText
    before: ModeloFormScalar
    after: ModeloFormScalar
    before_origin: ModeloFormOrigin | None
    after_origin: ModeloFormOrigin | None


def _head(
    calculation_revision_id: str | None,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    *,
    operation: PinnedAuthorityOperation,
    calculation_catalogue: CalculationRevisionCatalogue | None = None,
) -> tuple[bool, CalculationRevision | None]:
    """Return whether the head resolved, and the head; no calculation resolves to ``None``."""
    if calculation_revision_id is None:
        return True, None
    catalogue = (
        calculation_catalogue if calculation_catalogue is not None else calculation_repository.load(operation=operation)
    )
    head = catalogue.get(calculation_revision_id)
    return head is not None, head


def modelo_form_snapshot(
    operation: PinnedAuthorityOperation,
    modelo: ModeloCode,
    filing_year: int,
    period: Period,
    revision_id: str | None = None,
) -> RegistrySnapshot:
    """The snapshot a declaration is read through, at the grade its revision declares.

    The law selects the revision for the filing context; ``revision_id``, the
    one the declaration was worked under, is only asserted against that
    selection, never used to choose it, and a reader with no stored revision
    reads the law's selection as it is. Asking every revision for filing grade
    would refuse an applicability-only one the filer can still open and
    inspect, so every reader of a declaration asks for what the revision
    actually claims, as the work review does; the filing gates ask for filing
    grade where they apply.
    """
    law_selected_revision_for_work_target(
        modelo=str(modelo), filing_year=filing_year, period=period, stored_revision_id=revision_id, operation=operation
    )
    grade = operation.reachable_authority_grade(str(modelo), filing_year=filing_year, period=period.registry_token)
    return operation.snapshot(str(modelo), filing_year=filing_year, period=period.registry_token, grade=grade)


def modelo_form_deadline(
    operation: PinnedAuthorityOperation,
    modelo: ModeloCode,
    period: Period,
    *,
    reference_on: date,
) -> ModeloFormDeadline | None:
    """The last day of the declaration's voluntary filing window, or ``None`` when none is declared.

    The window comes from the canonical resolver the calendar and the
    extemporaneity notice use; it stores the nominal statutory date, which the
    business-day shift moves past weekends and national inhábiles at read
    time. A holiday calendar that cannot be read leaves the nominal date
    standing and the coverage says so, so it is not shown as a final date.

    Raises:
        RegistryError: The registry could not be read, so the deadline is
            unknown rather than absent.
        DeadlineValidationError: More than one window matches the declaration.
    """
    deadline = resolve_effective_filing_deadline(str(modelo), period.filing_year, period, operation=operation)
    if deadline is None:
        return None
    posture = deadline.posture_on(reference_on)
    days_remaining = posture.days_remaining
    days_overdue = posture.days_overdue
    if days_remaining is None and days_overdue is None:
        # The window's close is unknown and its nominal close has passed, so
        # neither posture can be stated.
        return None
    return ModeloFormDeadline(
        closes_on=deadline.closes_on,
        nominal_closes_on=deadline.nominal_closes_on,
        holiday_coverage=deadline.holiday_coverage,
        reference_on=reference_on,
        days_remaining=days_remaining,
        days_overdue=days_overdue,
    )


def _known_profile_truths(
    snapshot: RegistrySnapshot, bucket_id: BucketId, *, operation: PinnedAuthorityOperation
) -> Mapping[BindingId, bool]:
    """The yes-or-no facts the filer's stored profile states, which decide the guards a calculation branches on.

    Only a revision with an input the filer types has a refusal to predict, so
    any other revision reads nothing. A profile that cannot be read states no
    fact: the form then claims no refusal that depends on one.
    """
    if not any(binding.source is BindingSourceKind.MANUAL_INPUT for binding in snapshot.revision.bindings):
        return dict[BindingId, bool]()
    try:
        resolution = resolve_profile_sourced_bindings(snapshot, bucket_id=str(bucket_id), operation=operation)
    except RegistryValidationError:
        return dict[BindingId, bool]()
    return dict(resolution.boolean_binding_values)


def _redeme_enrolment(bucket_id: BucketId, *, operation: PinnedAuthorityOperation) -> RedemeEnrolmentState:
    """The filer's stated inscription in the Registro de devolución mensual.

    A profile that cannot be read, or one that has not answered, stays
    unstated: the form then offers only the disposition that is lawful whatever
    the answer, and says which fact the refund needs.
    """
    return redeme_enrolment_state(
        declared_redeme_enrolment(profile_path_values_for_bucket(str(bucket_id), operation=operation))
    )


def _aeat_data_imported_at(
    snapshot_id: str | None, borrador_snapshots: Borrador100SnapshotRepository | None
) -> datetime | None:
    """When the AEAT tax data the calculation replays was imported, if its record can be read here."""
    if snapshot_id is None or borrador_snapshots is None or not borrador_snapshots.exists(snapshot_id):
        return None
    return borrador_snapshots.load(snapshot_id).captured_at


def _current_profile_context_allowed(
    layout: FormLayoutDefinition | None,
    snapshot: RegistrySnapshot,
    lifecycle_state: CalculationRevisionState | None,
) -> bool:
    """Current profile facts cannot attest a historical or unusable form."""
    return (
        layout is not None
        and layout.revision_id == snapshot.revision.id
        and lifecycle_state not in FILED_REVISION_STATES
        and lifecycle_state is not CalculationRevisionState.DESCARTADO
    )


def _profile_context_values(
    layout: FormLayoutDefinition | None,
    snapshot: RegistrySnapshot,
    revision: CalculationRevision | None,
    lifecycle_state: CalculationRevisionState | None,
    *,
    bucket_id: BucketId,
    operation: PinnedAuthorityOperation,
    m303_arrivals: M303ArrivalPorts | None,
    work_unit: WorkUnit | None,
) -> Mapping[FilingProducerKey, ModeloFormScalar]:
    """Resolve the producer context a layout declares, as the export resolves it.

    Current identity and enrolment facts come from the profile and only for an
    open form; the filing answers saved on the revision come from the revision,
    whatever its state. Nothing else is read.
    """
    if layout is None or layout.revision_id != snapshot.revision.id:
        return dict[FilingProducerKey, ModeloFormScalar]()
    producers = {
        producer
        for block in _context_field_blocks(layout)
        if (producer := resolve_form_context_field(snapshot.revision, block, authority=operation).producer_key)
        is not None
    }
    if not producers:
        return dict[FilingProducerKey, ModeloFormScalar]()
    current = _current_profile_context_allowed(layout, snapshot, lifecycle_state)
    values: dict[FilingProducerKey, ModeloFormScalar] = {}
    if current:
        values.update(_profile_identity_values(bucket_id=bucket_id, operation=operation))
    if producers & M303_LEXICAL_PRODUCER_KEYS:
        values.update(
            _m303_context_values(
                snapshot,
                revision,
                bucket_id=bucket_id,
                operation=operation,
                read_profile=current,
                arrivals=m303_arrivals,
                work_unit=work_unit,
            )
        )
    return values


def _profile_identity_values(
    *, bucket_id: BucketId, operation: PinnedAuthorityOperation
) -> Mapping[FilingProducerKey, ModeloFormScalar]:
    try:
        return resolve_profile_identity_producer_values(bucket_id=str(bucket_id), operation=operation)
    except ProfileSchemaValidationError:
        # A stored name past a producer's bound cannot be shaped into header
        # context. The form still opens and the header states no identity; the
        # export path is what refuses it and names the profile field to shorten.
        return dict[FilingProducerKey, ModeloFormScalar]()


def _m303_filing_lexicals(
    snapshot: RegistrySnapshot,
    revision: CalculationRevision | None,
    *,
    bucket_id: BucketId,
    operation: PinnedAuthorityOperation,
    arrivals: M303ArrivalPorts | None,
    work_unit: WorkUnit | None,
) -> M303FilingLexicals:
    """The filer's saved answers, folded with the ledger and register arrivals when the export can fold them."""
    if revision is None or revision.filing_instance_evidence is None:
        return M303FilingLexicals()
    evidence = revision.filing_instance_evidence
    filing = m303_evidence_lexicals(evidence.m303, authority=operation)
    period = snapshot.filing_period
    if arrivals is None or period is None or work_unit is None:
        return filing
    with contextlib.suppress(CadrumoError):
        return m303_filing_lexicals(
            resolve_m303_filing_facts_from_arrivals(
                bucket_id=str(bucket_id),
                period=period,
                evidence=evidence,
                arrivals=arrivals,
                revision=revision,
                work_unit=work_unit,
                operation=operation,
            ),
            authority=operation,
        )
    return filing


def _m303_context_values(
    snapshot: RegistrySnapshot,
    revision: CalculationRevision | None,
    *,
    bucket_id: BucketId,
    operation: PinnedAuthorityOperation,
    read_profile: bool,
    arrivals: M303ArrivalPorts | None,
    work_unit: WorkUnit | None,
) -> Mapping[FilingProducerKey, ModeloFormScalar]:
    """The Modelo 303 identification answers, through the export's own lexical projection.

    The saved filing evidence supplies the filer's answers for this filing and
    the profile the enrolments. With the arrival repositories the ledger and
    register facts are folded in by the function the export folds them with;
    without them, or when that fold refuses, those answers stay unknown and
    export is what refuses and says why.
    """
    profile = (
        resolve_m303_profile_lexicals(bucket_id=str(bucket_id), operation=operation, period=snapshot.filing_period)
        if read_profile
        else M303ProfileLexicals()
    )
    filing = _m303_filing_lexicals(
        snapshot, revision, bucket_id=bucket_id, operation=operation, arrivals=arrivals, work_unit=work_unit
    )
    values: dict[FilingProducerKey, ModeloFormScalar] = {}
    for key, value in m303_context_producer_values(profile, filing, authority=operation).items():
        if value is not None and not isinstance(value, str):
            raise RegistryValidationError(
                "form context producer value is not a supported scalar",
                precondition_verdict=registry_integrity_verdict("form_context_producer_value"),
            )
        values[key] = value
    return values


def _needed_profile_bindings(
    layout: FormLayoutDefinition,
    snapshot: RegistrySnapshot,
    revision: CalculationRevision | None,
    *,
    operation: PinnedAuthorityOperation,
) -> set[BindingId]:
    """Profile-sourced bindings the layout's context fields read that the revision has no saved answer for."""
    profiles = {binding.id for binding in snapshot.revision.bindings if binding.source is BindingSourceKind.PROFILE}
    needed: set[BindingId] = set()
    for block in _context_field_blocks(layout):
        binding = resolve_form_context_field(snapshot.revision, block, authority=operation).binding
        if binding is None or binding not in profiles:
            continue
        if revision is None or binding not in revision.binding_overrides:
            needed.add(binding)
    return needed


def _context_field_blocks(layout: FormLayoutDefinition) -> Iterator[FormContextFieldBlock]:
    """The layout's context field blocks in page, section and block order."""
    for page in layout.pages:
        for section in page.sections:
            for block in section.blocks:
                if isinstance(block, FormContextFieldBlock):
                    yield block


def _profile_binding_context_values(
    layout: FormLayoutDefinition | None,
    snapshot: RegistrySnapshot,
    revision: CalculationRevision | None,
    lifecycle_state: CalculationRevisionState | None,
    *,
    bucket_id: BucketId,
    operation: PinnedAuthorityOperation,
) -> Mapping[BindingId, ModeloFormScalar]:
    """Resolve only declared profile binding context that has no saved answer."""
    if layout is None or not _current_profile_context_allowed(layout, snapshot, lifecycle_state):
        return dict[BindingId, ModeloFormScalar]()
    needed = _needed_profile_bindings(layout, snapshot, revision, operation=operation)
    if not needed:
        return dict[BindingId, ModeloFormScalar]()
    try:
        resolution = resolve_profile_sourced_bindings(snapshot, bucket_id=str(bucket_id), operation=operation)
    except RegistryValidationError:
        return dict[BindingId, ModeloFormScalar]()
    values: dict[BindingId, ModeloFormScalar] = {
        **resolution.binding_values,
        **resolution.enum_binding_values,
        **resolution.date_binding_values,
        **resolution.boolean_binding_values,
    }
    return {binding_id: value for binding_id, value in values.items() if binding_id in needed}


@dataclass(frozen=True, slots=True)
class ModeloWorkFormSummaryLoad:
    """One declaration's classified form with how far its filing has got, as the form load states them."""

    summary: ModeloWorkFormSummary
    verified: bool
    filed: bool
    #: Where the declaration stands on the filing journey, decided by the same function as the form load's.
    journey: ModeloFormJourney


@dataclass(frozen=True, slots=True)
class _FormReads:
    """What one declaration's form is classified from, read once from the profile and the pinned authority."""

    review: ModeloWorkReview
    work_unit: WorkUnit | None
    snapshot: RegistrySnapshot
    layout: FormLayoutDefinition | None
    head: CalculationRevision | None
    layer: CalculationOperatorLayer | None
    borrador_snapshot_id: str | None
    resolutions: SourceDisagreementResolutions
    deadline: ModeloFormDeadline | None
    known_truths: Mapping[BindingId, bool]
    redeme: RedemeEnrolmentState
    element_names: Mapping[str, str]
    screen_outdated: bool
    filed_before_grade_cap: CasillaId | None
    sealed_findings: tuple[ModeloVerificationFinding, ...]
    last_export: ModeloFormExport | None
    verification_out_of_date: bool
    sources_arrived: bool

    @property
    def entered_casilla_ids(self) -> frozenset[CasillaId] | None:
        """The casillas the operator layer records the filer entering; ``None`` when it records none."""
        return None if self.layer is None else frozenset(self.layer.casilla_ids())

    @property
    def overridden_binding_ids(self) -> frozenset[BindingId] | None:
        """The bindings the operator layer records the filer overriding; ``None`` when it records none."""
        return None if self.layer is None else frozenset(self.layer.binding_overrides)

    @property
    def calculation_diagnostics(self) -> tuple[CalculationSourceDiagnostic, ...] | None:
        """The diagnostics the latest calculation raised, when this session ran it."""
        review = self.review
        return CALCULATION_NOTES.diagnostics_for(review.work_unit_id, review.calculation_revision_id)

    @property
    def verified(self) -> bool:
        """Whether the current calculation is verified."""
        return self.review.lifecycle_state in SEALED_REVISION_STATES

    @property
    def filed(self) -> bool:
        """Whether the current calculation is recorded as filed."""
        return self.review.lifecycle_state in FILED_REVISION_STATES


def _read_form(
    bucket_id: BucketId,
    modelo: ModeloCode,
    filing_year: int,
    period: Period,
    *,
    operation: PinnedAuthorityOperation,
    repositories: tuple[
        WorkUnitCatalogueRepositoryProtocol,
        CalculationRevisionCatalogueRepositoryProtocol,
        VerificationReportCatalogueRepositoryProtocol,
    ],
    calculation_catalogue: CalculationRevisionCatalogue | None,
    work_catalogue: WorkUnitCatalogue | None,
    reference_on: date | None,
    bucket_events: BucketEventHistoryRepositoryProtocol | None,
    export_cited_values: ExportCitedValuesReader | None,
    activity_assets: ActivityAssetHistoryRepository | None,
    credit_resolutions: CreditResolutionReader | None,
    transactions: TransactionCatalogueRepositoryProtocol | None,
    observations: CalculationObservationRepositoryProtocol | None,
    sealed_sources: SealedSourceReads | None,
) -> _FormReads:
    """Read the review, layout, operator layer and every fact the form classifies its boxes with."""
    work_unit_repository, calculation_repository, verification_repository = repositories
    work_units = work_catalogue if work_catalogue is not None else work_unit_repository.load()
    resolutions = (
        NO_SOURCE_DISAGREEMENT_RESOLUTIONS
        if credit_resolutions is None
        else load_credit_resolutions(
            credit_resolutions,
            modelo=str(modelo),
            filing_year=filing_year,
            period=period.registry_token,
        ).resolutions
    )
    review = build_modelo_work_review(
        bucket_id,
        modelo,
        filing_year,
        period,
        operation=operation,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        verification_repository=verification_repository,
        calculation_catalogue=calculation_catalogue,
        work_catalogue=work_units,
        resolutions=resolutions,
    )
    work_unit = work_units.get(review.work_unit_id)
    snapshot = modelo_form_snapshot(operation, modelo, filing_year, period, review.registry_revision_id)
    resolved, head = _head(
        review.calculation_revision_id,
        calculation_repository,
        operation=operation,
        calculation_catalogue=calculation_catalogue,
    )
    caller = caller_context_of(head)
    return _FormReads(
        review=review,
        work_unit=work_unit,
        snapshot=snapshot,
        layout=operation.snapshot_form_layout(snapshot),
        head=head,
        layer=caller.operator_layer if resolved else None,
        borrador_snapshot_id=caller.borrador_snapshot_id,
        resolutions=resolutions,
        deadline=modelo_form_deadline(
            operation, modelo, period, reference_on=reference_on if reference_on is not None else today_madrid()
        ),
        known_truths=_known_profile_truths(snapshot, bucket_id, operation=operation),
        redeme=_redeme_enrolment(bucket_id, operation=operation),
        element_names=read_element_names(activity_assets),
        screen_outdated=head is not None
        and calculation_screen_outdated(
            head, modelo=str(modelo), filing_year=filing_year, period=period, operation=operation
        ),
        filed_before_grade_cap=None
        if head is None
        else calculation_filed_before_grade_cap(
            head, modelo=str(modelo), filing_year=filing_year, period=period, operation=operation
        ),
        sealed_findings=_sealed_findings(head, work_unit, sealed_sources, operation=operation),
        last_export=_last_export(bucket_events, bucket_id, str(modelo), review.work_unit_id, head, export_cited_values),
        verification_out_of_date=_verification_out_of_date(review, head, transactions, operation=operation),
        sources_arrived=_calculation_sources_arrived(
            head, snapshot, review, bucket_id=bucket_id, observations=observations, operation=operation
        ),
    )


def load_modelo_work_form(
    bucket_id: BucketId,
    modelo: ModeloCode,
    filing_year: int,
    period: Period,
    *,
    operation: PinnedAuthorityOperation,
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    verification_repository: VerificationReportCatalogueRepositoryProtocol,
    calculation_catalogue: CalculationRevisionCatalogue | None = None,
    work_catalogue: WorkUnitCatalogue | None = None,
    admission: ModeloEditAdmissionResultV1 | None,
    language: OutputLanguage,
    borrador_snapshots: Borrador100SnapshotRepository | None = None,
    reference_on: date | None = None,
    bucket_events: BucketEventHistoryRepositoryProtocol | None = None,
    export_cited_values: ExportCitedValuesReader | None = None,
    activity_assets: ActivityAssetHistoryRepository | None = None,
    credit_resolutions: CreditResolutionReader | None = None,
    transactions: TransactionCatalogueRepositoryProtocol | None = None,
    m303_arrivals: M303ArrivalPorts | None = None,
    observations: CalculationObservationRepositoryProtocol | None = None,
    sealed_sources: SealedSourceReads | None = None,
) -> ModeloWorkFormLoadV1:
    """Read one declaration's review, layout and operator layer and build its form.

    ``admission`` is the edit admission the caller holds for this declaration,
    or ``None`` when none was sought; a refused admission, or one for another
    work unit, offers nothing for editing.

    ``calculation_catalogue`` may carry the caller's freshly validated read
    from this same synchronous form assembly. The review and operator layer
    then use that one read; standalone callers retain their repository reads.
    ``work_catalogue`` is likewise the work-unit catalogue the caller read for
    this assembly; without it the form reads the catalogue once itself.

    ``borrador_snapshots`` is the profile's AEAT draft store, read only for
    when the replayed draft was imported; without it the form still says the
    draft feeds the declaration, with no import time. ``reference_on`` is the
    day the days left are counted from, today in Madrid by default.
    ``bucket_events`` is the profile's event history, read only for the latest
    file exported for this declaration; without it the form states no export.
    ``export_cited_values`` resolves the values that file would cite now; without
    it nothing says the file still matches, so it is stated as not current.
    ``credit_resolutions`` is the profile's store of accepted source
    disagreements; without it none is honoured, so every disagreement holds
    filing, and one that cannot be read is held the same way.
    ``transactions`` is the profile's ledger, read only to tell whether the
    movements the last check read have changed since; without it the form
    never says the check is out of date.

    ``m303_arrivals`` are the ledger and register repositories a Modelo 303's period
    facts are folded from, as its export folds them; without them those facts stay unknown.
    ``observations`` is the profile's store of filed returns, read only to tell
    whether an earlier return the calculation found nothing of is held now;
    without it the form never says so.
    ``sealed_sources`` are the stores a verified or filed declaration's movements
    and invoices are compared with; without them the form never says they changed.
    """
    reads = _read_form(
        bucket_id,
        modelo,
        filing_year,
        period,
        operation=operation,
        repositories=(work_unit_repository, calculation_repository, verification_repository),
        calculation_catalogue=calculation_catalogue,
        work_catalogue=work_catalogue,
        reference_on=reference_on,
        bucket_events=bucket_events,
        export_cited_values=export_cited_values,
        activity_assets=activity_assets,
        credit_resolutions=credit_resolutions,
        transactions=transactions,
        observations=observations,
        sealed_sources=sealed_sources,
    )
    review, snapshot, layout, head = reads.review, reads.snapshot, reads.layout, reads.head
    surface = (
        admission.baseline.permitted_surface
        if isinstance(admission, ModeloEditAdmittedV1) and admission.baseline.work_unit_id == review.work_unit_id
        else None
    )
    form = build_modelo_work_form(
        review=review,
        snapshot=snapshot,
        layout=layout,
        revision=head,
        permitted_surface=surface,
        entered_casilla_ids=reads.entered_casilla_ids,
        overridden_binding_ids=reads.overridden_binding_ids,
        language=language,
        deadline=reads.deadline,
        aeat_data_imported_at=_aeat_data_imported_at(reads.borrador_snapshot_id, borrador_snapshots),
        calculation_diagnostics=reads.calculation_diagnostics,
        element_names=reads.element_names,
        known_truths=reads.known_truths,
        redeme=reads.redeme,
        producer_values=_profile_context_values(
            layout,
            snapshot,
            head,
            review.lifecycle_state,
            bucket_id=bucket_id,
            operation=operation,
            m303_arrivals=m303_arrivals,
            work_unit=reads.work_unit,
        ),
        profile_binding_values=_profile_binding_context_values(
            layout, snapshot, head, review.lifecycle_state, bucket_id=bucket_id, operation=operation
        ),
        resolutions=reads.resolutions,
        calculation_screen_outdated=reads.screen_outdated,
        calculation_filed_before_grade_cap=reads.filed_before_grade_cap,
        sealed_findings=reads.sealed_findings,
        last_export=reads.last_export,
        verification_out_of_date=reads.verification_out_of_date,
        calculation_sources_arrived=reads.sources_arrived,
        authority=operation,
    )
    form = form.model_copy(
        update={
            "projectable": modelo_projection_available(
                modelo=str(modelo),
                period=period,
                filing_year=filing_year,
                registry_revision_id=review.registry_revision_id,
                operation=operation,
            ),
            "asks_imputation_election": revision_reads_imputation_criterion(snapshot.revision),
            "compares_taxation": revision_compares_taxation(snapshot),
            "compares_borrador": borrador_pdf_extraction_profile(snapshot) is not None,
            "offers_iva_wallet": revision_offers_iva_wallet(
                modelo_id=snapshot.modelo.id, revision=snapshot.revision, authority=operation
            ),
        }
    )
    return modelo_work_form_load(form, verified=reads.verified, filed=reads.filed)


def load_modelo_work_form_summary(
    bucket_id: BucketId,
    modelo: ModeloCode,
    filing_year: int,
    period: Period,
    *,
    operation: PinnedAuthorityOperation,
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    verification_repository: VerificationReportCatalogueRepositoryProtocol,
    calculation_catalogue: CalculationRevisionCatalogue | None = None,
    work_catalogue: WorkUnitCatalogue | None = None,
    language: OutputLanguage,
    reference_on: date | None = None,
    bucket_events: BucketEventHistoryRepositoryProtocol | None = None,
    export_cited_values: ExportCitedValuesReader | None = None,
    activity_assets: ActivityAssetHistoryRepository | None = None,
    credit_resolutions: CreditResolutionReader | None = None,
    transactions: TransactionCatalogueRepositoryProtocol | None = None,
    observations: CalculationObservationRepositoryProtocol | None = None,
    sealed_sources: SealedSourceReads | None = None,
) -> ModeloWorkFormSummaryLoad:
    """Read one declaration as :func:`load_modelo_work_form` reads it and classify its form, presenting no field.

    The summary is the one the form load presents, so every filing fact either
    states is the same; the arguments mean what they mean there. What only the
    presented form shows -- the AEAT draft's import time, the identification
    context and the offered comparisons -- is not read.
    """
    reads = _read_form(
        bucket_id,
        modelo,
        filing_year,
        period,
        operation=operation,
        repositories=(work_unit_repository, calculation_repository, verification_repository),
        calculation_catalogue=calculation_catalogue,
        work_catalogue=work_catalogue,
        reference_on=reference_on,
        bucket_events=bucket_events,
        export_cited_values=export_cited_values,
        activity_assets=activity_assets,
        credit_resolutions=credit_resolutions,
        transactions=transactions,
        observations=observations,
        sealed_sources=sealed_sources,
    )
    summary = summarize_modelo_work_form(
        review=reads.review,
        snapshot=reads.snapshot,
        layout=reads.layout,
        revision=reads.head,
        entered_casilla_ids=reads.entered_casilla_ids,
        overridden_binding_ids=reads.overridden_binding_ids,
        language=language,
        deadline=reads.deadline,
        calculation_diagnostics=reads.calculation_diagnostics,
        element_names=reads.element_names,
        known_truths=reads.known_truths,
        redeme=reads.redeme,
        resolutions=reads.resolutions,
        calculation_screen_outdated=reads.screen_outdated,
        calculation_filed_before_grade_cap=reads.filed_before_grade_cap,
        sealed_findings=reads.sealed_findings,
        last_export=reads.last_export,
        verification_out_of_date=reads.verification_out_of_date,
        calculation_sources_arrived=reads.sources_arrived,
        authority=operation,
    )
    verified, filed = reads.verified, reads.filed
    return ModeloWorkFormSummaryLoad(
        summary=summary,
        verified=verified,
        filed=filed,
        journey=form_journey(summary, verified=verified, filed=filed),
    )


def _sealed_findings(
    head: CalculationRevision | None,
    work_unit: WorkUnit | None,
    sealed_sources: SealedSourceReads | None,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloVerificationFinding, ...]:
    """What has changed under a verified or filed declaration since it was sealed."""
    if head is None or head.state not in SEALED_REVISION_STATES or work_unit is None:
        return ()
    return (
        *filed_profile_superseded_findings(head, work_unit, operation=operation),
        *(
            ()
            if sealed_sources is None
            else sealed_source_drift_findings(head, work_unit, reads=sealed_sources, operation=operation)
        ),
    )


def _verification_out_of_date(
    review: ModeloWorkReview,
    head: CalculationRevision | None,
    transactions: TransactionCatalogueRepositoryProtocol | None,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether the movements or the calculation the last check read have changed since it read them.

    Checking a sealed calculation again returns its report unchanged, so for one
    the check is never the next step: what changed under it is a sealed finding,
    answered by calculating again or by an amendment.
    """
    recorded = review.verification_sources_digest
    if recorded is None or head is None or transactions is None or head.state in SEALED_REVISION_STATES:
        return False
    read = transactions.load_by_ids(head.source_transaction_ids, operation=operation)
    return verification_sources_digest(head, read) != recorded


@dataclass(frozen=True, slots=True)
class _SessionProfilePathValues:
    """The session's path-keyed profile projection, which scopes the periods a relation reads."""

    operation: PinnedAuthorityOperation

    def load_path_values(self, *, bucket_id: str) -> Mapping[str, str] | None:
        """Return the profile's path values, or ``None`` when the bucket has no profile."""
        return profile_path_values_for_bucket(bucket_id, operation=self.operation)


def _calculation_sources_arrived(
    head: CalculationRevision | None,
    snapshot: RegistrySnapshot,
    review: ModeloWorkReview,
    *,
    bucket_id: BucketId,
    observations: CalculationObservationRepositoryProtocol | None,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether a relation the calculation found no value for resolves now, so working it out again would read it.

    A relation the calculation resolved keeps its value among the revision's
    bindings, so only one absent there counts, and only when the relation
    resolver, reading the store as a calculation does, resolves it now: a
    source still missing stays missing and the form asks what it asked
    before. A declaration recorded as filed is a record, not a calculation to
    work out again.
    """
    if head is None or observations is None or head.state in FILED_REVISION_STATES:
        return False
    held = head.binding_overrides.keys() | head.relation_overrides.keys()
    lacked = {
        binding.id
        for binding, _ in relation_prefill_bindings_for_period(snapshot.revision, period=snapshot.period)
        if binding.id not in held
    }
    if not lacked:
        return False
    from ..calculations.relation_prefill import RelationPrefillSourceResolver

    resolution = RelationPrefillSourceResolver(
        repository=observations,
        profile_read_ports=ProfileReadPorts(path_values=_SessionProfilePathValues(operation=operation)),
        operation=operation,
        registry_snapshot=snapshot,
    ).resolve(
        validate_governed_model(
            CalculationSourceContext(
                bucket_id=bucket_id,
                work_unit_id=review.work_unit_id,
                modelo=str(review.modelo),
                filing_year=review.filing_year,
                period=review.period,
                revision=snapshot.revision,
                operation=operation,
            ),
            authority=operation,
        )
    )
    return not lacked.isdisjoint(resolution.relation_values)


_EXPORT_EVENT_PAGE: Final = 64


def _latest_export_event(
    history: BucketEventKeyedReaderProtocol, bucket_id: BucketId, modelo: str, work_unit_id: str
) -> BucketEvent | None:
    """The latest recorded export of one declaration, read from the events that name its modelo.

    An export event is anchored on the calculation it exported and names its
    modelo and declaration, so only that modelo's events are read. Latest is
    by occurrence, which the store's record order need not follow, so every
    export of the declaration is compared rather than the first served.
    """

    def keep(event: BucketEvent) -> bool:
        return (
            event.bucket_id == bucket_id
            and event.event_type is BucketEventType.MODELO_EXPORTED
            and event.payload.get("work_unit_id") == work_unit_id
            and bool(event.payload.get("calculation_revision_id"))
        )

    latest: BucketEvent | None = None
    selection = BucketEventSelection(modelos=frozenset({modelo}))
    before: int | None = None
    while True:
        page = history.page_events(selection=selection, keep=keep, before=before, limit=_EXPORT_EVENT_PAGE)
        for event in page.events:
            if latest is None or bucket_event_order_key(event) > bucket_event_order_key(latest):
                latest = event
        if page.next_before is None:
            return latest
        before = page.next_before


def _last_export(
    bucket_events: BucketEventHistoryRepositoryProtocol | None,
    bucket_id: BucketId,
    modelo: str,
    work_unit_id: str,
    head: CalculationRevision | None,
    export_cited_values: ExportCitedValuesReader | None,
) -> ModeloFormExport | None:
    """The latest export of this declaration, from its durable event, whatever calculation it was made from.

    A file is current exactly when every value it cites, the taxpayer's identity
    included, is what the declaration's current calculation and profile would
    cite now: the digest the export recorded equals the one resolved now. Which
    calculation the file was made from does not decide it, so a recalculation
    that states every cited value again leaves the file current and an identity
    edit makes it stale. With no current calculation left, the file is from an
    earlier one. An event without a digest, made before exports recorded one,
    or values that cannot be resolved now, leave nothing to compare: whether the
    file matches is unknown, which is neither current nor stale.
    """
    if bucket_events is None:
        return None
    latest = _latest_export_event(keyed_bucket_event_reader(bucket_events), bucket_id, modelo, work_unit_id)
    if latest is None:
        return None
    match = _export_match(latest.payload, latest.occurred_at, latest.actor, head, export_cited_values)
    return ModeloFormExport(
        exported_at=latest.occurred_at,
        calculation_revision_id=latest.payload["calculation_revision_id"],
        current=match is ModeloFormExportMatch.CURRENT,
        match=match,
    )


def _export_match(
    exported: Mapping[str, str],
    exported_at: datetime,
    actor: str,
    head: CalculationRevision | None,
    export_cited_values: ExportCitedValuesReader | None,
) -> ModeloFormExportMatch:
    """Whether the recorded export's file cites what the declaration would cite now, or that it cannot be told."""
    if head is None:
        return ModeloFormExportMatch.EARLIER
    recorded = exported.get(EXPORT_CITED_VALUES_DIGEST_KEY)
    if recorded is None or export_cited_values is None:
        return ModeloFormExportMatch.UNKNOWN
    now = export_cited_values(head, exported, exported_at, actor)
    if now is None:
        return ModeloFormExportMatch.UNKNOWN
    return ModeloFormExportMatch.CURRENT if now == recorded else ModeloFormExportMatch.EARLIER


def modelo_work_form_changes(before: ModeloWorkForm, after: ModeloWorkForm) -> tuple[ModeloFormValueChangeV1, ...]:
    """List every field whose value or origin differs between two forms of one declaration.

    Fields come in the later form's reading order, then any the later form no
    longer shows.
    """
    earlier = {address_key(field.address): field for field in before.fields()}
    later = {address_key(field.address): field for field in after.fields()}
    changes: list[ModeloFormValueChangeV1] = []
    for key, field in later.items():
        previous = earlier.get(key)
        if _same_form_value(previous, field):
            continue
        changes.append(
            ModeloFormValueChangeV1(
                address=field.address,
                box=field.box,
                label=field.label,
                before=None if previous is None else previous.value,
                after=field.value,
                before_origin=None if previous is None else previous.origin,
                after_origin=field.origin,
            )
        )
    changes.extend(
        ModeloFormValueChangeV1(
            address=field.address,
            box=field.box,
            label=field.label,
            before=field.value,
            after=None,
            before_origin=field.origin,
            after_origin=None,
        )
        for key, field in earlier.items()
        if key not in later
    )
    return tuple(changes)


def _same_form_value(previous: ModeloFormField | None, current: ModeloFormField) -> bool:
    return previous is not None and previous.value == current.value and previous.origin is current.origin


__all__ = [
    "ModeloFormValueChangeV1",
    "ModeloWorkFormLoadV1",
    "ModeloWorkFormSummaryLoad",
    "load_modelo_work_form",
    "load_modelo_work_form_summary",
    "modelo_form_deadline",
    "modelo_form_snapshot",
    "modelo_work_form_changes",
    "modelo_work_form_load",
]
