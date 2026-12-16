"""Payroll withholding captured from the ledger payment that settled the net salary."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.retencion_observations import RetencionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.withholding_observation_workflow import WithholdingObservationWorkflowAdapter
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.ledger_payment_withholding import (
    LedgerPaymentWithholdingEvidenceError,
    LedgerPaymentWithholdingEvidenceRequest,
    build_ledger_payment_withholding_capture,
    resolve_ledger_payment_transaction,
)
from cadrumo.application.aggregation.tests.ledger_transaction_support import ledger_raw_transaction
from cadrumo.application.aggregation.tests.withholding_filer_profile_support import (
    quarterly_filer_cadence,
    quarterly_filer_cadence_for,
)
from cadrumo.application.aggregation.withholding_observation_service import WithholdingObservationService
from cadrumo.application.aggregation.withholding_producer import WithholdingProducer, WithholdingProducerError
from cadrumo.application.aggregation.withholding_recognition import (
    WithholdingIncomeKind,
    WithholdingRecipientTaxRegime,
    WithholdingRecipientTaxStatus,
    WithholdingRecognitionRule,
)
from cadrumo.core.aggregation import BindingSourceKind, RetencionClave, RetencionScheme
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.domain.calculations.registry.withholding_bindings import WithholdingObservation
from cadrumo.domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.tests.withholding_zero_blocks import zeroed_withholding_blocks

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


def _supported_years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None, "the published authority declares no support envelope"
    return support.years


YEAR = _supported_years()[0]

# One synthetic May payslip of the support floor: 2500.00 gross, 15% IRPF (375.00), and the
# employee's 6.35% Social Security share (158.75) also withheld by the payer,
# so the bank paid 2500.00 - 375.00 - 158.75 = 1966.25.
_GROSS = Decimal("2500.00")
_IRPF = Decimal("375.00")
_EMPLOYEE_SOCIAL_SECURITY = Decimal("158.75")
_NET = _GROSS - _IRPF - _EMPLOYEE_SOCIAL_SECURITY
_PAID_ON = date(YEAR, 5, 30)
_EMPLOYEE_NIF = "00001500M"


def payroll_payment(
    *,
    provider_id: str = f"payroll-{YEAR}-05",
    amount: Decimal = _NET,
    booked_date: date = _PAID_ON,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    currency: str = "EUR",
    value_in_eur: Decimal | None = None,
    lifecycle_state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE,
) -> Transaction:
    raw = ledger_raw_transaction(provider_id, booked_date=booked_date, amount=amount)
    if currency != raw.currency:
        raw = raw.model_copy(update={"currency": currency})
    fields: dict[str, object] = {
        "raw": raw,
        "direction": direction,
        "source_jurisdiction": "ES",
        "group_label": None,
        "lifecycle_state": lifecycle_state,
    }
    if value_in_eur is not None:
        fields["value_in_eur"] = value_in_eur
        fields["fx_rate"] = Decimal("1.08")
    return Transaction.model_validate(fields)


def _annual_detail(transaction: Transaction, *, paid_on: date = _PAID_ON) -> WithholdingObservation:
    return WithholdingObservation(
        source_id=transaction.transaction_id,
        perceptor_tax_id=_EMPLOYEE_NIF,
        perceptor_legal_name="Empleada Sintetica",
        transaction_date=paid_on,
        clave=RetencionClave.from_registry("A"),
        percibido_dinerario=_GROSS,
        retencion_practicada=_IRPF,
        **zeroed_withholding_blocks(),
        base_retenciones=_GROSS,
        porcentaje_retencion=Decimal("15"),
        gastos_deducibles=_EMPLOYEE_SOCIAL_SECURITY,
    )


def ledger_payment_withholding_request(
    transaction: Transaction, **update: object
) -> LedgerPaymentWithholdingEvidenceRequest:
    payload: dict[str, object] = {
        "transaction_id": transaction.transaction_id,
        "scheme": RetencionScheme("rendimientos_trabajo"),
        "recipient_tax_status": WithholdingRecipientTaxStatus.RESIDENT,
        "recipient_tax_regime": WithholdingRecipientTaxRegime.IRPF,
        "payment_event_id": f"payroll-payment-{YEAR}-05",
        "allocation_id": f"payroll-allocation-{YEAR}-05",
        "gross_base": _GROSS,
        "withholding_amount": _IRPF,
        "net_settlement": _NET,
        "idempotency_key": f"payroll-capture-{YEAR}-05",
        "modelo_190_detail": _annual_detail(transaction),
    }
    return LedgerPaymentWithholdingEvidenceRequest.model_validate(payload | update)


def _refusal(transaction: Transaction, request: LedgerPaymentWithholdingEvidenceRequest, *, year: int = YEAR) -> str:
    with pytest.raises(LedgerPaymentWithholdingEvidenceError) as exc_info:
        build_ledger_payment_withholding_capture(
            transaction,
            catalogue_revision_id="a" * 64,
            request=request,
            applicable_year=year,
            cadence=quarterly_filer_cadence(year),
            authority=_pinned_operation(),
        )
    return exc_info.value.refusal_code


@pytest.mark.parametrize("year", _supported_years())
def test_a_payment_in_any_supported_year_captures_for_its_own_quarter(year: int) -> None:
    """Recognition rests on provisions in force across the envelope, so no supported year refuses."""
    transaction = payroll_payment(booked_date=date(year, 5, 30))

    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=year,
        cadence=quarterly_filer_cadence(year),
        authority=_pinned_operation(),
    )

    assert capture.scope.period == Period.from_year_and_code(year, "2T")
    assert capture.command.recognition_evidence.applicable_year == year


def test_ledger_payment_builds_a_work_income_capture_for_its_quarter() -> None:
    """The paying transaction supplies source identity and the dated payment; the terms are declared."""
    transaction = payroll_payment()

    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    command = capture.command
    assert capture.scope.modelo == "111"
    assert capture.scope.period == Period.from_year_and_code(YEAR, "2T")
    assert capture.catalogue_read_revision_id == "a" * 64
    assert command.source_kind is BindingSourceKind.LEDGER_TRANSACTION
    assert command.source_object_id == transaction.transaction_id
    assert command.liability_snapshot.source_revision_id == command.source_revision_id
    assert command.perceptor_nif == _EMPLOYEE_NIF
    assert (command.taxable_base, command.retencion_amount, command.settlement_amount) == (_GROSS, _IRPF, _NET)
    assert (
        command.liability_snapshot.liability_base,
        command.liability_snapshot.liability_withholding,
        command.liability_snapshot.liability_settlement,
    ) == (_GROSS, _IRPF, _NET)
    payment = command.recognition_evidence.payment_or_satisfaction
    assert payment is not None
    assert payment.occurred_on == _PAID_ON
    assert payment.event_id == f"payroll-payment-{YEAR}-05"
    assert command.recognition_evidence.income_kind is WithholdingIncomeKind.WORK


def test_source_revision_is_stable_across_unrelated_catalogue_revisions() -> None:
    """Another ledger write cannot strand this payment behind a false liability conflict."""
    transaction = payroll_payment()
    first = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )
    later = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="b" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )
    corrected = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="b" * 64,
        request=ledger_payment_withholding_request(transaction, gross_base=Decimal("2400.00")),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    assert first.command.source_revision_id == later.command.source_revision_id
    assert corrected.command.source_revision_id != first.command.source_revision_id


def test_settlement_below_gross_less_withholding_is_accepted_and_equality_too() -> None:
    """Employee deductions other than IRPF may lower the net, and an equal net is also valid."""
    exact_net = _GROSS - _IRPF
    transaction = payroll_payment(provider_id="payroll-exact", amount=exact_net)
    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction, net_settlement=exact_net),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    assert capture.command.settlement_amount == Decimal("2125.00")


@pytest.mark.parametrize(
    ("make_transaction", "request_update", "year", "code"),
    (
        (
            partial(payroll_payment, direction=TransactionDirection.INCOMING),
            {},
            YEAR,
            "transaction_not_outgoing_payment",
        ),
        (
            partial(payroll_payment, direction=TransactionDirection.INTERNAL_TRANSFER),
            {},
            YEAR,
            "transaction_not_outgoing_payment",
        ),
        (
            partial(payroll_payment, lifecycle_state=TransactionLifecycleState.ARCHIVED),
            {},
            YEAR,
            "transaction_not_active",
        ),
        (partial(payroll_payment, currency="USD"), {}, YEAR, "payment_eur_amount_unavailable"),
        (partial(payroll_payment, currency="USD", value_in_eur=_NET), {}, YEAR, "payment_currency_not_eur"),
        (payroll_payment, {"withholding_amount": Decimal("2500.01")}, YEAR, "withholding_exceeds_gross_base"),
        (payroll_payment, {"net_settlement": Decimal("2125.01")}, YEAR, "settlement_exceeds_gross_less_withholding"),
        (partial(payroll_payment, amount=Decimal("1966.24")), {}, YEAR, "paid_amount_settlement_mismatch"),
        (
            payroll_payment,
            {"recipient_tax_status": WithholdingRecipientTaxStatus.NONRESIDENT},
            YEAR,
            "recipient_nonresident",
        ),
        (
            payroll_payment,
            {"recipient_tax_status": WithholdingRecipientTaxStatus.UNKNOWN},
            YEAR,
            "recipient_residence_unknown",
        ),
        (payroll_payment, {"recipient_tax_regime": WithholdingRecipientTaxRegime.IRNR}, YEAR, "irnr_unsupported"),
        (
            payroll_payment,
            {"recipient_tax_regime": WithholdingRecipientTaxRegime.UNKNOWN},
            YEAR,
            "unknown_recipient_tax_regime",
        ),
        (partial(payroll_payment, booked_date=date(YEAR + 1, 1, 5)), {}, YEAR, "payment_outside_applicable_year"),
    ),
)
def test_capture_refuses_before_any_command_exists(
    make_transaction: Callable[[], Transaction],
    request_update: dict[str, object],
    year: int,
    code: str,
) -> None:
    """Each unprovable payment or recipient fact refuses with its own stable code."""
    transaction = make_transaction()

    assert _refusal(transaction, ledger_payment_withholding_request(transaction, **request_update), year=year) == code


def test_request_for_another_transaction_is_refused() -> None:
    """A request cannot borrow a different payment's date or amount."""
    transaction = payroll_payment()
    other = payroll_payment(provider_id="payroll-other")

    assert _refusal(transaction, ledger_payment_withholding_request(other)) == "transaction_identity_mismatch"


def test_unknown_transaction_id_is_refused_by_the_catalogue_lookup(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """An id the catalogue does not hold is a refusal, never an empty capture."""
    held = payroll_payment()
    missing = payroll_payment(provider_id="payroll-never-stored")
    catalogue = TransactionCatalogue.from_transactions([held], authority=authority_operation)

    assert resolve_ledger_payment_transaction(catalogue, held.transaction_id) == held
    with pytest.raises(LedgerPaymentWithholdingEvidenceError) as exc_info:
        resolve_ledger_payment_transaction(catalogue, missing.transaction_id)
    assert exc_info.value.refusal_code == "transaction_not_found"


@pytest.mark.parametrize(
    "income_kind",
    (
        WithholdingIncomeKind.PROFESSIONAL,
        WithholdingIncomeKind.URBAN_RENT,
        WithholdingIncomeKind.INVESTMENT_FUND,
    ),
)
def test_request_refuses_income_a_ledger_payment_cannot_prove(income_kind: WithholdingIncomeKind) -> None:
    """A bank payment is never evidence for professional, rent or fund income."""
    transaction = payroll_payment()

    with pytest.raises(ValidationError, match="work or ordinary movable capital income only"):
        ledger_payment_withholding_request(transaction, income_kind=income_kind)


@pytest.mark.parametrize(
    ("request_update", "message"),
    (
        (
            {"exigibility_event_id": "payroll-due", "exigibility_occurred_on": _PAID_ON},
            "work income is recognised when paid and takes no exigibility evidence",
        ),
        ({"perceptor_nif": _EMPLOYEE_NIF}, "work income takes its perceptor from the Modelo 190 annual detail"),
        ({"modelo_190_detail": None}, "work income requires Modelo 190 annual detail"),
    ),
)
def test_payroll_request_refuses_capital_evidence_and_requires_its_annual_detail(
    request_update: dict[str, object],
    message: str,
) -> None:
    """Work income keeps its single perceptor source and its paid-or-satisfied timing."""
    transaction = payroll_payment()

    with pytest.raises(ValidationError, match=message):
        ledger_payment_withholding_request(transaction, **request_update)


def test_payroll_source_revision_keeps_its_liability_fact_set() -> None:
    """Capital support must not re-key payroll captures already stored against this revision."""
    transaction = payroll_payment()
    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    assert capture.command.source_revision_id == content_hash_hex(
        {
            "transaction_id": transaction.transaction_id,
            "currency": "EUR",
            "paid_amount": str(_NET),
            "paid_on": _PAID_ON.isoformat(),
            "gross_base": str(_GROSS),
            "withholding": str(_IRPF),
            "settlement": str(_NET),
            "perceptor_nif": _EMPLOYEE_NIF,
        }
    )


def test_request_refuses_a_caller_authored_recognition_date() -> None:
    """The transport carries the payment reference, never a derived filing coordinate."""
    transaction = payroll_payment()
    payload = ledger_payment_withholding_request(transaction).model_dump(mode="json") | {
        "recognized_on": _PAID_ON.isoformat()
    }

    with pytest.raises(ValidationError, match="recognized_on"):
        LedgerPaymentWithholdingEvidenceRequest.model_validate_json(json.dumps(payload))


def _producer(objects: object) -> WithholdingProducer:
    from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository

    assert isinstance(objects, SecureObjectRepository)
    return WithholdingProducer(
        service=WithholdingObservationService(
            WithholdingObservationWorkflowAdapter(
                objects=objects,
                retenciones=RetencionObservationRepositoryAdapter(objects=objects),
                percepciones=PercepcionObservationRepositoryAdapter(objects=objects),
            )
        )
    )


def test_captured_payment_projects_a_work_retencion_and_its_annual_row(tmp_path: Path) -> None:
    """The shared producer stores one 111 retención and one 190 percepción for the payment."""
    transaction = payroll_payment()
    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        result = _producer(profile.repository).capture(
            capture.command, cadence=quarterly_filer_cadence_for(capture.command), authority=_pinned_operation()
        )
        replay = _producer(profile.repository).capture(
            capture.command, cadence=quarterly_filer_cadence_for(capture.command), authority=_pinned_operation()
        )
        retenciones = RetencionObservationRepositoryAdapter(objects=profile.repository).load_observations(
            "111", Period.from_year_and_code(YEAR, "2T")
        )
        annual = PercepcionObservationRepositoryAdapter(objects=profile.repository).load_annual_source_observations(
            "111", YEAR
        )

    assert result is not None
    assert result.scope == capture.scope
    assert result.recognition.rule is WithholdingRecognitionRule.PAID_OR_SATISFIED
    assert result.recognition.recognized_on == _PAID_ON
    assert replay is not None and replay.mutation.replayed
    assert len(retenciones) == 1
    stored = retenciones[0]
    assert stored.source_kind is BindingSourceKind.LEDGER_TRANSACTION
    assert stored.source_object_id == transaction.transaction_id
    assert stored.scheme == RetencionScheme("rendimientos_trabajo")
    assert (stored.taxable_base, stored.retencion_amount, stored.accrued_on) == (_GROSS, _IRPF, _PAID_ON.isoformat())
    assert len(annual) == 1
    assert annual[0].clave == RetencionClave.from_registry("A")
    assert annual[0].source_allocation_id == f"payroll-allocation-{YEAR}-05"


def test_non_work_scheme_is_refused_by_the_shared_producer(tmp_path: Path) -> None:
    """The producer, not this builder, owns the scheme-to-income table."""
    transaction = payroll_payment()
    capture = build_ledger_payment_withholding_capture(
        transaction,
        catalogue_revision_id="a" * 64,
        request=ledger_payment_withholding_request(transaction, scheme=RetencionScheme("actividades_profesionales")),
        applicable_year=YEAR,
        cadence=quarterly_filer_cadence(YEAR),
        authority=_pinned_operation(),
    )

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        with pytest.raises(WithholdingProducerError) as exc_info:
            _producer(profile.repository).capture(
                capture.command, cadence=quarterly_filer_cadence_for(capture.command), authority=_pinned_operation()
            )
        stored = RetencionObservationRepositoryAdapter(objects=profile.repository).load_observations(
            "111", Period.from_year_and_code(YEAR, "2T")
        )

    assert exc_info.value.refusal_code == "scheme_income_kind_mismatch"
    assert stored == ()
