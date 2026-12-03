"""Single determined-fact resolution of a modelo's fichero result disposition.

The AEAT fichero "Tipo de declaración" encodes the *result disposition* of an
autoliquidación (a ingresar / a compensar / a devolver / negativa). For Modelo
303 a negative result is, by default, a credit carried forward (compensación,
``C``). Inscription in the Registro de devolución mensual (REDEME) is treated
as the standing monthly-devolución disposition policy for eligible negative
periods; a non-REDEME taxpayer may explicitly request devolución (``D``) only
in the last filing period of the year.

This module is the ONE place that determination is made. The export header
composer and the cross-period carry persistence both read the disposition from
:func:`resolve_modelo_result_disposition`, so the fichero ``D`` the operator
submits and the cross-period carry the next period reads can never disagree (a
period requested as devolución is excluded from compensación carry - never
both). It reuses the per-modelo result→code derivation
(:func:`~derive_result_disposition`) and the REDEME/last-period
eligibility gate (:func:`~domain.iva.refund_eligibility.resolve_refund_eligibility`); it does
not duplicate either.

Before resolving the result, the persisted :class:`CalculationRevision` value map
is checked through the parent :class:`WorkUnit` against the law-determined
registry :class:`ModeloRevision`, so printed numbers, export refs, and ambiguous
metadata tokens fail before they can influence the disposition.

Legal basis (Modelo 303 refund election): RD 1624/1992 (RIVA) art. 30 (Registro
de devolución mensual); Ley 37/1992 (LIVA) art. 116 (the monthly-refund right).

See Also:
    :func:`derive_result_disposition`
        Diseño-grounded result-to-code derivation used before Modelo 303 refund
        election handling.
    :func:`domain.iva.refund_eligibility.resolve_refund_eligibility`
        Law-determined REDEME/last-period eligibility gate layered on a carried
        Modelo 303 credit.
    :func:`application.modelo.filing_actions.file_modelo_revision`
        Filing transition that reads the same refund fact before persisting
        cross-period carry-forward observations.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId
from ...core.filing_producer_key import FilingProducerKey
from ...core.modelo import Modelo
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.payment_election import PaymentElection
from ...core.period import Period
from ...core.refund_election import RefundElection
from ...core.result_disposition import ResultDisposition, result_disposition_declares
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.casilla_membership import (
    casilla_noncanonical_reference_targets,
    declared_casilla_ids,
    format_noncanonical_casilla_reference,
)
from ...domain.calculations.registry.errors import RegistrySnapshotError
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.ids import RevisionId
from ...domain.calculations.registry.result_casillas import derive_result_disposition, result_disposition_casilla_ids
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.deadlines.models import ChargeAccount, TaxpayerProfile
from ...domain.iva.refund_eligibility import (
    RedemeEnrolmentState,
    redeme_enrolment_state,
    refund_eligibility_for_period,
)
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.errors import ModeloValidatedRecord, ModeloValidationError
from ...domain.modelos.work_unit import WorkUnit
from ..operations.error_detail import served_words_language
from .action_errors import (
    CalculationRegistryUnavailableError,
    ModeloPaymentElectionCapabilityRefusedError,
    ModeloPaymentElectionIncompatibleError,
    ModeloProfileReadinessError,
    ModeloRefundElectionNotEligibleError,
    ModeloResultDispositionUncodifiedError,
)
from .calculation_helpers import assert_snapshot_matches_work_unit_revision
from .lifecycle_view_refusal_doors import profile_facts_verdict
from .period_wording import filing_period_words
from .refusal_door_verdicts import operator_choice_verdict, registry_defect_verdict
from .registry_input_refusals import RegistryInputCondition, registry_input_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


def resolve_modelo_result_disposition(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    workflow_profile: TaxpayerProfile,
    period: Period,
    refund_election: RefundElection = RefundElection.COMPENSAR,
    payment_election: PaymentElection = PaymentElection.INGRESO,
    operation: PinnedAuthorityOperation | None = None,
    refund_account_country: str | None = None,
) -> ResultDisposition | None:
    """Resolve the single fichero "Tipo de declaración" result disposition.

    The boundary resolves a persisted :class:`CalculationRevision` through its
    parent :class:`WorkUnit` for a :class:`TaxpayerProfile`, using the supplied
    :class:`~core.period.Period` to decide whether a Modelo 303 refund election is
    lawful. The work unit fixes the modelo, filing year, and registry revision
    against which the revision's ``casilla_values`` are validated.

    Computes the modelo's base disposition from its final-result casilla via
    :func:`~derive_result_disposition`, then — for a Modelo 303
    credit (``C``) — applies the refund election: a taxpayer inscribed in the
    Registro de devolución mensual (REDEME) is treated as
    requesting devolución (``D``) for eligible negative periods under a standing
    monthly-devolución disposition policy; a non-REDEME taxpayer who explicitly
    elects ``DEVOLVER`` requests devolución for the negative *last* period of the
    year (Ley 37/1992 art. 116). The eligibility gate
    (:func:`~domain.iva.refund_eligibility.resolve_refund_eligibility`) confirms the refund is
    lawful for the period. Every other disposition is returned unchanged.

    ``refund_election`` is the operator's per-filing opt-in (default
    :attr:`~core.refund_election.RefundElection`, the non-regressive
    carry-forward). It is orthogonal to the standing REDEME inscription: REDEME
    is treated as the standing policy that resolves eligible
    negative periods to devolución regardless of this flag, while a non-REDEME
    taxpayer resolves to devolución only when both the period is eligible AND the
    operator elects ``DEVOLVER``. An election of ``DEVOLVER`` for an ineligible
    period is refused — never silently carried, never silently requested as
    devolución.

    ``refund_account_country`` is the ISO 3166-1 country of the refund account
    the filing will be paid into, when one is resolved. A devolución into an
    account held outside Spain is a devolución por transferencia al extranjero
    (``X``) on every modelo whose diseño declares that code; elsewhere, and
    without a resolved account, it stays ``D``.

    Returns the one :class:`~core.result_disposition.ResultDisposition` both the export header
    composer and the cross-period carry persistence read, so the fichero
    disposition and the carry can never disagree. Returns ``None`` for a modelo
    whose design carries no disposition at all; no election applies to it.

    Raises:
        ModeloResultDispositionUncodifiedError: When the selected revision's
            layout declares the "Tipo de declaración" header but no
            diseño-grounded code set exists for the modelo.
        ModeloRefundElectionNotEligibleError: When ``refund_election`` is
            ``DEVOLVER`` but the period is not a lawful refund period for a
            non-REDEME taxpayer.
    """
    if operation is None:
        with bundled_indexed_authority().operation() as indexed_operation:
            return resolve_modelo_result_disposition(
                work_unit=work_unit,
                revision=revision,
                workflow_profile=workflow_profile,
                period=period,
                refund_election=refund_election,
                payment_election=payment_election,
                operation=indexed_operation,
                refund_account_country=refund_account_country,
            )
    base_disposition = base_modelo_result_disposition(
        work_unit=work_unit,
        revision=revision,
        period=period,
        operation=operation,
    )
    elected = _resolve_elected_disposition(
        base_disposition,
        work_unit=work_unit,
        workflow_profile=workflow_profile,
        period=period,
        refund_election=refund_election,
        payment_election=payment_election,
    )
    return _refund_settlement_channel(
        elected,
        work_unit=work_unit,
        refund_account_country=refund_account_country,
    )


def base_modelo_result_disposition(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> ResultDisposition | None:
    """Return the disposition the final-result casilla implies before any operator election.

    Args:
        work_unit: The filing coordinate naming the modelo and its revision.
        revision: The
            :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`
            whose result casilla decides the sign.
        period: The period the disposition is resolved for.
        operation: The generation-pinned authority the casillas are read under.

    Returns:
        The derived or design-fixed disposition, or ``None`` when the modelo's
        layout declares no "Tipo de declaración" header and no fixed one.

    Raises:
        ModeloResultDispositionUncodifiedError: When the layout declares the
            header but the modelo has no codified spec, so any code written
            there would be a guess.
    """
    registry_revision, result_values = result_disposition_values_for_revision(
        work_unit=work_unit,
        revision=revision,
        period=period,
        operation=operation,
    )
    base = derive_result_disposition(work_unit.modelo, result_values, period=period)
    if base is not None:
        return base
    producer_key = FilingProducerKey.FILING_RESULT_DISPOSITION
    if any(
        field.producer_key is producer_key
        for layout in registry_revision.export_layouts
        for record in layout.records
        for field in record.fields
    ):
        raise ModeloResultDispositionUncodifiedError(
            translated_message="errors.refused.refused_modelo_result_disposition_uncodified",
            context={
                "modelo": str(work_unit.modelo),
                "revision_id": registry_revision.id,
                "producer_key": producer_key.value,
            },
            precondition_verdict=registry_defect_verdict("result_disposition_uncodified"),
        )
    return None


def _resolve_elected_disposition(
    base_disposition: ResultDisposition | None,
    *,
    work_unit: WorkUnit,
    workflow_profile: TaxpayerProfile,
    period: Period,
    refund_election: RefundElection,
    payment_election: PaymentElection,
) -> ResultDisposition | None:
    """Apply the one election axis that the computed result makes applicable."""
    if base_disposition is None:
        if payment_election is not PaymentElection.INGRESO:
            raise ModeloPaymentElectionIncompatibleError(
                translated_message="errors.error.error_modelos",
                precondition_verdict=operator_choice_verdict("result_election"),
                context={"modelo": str(work_unit.modelo), "payment_election": payment_election.value},
            )
        if refund_election is not RefundElection.COMPENSAR:
            raise ModeloRefundElectionNotEligibleError(
                translated_message="errors.error.error_modelos",
                precondition_verdict=operator_choice_verdict("result_election"),
                context={"modelo": str(work_unit.modelo), "refund_election": refund_election.value},
            )
        return None
    if base_disposition is ResultDisposition.INGRESO:
        if refund_election is not RefundElection.COMPENSAR:
            raise ModeloRefundElectionNotEligibleError(
                translated_message="errors.error.error_modelos",
                precondition_verdict=operator_choice_verdict("result_election"),
                context={
                    "modelo": str(work_unit.modelo),
                    "base_disposition": base_disposition.value,
                    "refund_election": refund_election.value,
                },
            )
        return _apply_payment_election(work_unit=work_unit, payment_election=payment_election)

    if payment_election is not PaymentElection.INGRESO:
        raise ModeloPaymentElectionIncompatibleError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("result_election"),
            context={
                "modelo": str(work_unit.modelo),
                "base_disposition": base_disposition.value,
                "payment_election": payment_election.value,
            },
        )
    if refund_election is RefundElection.DEVOLVER and base_disposition is not ResultDisposition.COMPENSACION:
        raise ModeloRefundElectionNotEligibleError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("result_election"),
            context={
                "modelo": str(work_unit.modelo),
                "base_disposition": base_disposition.value,
                "refund_election": refund_election.value,
            },
        )
    return _apply_modelo_303_refund_election(
        base_disposition,
        work_unit=work_unit,
        workflow_profile=workflow_profile,
        period=period,
        refund_election=refund_election,
    )


def _apply_payment_election(
    *,
    work_unit: WorkUnit,
    payment_election: PaymentElection,
) -> ResultDisposition:
    """Resolve a positive-result settlement without changing refund/carry policy."""
    if payment_election is PaymentElection.INGRESO:
        return ResultDisposition.INGRESO
    if payment_election is PaymentElection.CUENTA_CORRIENTE:
        raise ModeloPaymentElectionCapabilityRefusedError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("result_election"),
            context={"modelo": str(work_unit.modelo), "payment_election": payment_election.value},
        )
    if not result_disposition_declares(str(work_unit.modelo), ResultDisposition.DOMICILIACION):
        raise ModeloPaymentElectionCapabilityRefusedError(
            translated_message="errors.error.error_modelos",
            precondition_verdict=operator_choice_verdict("result_election"),
            context={"modelo": str(work_unit.modelo), "payment_election": payment_election.value},
        )
    return ResultDisposition.DOMICILIACION


#: The account country whose refunds the diseños settle as an ordinary
#: devolución (``D``). DR303 "Tipo de declaración" note: X is "Devolución por
#: transferencia al extranjero", and its DID note 6 reserves the domestic IBAN
#: form for accounts starting ``ES``.
_DOMESTIC_REFUND_ACCOUNT_COUNTRY = "ES"


def _refund_settlement_channel(
    disposition: ResultDisposition | None,
    *,
    work_unit: WorkUnit,
    refund_account_country: str | None,
) -> ResultDisposition | None:
    """Settle a devolución into a foreign account as ``X`` where the modelo declares it.

    Only the channel changes: ``D`` and ``X`` are both refund dispositions, so
    compensación carry is identical. A modelo whose closed code set has no ``X``
    (or a fixed ``D``, such as modelo 360) keeps ``D`` whatever the account.
    """
    if disposition is not ResultDisposition.DEVOLUCION or refund_account_country is None:
        return disposition
    if refund_account_country == _DOMESTIC_REFUND_ACCOUNT_COUNTRY:
        return disposition
    foreign = ResultDisposition.DEVOLUCION_TRANSFERENCIA_EXTRANJERO
    if not result_disposition_declares(str(work_unit.modelo), foreign):
        return disposition
    return foreign


#: The only country a domiciliación charge account may be held in. Orden
#: EHA/1658/2009 art. 5 bis admits SEPA accounts at non-collaborating entities
#: for some modelos since 2024-02-01, but no revision declares that grounding
#: yet, so a foreign charge account stays capability-refused for every modelo.
_DOMICILIATION_CHARGE_ACCOUNT_COUNTRY = "ES"


def require_admissible_charge_account(*, work_unit: WorkUnit, charge_account: ChargeAccount) -> None:
    """Refuse a domiciliación whose charge account is not a Spanish IBAN.

    Raises:
        ModeloPaymentElectionCapabilityRefusedError: When the charge account's
            IBAN country is not ``ES``. The context names the country only,
            never account material.
    """
    country = charge_account.iban[:2]
    if country == _DOMICILIATION_CHARGE_ACCOUNT_COUNTRY:
        return
    raise ModeloPaymentElectionCapabilityRefusedError(
        translated_message="errors.error.error_modelos",
        precondition_verdict=operator_choice_verdict("result_election"),
        context={
            "modelo": str(work_unit.modelo),
            "payment_election": PaymentElection.DOMICILIACION.value,
            "charge_account_country": country,
        },
    )


def result_disposition_values_for_revision(
    *,
    work_unit: WorkUnit,
    revision: CalculationRevision,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloRevision, Mapping[CasillaId, Decimal]]:
    """Validate a full :class:`CalculationRevision` value map and return result casillas.

    The :class:`WorkUnit` selects the registry snapshot whose
    :class:`ModeloRevision` declares the canonical casilla ids accepted here;
    that registry revision is returned with the values so the caller reads its
    layout from the same snapshot.
    """
    # This deliberately resolves its own snapshot rather than calling
    # resolve_registry_snapshot_for_work_unit directly: that helper resolves on
    # ``work_unit.period``, while this boundary resolves on the
    # caller-supplied ``period``, which the export path threads down for the
    # Modelo 303 refund-election decision. The two are expected to agree and
    # nothing here proves they cannot diverge, so the resolution axis is left
    # as it stands rather than changed silently. The divergence assertion
    # itself (message + exception type) is shared via
    # assert_snapshot_matches_work_unit_revision so the two resolution sites
    # cannot drift in wording or refusal type.
    try:
        snapshot = operation.reading_snapshot(
            str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=period.registry_token,
        )
    except RegistrySnapshotError as exc:
        raise CalculationRegistryUnavailableError(
            translated_message="application.modelo.errors.calculation_registry_snapshot_unresolved",
            context={
                "modelo": str(work_unit.modelo),
                "filing_year": work_unit.filing_year,
                "period": period.registry_token,
            },
            precondition_verdict=registry_input_verdict(
                RegistryInputCondition.AUTHORITY_AVAILABLE,
                facts={"modelo": str(work_unit.modelo), "available": False},
            ),
        ) from exc
    assert_snapshot_matches_work_unit_revision(work_unit, snapshot, period=period)
    _reject_non_revision_casilla_values(
        modelo=str(work_unit.modelo),
        revision_id=snapshot.revision.id,
        casilla_values=revision.casilla_values,
        declared_ids=declared_casilla_ids(snapshot.revision),
        registry_revision=snapshot.revision,
    )
    result_values: dict[CasillaId, Decimal] = {}
    for casilla_id in result_disposition_casilla_ids(str(work_unit.modelo)) or ():
        if casilla_id not in revision.casilla_values:
            continue
        value: Decimal = revision.casilla_values[casilla_id]
        result_values[casilla_id] = value
    return snapshot.revision, result_values


def _reject_non_revision_casilla_values(
    *,
    modelo: str,
    revision_id: RevisionId,
    casilla_values: Mapping[CasillaId, Decimal],
    declared_ids: frozenset[CasillaId],
    registry_revision: ModeloRevision,
) -> None:
    noncanonical_details: list[str] = []
    unknown_ids: list[CasillaId] = []
    for casilla_id in sorted(casilla_values):
        if casilla_id in declared_ids:
            continue
        noncanonical_targets = casilla_noncanonical_reference_targets(registry_revision, casilla_id)
        if noncanonical_targets:
            noncanonical_details.append(format_noncanonical_casilla_reference(casilla_id, noncanonical_targets))
            continue
        unknown_ids.append(casilla_id)

    if noncanonical_details:
        details = "; ".join(noncanonical_details)
        raise ModeloValidationError(
            translated_message="errors.integrity.integrity_cadrumo_core_validation",
            context={"modelo": modelo, "revision_id": revision_id, "casilla_refs": details},
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if unknown_ids:
        unknown = ", ".join(repr(casilla_id) for casilla_id in unknown_ids)
        raise ModeloValidationError(
            translated_message="errors.integrity.integrity_cadrumo_core_validation",
            context={"modelo": modelo, "revision_id": revision_id, "casilla_ids": unknown},
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def _apply_modelo_303_refund_election(
    declaration_type: ResultDisposition,
    *,
    work_unit: WorkUnit,
    workflow_profile: TaxpayerProfile,
    period: Period,
    refund_election: RefundElection,
) -> ResultDisposition:
    """Upgrade a Modelo 303 carry-forward (``C``) to a refund (``D``) per the refund election.

    Two independent paths resolve to devolución (Tipo de declaración ``D``; Ley
    37/1992 art. 116):

    * **Standing REDEME election** — a taxpayer
      inscribed in the Registro de devolución mensual (art. 30 RD 1624/1992) is
      treated as
      requesting devolución for each eligible negative period. The inscription is
      the standing monthly-devolución disposition policy; this flag does not gate
      it.
    * **Per-filing opt-in** — a non-REDEME taxpayer who explicitly elects
      ``DEVOLVER`` requests devolución for the negative *last* filing period of
      the year (the annual liquidación). Outside the last period the only lawful
      disposition is compensación, so an election of ``DEVOLVER`` there is refused
      rather than silently downgraded or silently filed.

    A non-REDEME taxpayer who does not elect ``DEVOLVER`` keeps the carry-forward
    ``C``; every disposition other than a Modelo 303 ``COMPENSACION`` is untouched.
    """
    if work_unit.modelo != form_for_role("iva.periodic") or declaration_type is not ResultDisposition.COMPENSACION:
        return declaration_type

    iva_profile = workflow_profile.iva
    if iva_profile is None:
        raise ModeloProfileReadinessError(
            translated_message="application.modelo.errors.profile_readiness_missing",
            context={
                "modelo": Modelo("303").value,
                "filing_year": period.filing_year,
                "period": period.registry_token,
                "period_words": filing_period_words(period, locale=served_words_language().value),
                "iva_profile_present": False,
            },
            profile_precondition_verdict=profile_facts_verdict(("iva.redeme_enrolled",), modelo="303"),
        )
    redeme = redeme_enrolment_state(iva_profile.redeme_enrolled)
    eligibility = refund_eligibility_for_period(period=period, redeme=redeme)
    # Standing REDEME election: resolve eligible negative periods to devolución,
    # independent of the per-filing flag.
    if redeme is RedemeEnrolmentState.ENROLLED and eligibility.refund_allowed:
        return ResultDisposition.DEVOLUCION

    if refund_election is not RefundElection.DEVOLVER:
        return declaration_type

    # Per-filing opt-in for a non-REDEME taxpayer: only lawful where the shared
    # resolver admits the refund, which outside the year's last filing period
    # needs a stated REDEME inscription. Refuse anything else instead of
    # silently discarding the refund request or silently filing an unlawful
    # refund, and never read an unstated inscription as a no.
    if not eligibility.refund_allowed:
        raise ModeloRefundElectionNotEligibleError(
            translated_message="application.modelo.errors.refund_election_not_eligible",
            context={
                "modelo": Modelo("303").value,
                "filing_year": str(period.filing_year),
                "period": period.registry_token,
                "refund_eligibility": eligibility.outcome.value,
                "refund_eligibility_basis": eligibility.basis.value,
            },
            precondition_verdict=operator_choice_verdict("refund_election_not_eligible"),
        )
    return ResultDisposition.DEVOLUCION


__all__ = [
    "base_modelo_result_disposition",
    "require_admissible_charge_account",
    "resolve_modelo_result_disposition",
]
