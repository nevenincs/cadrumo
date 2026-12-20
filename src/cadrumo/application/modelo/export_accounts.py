"""Modelo declaration export: write a verified-complete or filed calculation revision to a local AEAT-compatible file.

:func:`~cadrumo.application.modelo.export.export_modelo_revision` accepts a
:class:`~CalculationRevision` id, rebuilds and approves a
:class:`~domain.filing.schema.ModeloDraft` from the revision replay inputs,
then writes a fichero-BOE-formatted artefact to the operator-supplied output
path. A ``MODELO_EXPORTED`` event is appended to the
:class:`~adapters.persistence.profile.buckets.BucketEventHistoryRepository`.

Export consumes the registry-authored fichero-BOE layouts through the filing
runtime schema provider; Python code owns orchestration and safety checks, while
the registry remains the authority for record fields, casillas, header keys, and
provenance. The service refuses non-exportable revision states, cross-bucket
targets, missing profile facts, unclean cross-period prerequisites, unmatched IVA
wallet decisions, missing ledger evidence, Modelo 193 settled prior-accrual rows
whose amounts no official source settles, and unusable output paths before the
operator-visible file is committed.

The service is local-only: it never contacts AEAT and never invokes
``require_live_read``. Export is fundamentally an offline operation
that produces a file the operator presents through sede.agenciatributaria.gob.es
themselves.

The CLI verb ``aeat app modelo export`` is a thin delegate over this
service.

See Also:
    :func:`~cadrumo.application.modelo.revision_replay_inputs.revision_filing_replay_inputs`:
        Reconstructs the filing inputs from the persisted revision.
    :func:`~cadrumo.application.filing.draft_construction.build_draft`:
        Builds the transient registry-backed draft that is exported.
    ``cadrumo.application.filing.export_draft``:
        Serializes the approved draft through registry export layouts.
    :func:`~cadrumo.application.modelo.verification_cross_period.require_cross_period_clean_state`:
        Rechecks cross-period filing prerequisites before writing the export.
    :func:`~cadrumo.application.modelo.result_disposition_resolution.resolve_modelo_result_disposition`:
        Determines the fichero declaration type and refund disposition.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple

from ...core.export_layout_format import ExportLayoutFormat
from ...core.field_origin import FieldOrigin
from ...core.filing_producer_key import FilingProducerKey
from ...core.filing_timeliness import FilingTimeliness
from ...core.modelo import Modelo
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.payment_instalment_election import second_instalment_is_payable
from ...core.period import Period
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...core.result_disposition import ResultDisposition, result_disposition_is_refund
from ...core.time.clock import MADRID_TZ
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.m303_casilla_roles import m303_importe_rectificacion_casilla
from ...domain.calculations.registry.payment_instalment_split import first_instalment_share, two_instalments_declared
from ...domain.calculations.registry.schema_exports import ExportLayoutDefinition
from ...domain.deadlines.domiciliation_cutoff import (
    DerivedPaymentCutoff,
    UnavailablePaymentCutoff,
    resolve_payment_cutoff,
)
from ...domain.deadlines.effective_close import resolve_effective_filing_deadline
from ...domain.deadlines.models import ChargeAccount, ModeloIVAProfile, RefundAccount, TaxpayerProfile
from ...domain.deadlines.plazo import resolve_filing_window
from ...domain.modelos.calculation_revision import (
    CalculationRevision,
)
from ...domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence
from ...domain.modelos.errors import ModeloExportError
from ...domain.modelos.work_unit import WorkUnit
from ...domain.period import calculation_filing_date
from ...domain.transactions.own_accounts import (
    OwnAccountRegister,
    OwnAccountRegisterError,
    OwnAccountRole,
    OwnBankAccount,
)
from ...domain.user_profile.values import UserProfileRecord
from ..aggregation.iva_ledger import (
    aggregate_iva_ledger_observations_from_repositories,
)
from ..aggregation.m303_arrivals import (
    resolve_m303_prorrata_transition_arrival,
    resolve_m303_supplier_regime_arrival,
)
from ..calculations.observations_repository import (
    PriorDomiciliationElectionProjection,
)
from ..filing.producer_snapshot import (
    AmendmentEvidence,
    DeclarationContactFacts,
    FilingElectionFacts,
    FilingModelProfileFacts,
    FilingProducerSnapshot,
    FilingProducerSnapshotError,
    GeneralFilingProfileFacts,
    M303FilingFacts,
    Modelo111ProfileFacts,
    PresenterIdentity,
    TaxpayerIdentityFacts,
    build_filing_producer_snapshot,
    resolve_m303_filing_facts,
)
from ..filing.producer_snapshot_m360 import Modelo360RepresentanteAccountChoice, Modelo360SolicitudEntry
from ..filing.runtime import RegistrySchemaAccessor
from ..operator_actions.models import PreconditionVerdict
from ..overview.modelo202_instalment_evidence import art_40_3_election_reader_for_bucket
from ..prorrata_register.service import require_prorrata_register_coordinates_current
from ..prorrata_register.settlement import settled_prorrata_register
from ..user_profile.completeness import pinned_registry_scope
from ..user_profile.modelo_scoped_conditions import (
    ModeloScopedRequirementState,
    field_declaring_selector,
    modelo_scoped_requirement,
)
from ..user_profile.projections import record_to_path_values
from .action_errors import (
    ModeloChargeAccountMissingError,
    ModeloDomiciliationPastCutoffError,
    ModeloProfileReadinessError,
    ModeloRefundAccountMissingError,
    instalment_election_refusal,
    own_account_missing_error,
)
from .export_contracts import (
    ModeloExportAccountReference,
    ModeloExportCommand,
    ModeloExportDesignIntegrityError,
    ModeloExportEvidenceMissingError,
)
from .export_field_refusal import export_design_fault_refusal, export_operator_decision_refusal
from .export_m202_profile import modelo_202_producer_profile
from .export_m222_profile import modelo_222_producer_profile
from .export_m296_profile import modelo_296_producer_profile
from .export_m353_profile import modelo_353_producer_profile
from .export_periodo_impositivo import PeriodoImpositivo, resolve_periodo_impositivo_start
from .export_ports import M303ArrivalPorts, ModeloExportPorts
from .export_preparation import (
    require_m303_regimen_simplificado_scope_matches_profile,
    resolve_m303_export_arrivals,
)
from .filing_revision_persistence import require_filing_instance_evidence_for_work_unit
from .incn_periodo_anterior import IncnPeriodoAnteriorStores, incn_periodo_anterior_reader
from .lifecycle_view_refusal_doors import unit_filing_evidence_verdict
from .m200_page_002_profile import modelo_200_profile_facts
from .m303_regimen_simplificado_scope import m303_profile_readiness_failure
from .m840_anexo_profile import modelo_840_profile_facts
from .profile_export_binding import (
    load_export_profile_record,
    resolve_declaration_contact,
    resolve_export_identity,
    resolve_export_identity_missing_paths,
    resolve_profile_path_values,
)
from .profile_readiness_gate import open_profile_path_step, profile_paths_missing_refusal
from .refusal_door_verdicts import operator_choice_verdict, stored_defect_verdict
from .result_disposition_resolution import require_admissible_charge_account


class _ResolvedOwnAccount(NamedTuple):
    """One role's account as resolved for the filing, or why it cannot serve.

    ``embedded`` is the one account that is not an own account: a modelo 360
    solicitud's representante account, carried by the solicitud itself.
    """

    account: OwnBankAccount | None
    unavailable_reason: str | None = None
    embedded: RefundAccount | None = None


class _ExportAccounts(NamedTuple):
    """The charge and refund own accounts one export may place on its account page."""

    charge: _ResolvedOwnAccount
    refund: _ResolvedOwnAccount


def _resolve_own_account(
    register: OwnAccountRegister,
    *,
    role: OwnAccountRole,
    modelo: Modelo,
    explicit_id: str | None,
    on: date,
    context: Mapping[str, object],
) -> _ResolvedOwnAccount:
    """Resolve ``role``: the per-filing choice, else the modelo designation, else the ALL one.

    An explicit choice is the operator's deliberate instruction, so an unknown or
    closed account refuses at once. A designated account that is closed on the
    export date is only unavailable: the export refuses when the role is needed.
    """
    if explicit_id is not None:
        try:
            account = register.account(explicit_id)
        except OwnAccountRegisterError as exc:
            raise _missing_account_error(
                role, context={**context, "reason": "own_account_unregistered", "own_account_id": explicit_id}
            ) from exc
        if not account.open_on(on):
            raise _missing_account_error(
                role, context={**context, "reason": "own_account_closed", "own_account_id": explicit_id}
            )
        return _ResolvedOwnAccount(account=account)
    designated = register.designated(role, modelo)
    if designated is None:
        return _ResolvedOwnAccount(account=None)
    if not designated.open_on(on):
        return _ResolvedOwnAccount(account=designated, unavailable_reason="own_account_closed")
    return _ResolvedOwnAccount(account=designated)


def _missing_account_error(
    role: OwnAccountRole, *, context: Mapping[str, object]
) -> ModeloChargeAccountMissingError | ModeloRefundAccountMissingError:
    return own_account_missing_error("charge" if role is OwnAccountRole.CHARGE else "refund", context=context)


def _unavailable_context(context: Mapping[str, object], resolved: _ResolvedOwnAccount) -> dict[str, object]:
    """Name why a resolved account cannot serve, by its opaque id only."""
    if resolved.unavailable_reason is None:
        return dict(context)
    if resolved.account is None:
        return {**context, "reason": resolved.unavailable_reason}
    return {**context, "reason": resolved.unavailable_reason, "own_account_id": resolved.account.own_account_id}


def _resolve_m360_refund_account(
    register: OwnAccountRegister,
    entry: Modelo360SolicitudEntry,
    *,
    explicit_id: str | None,
    on: date,
    context: Mapping[str, object],
) -> _ResolvedOwnAccount:
    """Resolve the account a modelo 360 solicitud declares; designations never answer it.

    DR360 campo 114 makes the account part of the solicitud: the solicitante's own
    account by reference, or the representante's embedded in the solicitud. Campos
    115 and 116 are both obligatorio, so a referenced own account without a BIC is
    refused here rather than at the first blank position.
    """
    if explicit_id is not None:
        raise _missing_account_error(
            OwnAccountRole.REFUND,
            context={**context, "reason": "m360_account_declared_on_solicitud", "own_account_id": explicit_id},
        )
    choice = entry.account
    if choice is None:
        return _ResolvedOwnAccount(account=None, unavailable_reason="m360_account_undeclared")
    if isinstance(choice, Modelo360RepresentanteAccountChoice):
        return _ResolvedOwnAccount(account=None, embedded=choice.account)
    resolved = _resolve_own_account(
        register,
        role=OwnAccountRole.REFUND,
        modelo=Modelo("360"),
        explicit_id=choice.own_account_id,
        on=on,
        context=context,
    )
    if resolved.account is not None and not resolved.account.swift_bic:
        raise _missing_account_error(
            OwnAccountRole.REFUND,
            context={**context, "reason": "refund_account_bic_missing", "own_account_id": choice.own_account_id},
        )
    return resolved


def resolve_export_accounts(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    export_ports: ModeloExportPorts,
    exported_at: datetime,
    m360_solicitud: Modelo360SolicitudEntry | None,
) -> _ExportAccounts:
    """Resolve the filing's charge and refund own accounts from the ledger register.

    The one resolution point at the export boundary: every modelo's account page
    reads the same register, and which account it carries follows the resolved
    disposition, never the modelo's name. A modelo 360 solicitud declares its own
    refund account, so its refund role reads the solicitud instead.
    """
    register = export_ports.own_accounts.load()
    modelo = Modelo(str(work_unit.modelo))
    on = exported_at.astimezone(MADRID_TZ).date()
    context = {"calculation_revision_id": command.calculation_revision_id}
    if m360_solicitud is not None:
        refund = _resolve_m360_refund_account(
            register,
            m360_solicitud,
            explicit_id=command.refund_account_id,
            on=on,
            context=context,
        )
    else:
        refund = _resolve_own_account(
            register,
            role=OwnAccountRole.REFUND,
            modelo=modelo,
            explicit_id=command.refund_account_id,
            on=on,
            context=context,
        )
    return _ExportAccounts(
        charge=_resolve_own_account(
            register,
            role=OwnAccountRole.CHARGE,
            modelo=modelo,
            explicit_id=command.charge_account_id,
            on=on,
            context=context,
        ),
        refund=refund,
    )


def refund_account_country(resolved: _ResolvedOwnAccount) -> str | None:
    """The country of the refund account the filing would be paid into, when one can serve."""
    projected = _refund_account_projection(resolved)
    return None if projected is None or projected.iban is None else projected.iban[:2]


def require_domiciliation_before_cutoff(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    resolved_result_disposition: ResultDisposition | None,
    exported_at: datetime,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Refuse a domiciliación dated after the filing window's payment cutoff.

    The cutoff is the window's authored date or, where none is authored, the one
    derived from the governed domiciliación rule; both refuse alike, and the
    refusal names which it was. It is compared with the export's Europe/Madrid
    civil date, since AEAT's direct-debit deadline is a Spanish-calendar day.
    Returns whether the export is a domiciliación no cutoff could be resolved
    for, which is an advisory rather than a refusal: an unknown cutoff is not
    an open one. A window whose close is unknown has no cutoff either.
    """
    if resolved_result_disposition is not ResultDisposition.DOMICILIACION:
        return False
    resolved_window = resolve_filing_window(
        str(work_unit.modelo),
        work_unit.filing_year,
        work_unit.period,
        authority=operation,
    )
    window = None if resolved_window is None else resolved_window.dated_window
    if window is None:
        return True
    resolution = resolve_payment_cutoff(str(work_unit.modelo), window, operation=operation)
    if isinstance(resolution, UnavailablePaymentCutoff):
        return True
    cutoff = resolution.cutoff_on
    export_on = exported_at.astimezone(MADRID_TZ).date()
    if export_on <= cutoff:
        return False
    context = {
        "calculation_revision_id": command.calculation_revision_id,
        "modelo": str(work_unit.modelo),
        "filing_year": str(work_unit.filing_year),
        "period": work_unit.period.registry_token,
        "payment_cutoff_on": cutoff.isoformat(),
        "payment_cutoff_source": resolution.source.value,
        "payment_cutoff_legal_refs": ", ".join(resolution.legal_refs),
        "export_on": export_on.isoformat(),
    }
    message_key = "errors.refused.refused_modelo_domiciliation_past_cutoff"
    if isinstance(resolution, DerivedPaymentCutoff):
        context["payment_cutoff_rule"] = f"{resolution.clause.variant_id}, {resolution.procedure.variant_id}"
        message_key = "errors.refused.refused_modelo_domiciliation_past_cutoff_derived"
    raise ModeloDomiciliationPastCutoffError(
        translated_message=message_key,
        context=context,
        precondition_verdict=operator_choice_verdict("domiciliation_past_cutoff"),
    )


_INSTALMENT_PAYABLE: frozenset[ResultDisposition] = frozenset(
    {ResultDisposition.INGRESO, ResultDisposition.DOMICILIACION},
)


def require_instalment_election_admissible(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    resolved_result_disposition: ResultDisposition | None,
    settled_amount: Decimal | None,
    accounts: _ExportAccounts,
    exported_at: datetime,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse a two-instalment payment the law does not admit for this export.

    RD 439/2007 art. 62.2, as the Manual práctico de Renta 2025 states its
    conditions: the modelo declares the split, the result is to pay, the
    declaration is not corrective, and it is filed within its period. No
    source states a smallest amount to split, but an amount whose second
    instalment would be nothing is paid at once. A second instalment
    direct-debited also needs a Spanish charge account.

    ``revision`` is the :class:`CalculationRevision`, the saved calculation revision.
    """
    election = command.instalment_election
    if not election.splits:
        return
    modelo = str(work_unit.modelo)
    context: dict[str, object] = {
        "calculation_revision_id": command.calculation_revision_id,
        "modelo": modelo,
        "instalment_election": election.value,
    }
    reason = _instalment_refusal_reason(
        work_unit=work_unit,
        revision=revision,
        resolved_result_disposition=resolved_result_disposition,
        settled_amount=settled_amount,
        exported_at=exported_at,
        operation=operation,
    )
    if reason is not None:
        raise instalment_election_refusal(reason, context=context)
    if not election.debits_second:
        return
    charge_account = _charge_account_projection(accounts.charge)
    if charge_account is None:
        raise _missing_account_error(OwnAccountRole.CHARGE, context=_unavailable_context(context, accounts.charge))
    require_admissible_charge_account(work_unit=work_unit, charge_account=charge_account)


def _instalment_refusal_reason(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    resolved_result_disposition: ResultDisposition | None,
    settled_amount: Decimal | None,
    exported_at: datetime,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Name the first condition of the split the export fails, or ``None`` when it meets them all."""
    if not two_instalments_declared(
        str(work_unit.modelo),
        period_day=calculation_filing_date(work_unit.period, authority=operation),
        authority=operation,
    ):
        return "not_declared"
    if resolved_result_disposition not in _INSTALMENT_PAYABLE:
        return "nothing_to_pay"
    if revision.amendment_identity is not None:
        return "amendment"
    deadline = resolve_effective_filing_deadline(
        str(work_unit.modelo),
        work_unit.filing_year,
        work_unit.period,
        operation=operation,
    )
    if deadline is None:
        return "filing_window_unknown"
    timeliness = deadline.timeliness_on(exported_at.astimezone(MADRID_TZ).date())
    if timeliness is FilingTimeliness.EXTEMPORANEA:
        return "past_filing_window"
    if timeliness is FilingTimeliness.UNKNOWN:
        return "filing_window_unknown"
    share = first_instalment_share(
        str(work_unit.modelo),
        period_day=calculation_filing_date(work_unit.period, authority=operation),
        authority=operation,
    )
    if (
        share is not None
        and settled_amount is not None
        and not second_instalment_is_payable(settled_amount, first_share=share)
    ):
        return "second_instalment_nothing"
    return None


def export_charge_account(accounts: _ExportAccounts) -> ChargeAccount | None:
    """The charge account the export may debit, or ``None`` when none can serve."""
    return _charge_account_projection(accounts.charge)


def export_refund_account(accounts: _ExportAccounts) -> RefundAccount | None:
    """The refund account the export may pay into, or ``None`` when none can serve."""
    return _refund_account_projection(accounts.refund)


def _charge_account_projection(resolved: _ResolvedOwnAccount) -> ChargeAccount | None:
    if resolved.account is None or resolved.unavailable_reason is not None:
        return None
    return ChargeAccount(iban=resolved.account.iban)


def _refund_account_projection(resolved: _ResolvedOwnAccount) -> RefundAccount | None:
    if resolved.embedded is not None:
        return resolved.embedded
    account = resolved.account
    if account is None or resolved.unavailable_reason is not None:
        return None
    return RefundAccount(
        iban=account.iban,
        swift_bic=account.swift_bic,
        bank_name=account.bank_name,
        bank_address=account.bank_address,
        bank_city=account.bank_city,
        bank_country_code=account.bank_country_code,
    )


def selected_account_reference(
    producer_snapshot: FilingProducerSnapshot,
    *,
    accounts: _ExportAccounts,
) -> ModeloExportAccountReference | None:
    """Name the carried account by role and opaque identity, never by its material."""
    selected = producer_snapshot.selected_account
    if selected is None:
        return None
    if selected.role == "charge":
        charge = accounts.charge.account
        return ModeloExportAccountReference(
            role=OwnAccountRole.CHARGE,
            own_account_id=None if charge is None else charge.own_account_id,
        )
    # An embedded representante account has no own-account id to record.
    refund = accounts.refund.account
    return ModeloExportAccountReference(
        role=OwnAccountRole.REFUND,
        own_account_id=None if refund is None else refund.own_account_id,
    )


def build_export_producer_snapshot(
    *,
    command: ModeloExportCommand,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    workflow_profile: TaxpayerProfile,
    resolved_result_disposition: ResultDisposition | None,
    prior_domiciliation_election: PriorDomiciliationElectionProjection,
    amendment_evidence: AmendmentEvidence | None,
    accounts: _ExportAccounts,
    m360_solicitud: Modelo360SolicitudEntry | None,
    export_ports: ModeloExportPorts,
    operation: PinnedAuthorityOperation,
    export_layout: ExportLayoutDefinition | None,
    cited_producer_keys: frozenset[FilingProducerKey],
    cites_period_start: bool,
) -> FilingProducerSnapshot:
    """Build the sole typed producer boundary or refuse before any write.

    Takes ``revision`` as a :class:`CalculationRevision` and ``workflow_profile`` as a :class:`TaxpayerProfile`.
    ``cited_producer_keys`` are the producer keys the selected edition's layout
    cites, so a modelo asks only for the facts that edition has a position for.
    ``cites_period_start`` says the layout writes the period's start date, which
    a period without a calendar span takes from the período impositivo in progress.
    """
    presenter, taxpayer_identity = _require_export_identity(
        command,
        work_unit=work_unit,
        operation=operation,
    )
    try:
        modelo = Modelo(str(work_unit.modelo))
        iva_profile = workflow_profile.iva
        refund_account = _refund_account_projection(accounts.refund)
        charge_account = _charge_account_projection(accounts.charge)
        nota_three_refund_account = _require_export_accounts(
            command,
            work_unit=work_unit,
            revision=revision,
            accounts=accounts,
            charge_account=charge_account,
            refund_account=refund_account,
            resolved_result_disposition=resolved_result_disposition,
            prior_domiciliation_election=prior_domiciliation_election.election,
            amendment_evidence=amendment_evidence,
            operation=operation,
        )
        # The devengo leads page 01, so its facts are asked for before the entity facts after it;
        # a pago fraccionado's rates are those of the same período, so it is resolved for them too.
        periodo = (
            resolve_periodo_impositivo_start(
                modelo=str(modelo),
                bucket_id=work_unit.bucket_id,
                period=work_unit.period,
                operation=operation,
            )
            if cites_period_start
            or modelo
            in (
                form_for_role("sociedades.instalment", authority=operation),
                form_for_role("sociedades.group_instalment", authority=operation),
            )
            else None
        )
        # Read separately from the identity pair: AEAT's "persona con quien
        # relacionarse" is a third party, and under a gestor it is routinely
        # neither the taxpayer nor the presenter.
        declaration_contact = resolve_declaration_contact(
            bucket_id=work_unit.bucket_id,
            operation=operation,
        )
        model_profile, m303_filing_facts = resolve_export_model_profile(
            modelo=modelo,
            work_unit=work_unit,
            revision=revision,
            workflow_profile=workflow_profile,
            iva_profile=iva_profile,
            export_ports=export_ports,
            operation=operation,
            m360_solicitud=m360_solicitud,
            export_layout=export_layout,
            cited_producer_keys=cited_producer_keys,
            periodo=periodo,
            declarante=ExportDeclarante(
                taxpayer_identity=taxpayer_identity,
                declaration_contact=declaration_contact,
                amendment_evidence=amendment_evidence,
            ),
        )
        if m360_solicitud is not None:
            account_page_refund_account = refund_account is not None
        else:
            account_page_refund_account = nota_three_refund_account
        return build_filing_producer_snapshot(
            modelo=modelo,
            taxpayer_tax_id=workflow_profile.tax_id,
            taxpayer_identity=taxpayer_identity,
            presenter=presenter,
            model_profile=model_profile,
            elections=FilingElectionFacts(
                result_disposition=resolved_result_disposition,
                payment=command.payment_election,
                refund=command.refund_election,
                prior_domiciliation=prior_domiciliation_election.election,
            ),
            amendment_evidence=amendment_evidence,
            refund_account=refund_account,
            charge_account=charge_account,
            account_page_refund_account=account_page_refund_account,
            m303_filing_facts=m303_filing_facts,
            authority=operation,
            declaration_contact=declaration_contact,
            periodo_impositivo_start=None if periodo is None else periodo.start,
        )
    except FilingProducerSnapshotError as exc:
        raise _producer_facts_refusal(command, exc) from exc
    except ValueError as exc:
        # Not a statement about the filer's facts: a value the export's own
        # assembly could not form, which no filer action puts right.
        raise ModeloExportError(
            translated_message="application.modelo.errors.export_draft_write_failed",
            context={"calculation_revision_id": command.calculation_revision_id, "cause_type": type(exc).__name__},
            precondition_verdict=stored_defect_verdict("export_producer_assembly"),
        ) from exc


def _producer_facts_refusal(
    command: ModeloExportCommand, exc: FilingProducerSnapshotError
) -> ModeloProfileReadinessError | ModeloExportDesignIntegrityError:
    """Refuse an export whose facts about the filer or the filing cannot form the producer snapshot.

    A snapshot refusal carries the verdict that says whose fault it is. A fact
    the filer supplies reaches the operator as a readiness refusal with that
    verdict, and the profile detail it names is offered to open; the
    cause's structured context -- the missing fact identifiers, a reason -- is
    merged forward, so the refusal names what is missing. A guard only a
    caller or design fault reaches stays the terminal integrity refusal.
    """
    context = exc.context or {}
    verdict = exc.terminal_precondition_verdict
    if isinstance(verdict, PreconditionVerdict) and verdict.no_recovery_outcome is not NoRecoveryOutcome.TERMINAL:
        profile_path = context.get("profile_path")
        return ModeloProfileReadinessError(
            translated_message=exc.translated_message,
            context={
                "calculation_revision_id": command.calculation_revision_id,
                "cause_type": type(exc).__name__,
                **context,
            },
            profile_precondition_verdict=verdict,
            next_step=open_profile_path_step(profile_path) if isinstance(profile_path, str) else None,
        )
    return export_design_fault_refusal(
        cause=str(context.get("reason", "producer_snapshot_inconsistent")),
        calculation_revision_id=command.calculation_revision_id,
    )


def m303_nota_three_requires_refund_account(
    work_unit: WorkUnit,
    revision: CalculationRevision,
    prior_domiciliation_election: PriorDomiciliationElection,
    amendment_evidence: AmendmentEvidence | None,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Read Nota 3 only for a rectificativa that keeps the prior domiciliation.

    The rectified-amount box is the one the work unit's edition declares; an
    edition that declares none has no Nota 3 account requirement.

    Takes ``revision`` as a :class:`CalculationRevision`.
    """
    if (
        amendment_evidence is None
        or not amendment_evidence.is_rectificativa
        or prior_domiciliation_election is not PriorDomiciliationElection.KEEP
    ):
        return False
    rectificacion_casilla = m303_importe_rectificacion_casilla(
        operation.revision_for_context(
            str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        )
    )
    return rectificacion_casilla is not None and revision.casilla_values.get(rectificacion_casilla) is not None


def _export_refund_account_is_missing(refund_account: RefundAccount | None) -> bool:
    """Require a present refund account with its IBAN, the identity every account page renders."""
    return refund_account is None or refund_account.iban is None


def _require_export_accounts(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    accounts: _ExportAccounts,
    charge_account: ChargeAccount | None,
    refund_account: RefundAccount | None,
    resolved_result_disposition: ResultDisposition | None,
    prior_domiciliation_election: PriorDomiciliationElection,
    amendment_evidence: AmendmentEvidence | None,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Refuse an export whose bank-account page has no account to carry.

    Returns whether Modelo 303 Nota 3 requires the refund account on the
    account page even though the disposition itself is not a refund: a
    rectificativa stating the rectified amount under a kept prior domiciliation.
    """
    context: dict[str, object] = {"calculation_revision_id": command.calculation_revision_id}
    if resolved_result_disposition is ResultDisposition.DOMICILIACION:
        if charge_account is None:
            raise _missing_account_error(OwnAccountRole.CHARGE, context=_unavailable_context(context, accounts.charge))
        require_admissible_charge_account(work_unit=work_unit, charge_account=charge_account)
        return False
    nota_three = m303_nota_three_requires_refund_account(
        work_unit, revision, prior_domiciliation_election, amendment_evidence, operation=operation
    )
    refund = resolved_result_disposition is not None and result_disposition_is_refund(resolved_result_disposition)
    if (refund or nota_three) and _export_refund_account_is_missing(refund_account):
        raise _missing_account_error(OwnAccountRole.REFUND, context=_unavailable_context(context, accounts.refund))
    return nota_three and not refund


def _require_export_identity(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> tuple[PresenterIdentity, TaxpayerIdentityFacts]:
    """Resolve the producer identity, deriving it from the profile when unset.

    An explicit command identity wins, so a caller that knows better -- a
    future representative surface -- overrides without threading
    anything new through this path. Otherwise the identity is read from the
    filing profile in the work unit's OWN bucket, which is the same bucket the
    export's other profile-sourced values already resolve against; taking it
    from the active bucket instead would let a cross-bucket export stamp one
    taxpayer's declaration with another's name.

    The refusal survives derivation rather than being replaced by it: a profile
    that is absent, or that declares no tax id or no usable name, still refuses
    here instead of producing a filed artefact with a half-built identity. It
    names each fact the profile lacks, by the same rule verification asks, and
    opens the first of them.
    """
    if command.presenter is not None and command.taxpayer_identity is not None:
        return command.presenter, command.taxpayer_identity
    derived = resolve_export_identity(
        bucket_id=work_unit.bucket_id,
        operation=operation,
    )
    presenter = command.presenter or (derived[0] if derived else None)
    taxpayer_identity = command.taxpayer_identity or (derived[1] if derived else None)
    if presenter is None or taxpayer_identity is None:
        raise profile_paths_missing_refusal(
            resolve_export_identity_missing_paths(bucket_id=work_unit.bucket_id, operation=operation),
            modelo=str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            operation=operation,
            context={
                "calculation_revision_id": command.calculation_revision_id,
                "reason": "export_identity_unresolved",
            },
        )
    return presenter, taxpayer_identity


def _require_m360_solicitud(
    command: ModeloExportCommand,
    *,
    modelo: Modelo,
    work_unit: WorkUnit,
    export_ports: ModeloExportPorts,
    authority: GovernedFactSource,
) -> Modelo360SolicitudEntry | None:
    """Return the modelo 360 solicitud the operator declared for the work unit's period.

    ``None`` for every other modelo. For modelo 360 an undeclared solicitud is refused
    here: its header, parties and account holder exist nowhere else, and a solicitud
    rendered without them would be a blank page 1, not a smaller one.
    """
    if modelo != form_for_role("iva.foreign_refund", authority=authority):
        return None
    entry = export_ports.m360_solicitud.load(authority=authority).entry_for(work_unit.period)
    if entry is None:
        raise export_operator_decision_refusal(
            translated_message="application.filing.export.errors.m360_solicitud_undeclared",
            reason="m360_solicitud_undeclared",
            context={
                "calculation_revision_id": command.calculation_revision_id,
                "filing_year": work_unit.period.filing_year,
                "period": work_unit.period.registry_token,
            },
        )
    return entry


def require_m360_solicitud_for_export(
    command: ModeloExportCommand,
    *,
    work_unit: WorkUnit,
    export_ports: ModeloExportPorts,
    authority: GovernedFactSource,
) -> Modelo360SolicitudEntry | None:
    """Load the modelo 360 solicitud before any account resolves, refusing an undeclared one."""
    return _require_m360_solicitud(
        command,
        modelo=Modelo(str(work_unit.modelo)),
        work_unit=work_unit,
        export_ports=export_ports,
        authority=authority,
    )


class ExportDeclarante(NamedTuple):
    """Who files the export and whom AEAT contacts about it, as the export already resolved them."""

    taxpayer_identity: TaxpayerIdentityFacts
    declaration_contact: DeclarationContactFacts
    amendment_evidence: AmendmentEvidence | None


def resolve_export_model_profile(
    *,
    modelo: Modelo,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    workflow_profile: TaxpayerProfile,
    iva_profile: ModeloIVAProfile | None,
    export_ports: ModeloExportPorts,
    operation: PinnedAuthorityOperation,
    m360_solicitud: Modelo360SolicitudEntry | None,
    export_layout: ExportLayoutDefinition | None,
    cited_producer_keys: frozenset[FilingProducerKey],
    periodo: PeriodoImpositivo | None,
    declarante: ExportDeclarante,
) -> tuple[FilingModelProfileFacts, M303FilingFacts | None]:
    """Return the model profile facts this modelo's export reads, and the Modelo 303 filing facts for a 303.

    ``revision`` is the :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision` exported and
    ``workflow_profile`` is the :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile` it is filed for; the
    profile facts come from the :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    ``export_layout`` is the layout the export renders; the annual Impuesto sobre
    Sociedades reads from it how many page 002 rows of each family fit.
    ``periodo`` is the período impositivo a period without a calendar span is
    filed for, resolved by the caller; a Modelo 202 reads its rates from it.
    ``declarante`` is who files and whom AEAT contacts, which an informativa's
    declarante record states.
    """
    if m360_solicitud is not None:
        return m360_solicitud.facts, None
    if modelo == form_for_role("iva.periodic", authority=operation):
        if iva_profile is None:
            raise ModeloProfileReadinessError(
                precondition_failure=m303_profile_readiness_failure(
                    "iva_composition_missing", {"iva_profile_present": False}
                ),
            )
        return iva_profile, _resolve_m303_filing_facts_for_export(
            work_unit=work_unit,
            revision=revision,
            workflow_profile=workflow_profile,
            export_ports=export_ports,
            operation=operation,
        )
    if modelo == form_for_role("sociedades.annual", authority=operation):
        if export_layout is None:
            raise export_design_fault_refusal(
                cause="m200_export_layout_absent",
                calculation_revision_id=revision.calculation_revision_id,
            )
        record = load_export_profile_record(bucket_id=work_unit.bucket_id, operation=operation, profile_record=None)
        return modelo_200_profile_facts(
            work_unit=work_unit,
            operation=operation,
            export_layout=export_layout,
            profile_record=record if isinstance(record, UserProfileRecord) else None,
        ), None
    if modelo == form_for_role("sociedades.instalment", authority=operation):
        if periodo is None:
            # Every pago fraccionado period lacks a calendar span, so the caller resolves its período.
            raise ValueError("a Modelo 202 export reached its producer view without its período impositivo")
        # A pago fraccionado has no calendar span; its payment month's end is the day it is filed for.
        filing_date = calculation_filing_date(work_unit.period, authority=operation)
        return modelo_202_producer_profile(
            workflow_profile=workflow_profile,
            profile_values=resolve_profile_path_values(
                bucket_id=work_unit.bucket_id,
                operation=operation,
                as_of=filing_date,
            ),
            cited_producer_keys=cited_producer_keys,
            effective_date=filing_date,
            periodo=periodo,
            filing_year=work_unit.filing_year,
            art_40_3_elected=art_40_3_election_reader_for_bucket(work_unit.bucket_id, operation=operation)(
                work_unit.period
            ),
            operation=operation,
            incn_periodo_anterior=incn_periodo_anterior_reader(
                work_unit.bucket_id,
                # The Modelo 200 of the período the instalment is on account of reads the preceding one.
                periodo.start.year,
                stores=IncnPeriodoAnteriorStores(
                    operation=operation,
                    observation_repository=export_ports.observation,
                    iva_compensation_history_repository=export_ports.iva_compensation_history,
                    calculation_repository=export_ports.calculation,
                    work_unit_repository=export_ports.work_unit,
                    filing_repository=export_ports.filing,
                ),
                activity_start_date=workflow_profile.activity_start_date,
            ),
        ), None
    if modelo == form_for_role("sociedades.group_instalment", authority=operation):
        # Like a Modelo 202, the group's pago fraccionado has no calendar span; its payment month's end dates it.
        group_filing_date = calculation_filing_date(work_unit.period, authority=operation)
        return modelo_222_producer_profile(
            work_unit=work_unit,
            revision=revision,
            profile_values=resolve_profile_path_values(
                bucket_id=work_unit.bucket_id,
                operation=operation,
                as_of=group_filing_date,
            ),
            cited_producer_keys=cited_producer_keys,
            effective_date=group_filing_date,
            periodo=periodo,
            operation=operation,
            export_layout=export_layout,
        ), None
    if modelo == form_for_role("irnr.withholding_annual", authority=operation):
        return modelo_296_producer_profile(
            filing_year=work_unit.filing_year,
            taxpayer_tax_id=str(workflow_profile.tax_id),
            taxpayer_identity=declarante.taxpayer_identity,
            declaration_contact=declarante.declaration_contact,
            amendment_evidence=declarante.amendment_evidence,
            profile_values=resolve_profile_path_values(
                bucket_id=work_unit.bucket_id,
                operation=operation,
                as_of=work_unit.period.end_date,
            ),
        ), None
    if modelo == form_for_role("iva.group_periodic", authority=operation):
        return modelo_353_producer_profile(
            work_unit=work_unit,
            revision=revision,
            profile_values=resolve_profile_path_values(
                bucket_id=work_unit.bucket_id,
                operation=operation,
                as_of=work_unit.period.end_date,
            ),
            cited_producer_keys=cited_producer_keys,
            operation=operation,
        ), None
    return _remaining_model_profile(
        modelo, workflow_profile=workflow_profile, work_unit=work_unit, operation=operation
    ), None


def _remaining_model_profile(
    modelo: Modelo,
    *,
    workflow_profile: TaxpayerProfile,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> FilingModelProfileFacts:
    """Return the profile facts of a modelo whose export reads no Modelo 303 filing facts."""
    if modelo == form_for_role("withholding.work_periodic", authority=operation):
        return _modelo_111_profile_facts(workflow_profile=workflow_profile, work_unit=work_unit, operation=operation)
    if modelo == form_for_role("iae.census_declaration", authority=operation):
        record = load_export_profile_record(bucket_id=work_unit.bucket_id, operation=operation, profile_record=None)
        return modelo_840_profile_facts(
            work_unit=work_unit,
            path_values=record_to_path_values(
                record if isinstance(record, UserProfileRecord) else None, as_of=work_unit.period.end_date
            ),
        )
    return GeneralFilingProfileFacts()


_COLEGIO_CONCERTADO_SELECTOR = "colegio_concertado"


def _modelo_111_profile_facts(
    *,
    workflow_profile: TaxpayerProfile,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> Modelo111ProfileFacts:
    """Resolve the Modelo 111 header attestation, deriving the no the conditions settle.

    The declarant's own answer is carried as stated. Where there is none, the
    schema's conditions for the header are read: a positively absent condition
    -- no employees, or no teaching activity -- makes the mark a derived no that
    the layout emits blank, and leaves the unanswered case unanswered so the
    snapshot check still refuses to guess it.
    """
    stated = workflow_profile.colegio_concertado
    if stated is not None:
        return Modelo111ProfileFacts(colegio_concertado=stated, colegio_concertado_origin=FieldOrigin.OPERATOR)
    field = field_declaring_selector(operation.profile_schema(), _COLEGIO_CONCERTADO_SELECTOR)
    if field is None:
        return Modelo111ProfileFacts(colegio_concertado=None)
    with pinned_registry_scope(operation):
        requirement = modelo_scoped_requirement(
            field,
            profile=workflow_profile,
            schema=operation.profile_schema(),
            effective_date=work_unit.period.end_date,
            authority=operation,
        )
    if requirement.state is ModeloScopedRequirementState.DERIVED_ABSENT:
        return Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.DERIVED)
    return Modelo111ProfileFacts(colegio_concertado=None)


def _resolve_m303_filing_facts_for_export(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    workflow_profile: TaxpayerProfile,
    export_ports: ModeloExportPorts,
    operation: PinnedAuthorityOperation,
) -> M303FilingFacts:
    filing_instance_evidence = require_filing_instance_evidence_for_work_unit(
        work_unit=work_unit,
        revision=revision,
        operation=operation,
    )
    if filing_instance_evidence is None:
        raise ModeloExportEvidenceMissingError(
            f"work unit {work_unit.work_unit_id!r} carries no filing-instance evidence valid for its revision",
            precondition_verdict=unit_filing_evidence_verdict(
                "export_filing_instance_evidence", work_unit.work_unit_id
            ),
        )
    filing_facts = resolve_m303_filing_facts_from_arrivals(
        bucket_id=work_unit.bucket_id,
        period=work_unit.period,
        evidence=filing_instance_evidence,
        arrivals=export_ports.m303_arrivals(),
        revision=revision,
        work_unit=work_unit,
        operation=operation,
    )
    require_m303_regimen_simplificado_scope_matches_profile(
        filing_facts=filing_facts, workflow_profile=workflow_profile, authority=operation
    )
    return filing_facts


def resolve_m303_filing_facts_from_arrivals(
    *,
    bucket_id: str,
    period: Period,
    evidence: FilingInstanceEvidence,
    arrivals: M303ArrivalPorts,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    operation: PinnedAuthorityOperation,
) -> M303FilingFacts:
    """Fold the saved filing evidence with the ledger and register arrivals into the export's filing facts.

    The export and the declaration's form both resolve a Modelo 303's period
    facts here, so the form can show nothing the exported file does not carry.
    The last return of the year reads the register as filing ``revision`` will
    leave it (LIVA art. 105.Cuatro), derived in memory from its own casillas;
    nothing is written before the filing exists.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`).
    """
    prorrata_register_repository = arrivals.prorrata_register
    prorrata_register = require_prorrata_register_coordinates_current(
        prorrata_register_repository.load(operation=operation),
        operation=operation,
    )
    settled_register = settled_prorrata_register(
        prorrata_register, revision=revision, work_unit=work_unit, operation=operation
    )
    if settled_register is not None:
        prorrata_register = settled_register
    bienes_register = arrivals.bienes_inversion.load()
    iva_aggregation = aggregate_iva_ledger_observations_from_repositories(
        bucket_id=bucket_id,
        period=period,
        prorrata_register_repository=prorrata_register_repository,
        transaction_repository=arrivals.transaction,
        invoice_reader=arrivals.invoices,
        investment_asset_register=bienes_register,
        investment_asset_profile_id=bucket_id,
        operation=operation,
    )
    (
        differentiated_contributions,
        bienes_register,
        regularisation_result,
        bienes_parameters,
    ) = resolve_m303_export_arrivals(
        period=evidence.m303.period,
        prorrata_register=prorrata_register,
        iva_aggregation=iva_aggregation,
        bienes_register=bienes_register,
        operation=operation,
    )
    return resolve_m303_filing_facts(
        evidence=evidence,
        supplier_regime=resolve_m303_supplier_regime_arrival(
            period=period, iva_aggregation=iva_aggregation, authority=operation
        ),
        prorrata_transition=resolve_m303_prorrata_transition_arrival(
            period=period,
            prorrata_register=prorrata_register,
            operation=operation,
        ),
        prorrata_register=prorrata_register,
        differentiated_contributions=differentiated_contributions,
        bienes_register=bienes_register,
        regularisation_result=regularisation_result,
        bienes_parameters=bienes_parameters,
    )


def export_completeness_unverified(work_unit: WorkUnit, schema_provider: RegistrySchemaAccessor) -> bool:
    """Re-read the export subview after publication and report missing completeness."""
    _export_subview = schema_provider.get_subview(str(work_unit.modelo))
    _export_layout = _export_subview.export_layouts[0] if _export_subview.export_layouts else None
    completeness_unverified = (
        _export_layout is not None
        and _export_layout.format is ExportLayoutFormat.FIXED_WIDTH
        and _export_subview.completeness_manifest is None
    )

    return completeness_unverified
