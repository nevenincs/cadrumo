"""Kept ledger readiness outcomes equal the canonical check after every kind of change, over real encrypted storage.

A period's readiness report is kept after it is checked and served while
nothing it read has moved. These tests keep a report for several periods of a
real bucket, change the bucket the ways an operator can (a new movement, an
edit, a split, a catalogue save, an invoice link, an invoice write, a profile
edit, a store adoption, another authority generation), and then require:

- every kept report a read would still serve equals what the canonical check
  computes now;
- the change made stale exactly the periods it could reach: a movement in one
  quarter leaves the other quarters current, while an invoice, the profile or
  the authority reach every period;
- the refresh run after a settled write checks again only what went stale and
  leaves every kept period current and equal to the check;
- the counts read from the plain codes equal the counts of the check.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ...application.ledger.action_ports import LedgerActionPorts
from ...application.ledger.actions_manual import link_manual_transaction_invoice
from ...application.ledger.actions_split_merge import split_transaction
from ...application.ledger.manual_update import update_manual_transaction_fields
from ...application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionPatch, SplitChildCommand
from ...application.ledger.preflight import (
    LedgerPreflightIssueReason,
    LedgerPreflightReport,
    bucket_profile_record,
    preflight_ledger_tax_readiness,
    served_preflight_language,
)
from ...application.ledger.readiness_outcomes import (
    ReadinessOutcomeStore,
    readiness_inputs,
    readiness_report,
    readiness_state,
    refresh_kept_readiness,
    stored_readiness_report,
)
from ...application.ledger.state_counts import read_ledger_readiness_counts
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.ledger.whole_ledger_readiness import kept_movements_to_fix, tallied_readiness_periods
from ...application.user_profile.profile_record_repository import ProfileRecordRepository
from ...core.identity.transaction_ids import PERIOD_ISSUE_ANCHOR
from ...core.period import Period
from ...domain.buckets.event import BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.user_profile.values import UserProfileFact
from ..ledger_action_composition import compose_ledger_action_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "77777777-7777-4777-8777-777777777777"
_ACTOR = "ledger-readiness-outcomes"
#: A supported year with a supported year after it, both read from the published envelope.
_YEAR = filing_year_envelope().horizon - 1
_NEXT = _YEAR + 1
_Q1 = Period.from_year_and_code(_YEAR, "1T")
_Q2 = Period.from_year_and_code(_YEAR, "2T")
_Q4 = Period.from_year_and_code(_YEAR, "4T")
_ANNUAL = Period.from_year_and_code(_YEAR, "0A")
_NEXT_Q1 = Period.from_year_and_code(_NEXT, "1T")
_PERIODS: tuple[Period, ...] = (_Q1, _Q2, _Q4, _ANNUAL, _NEXT_Q1)


@dataclass(frozen=True)
class _Bucket:
    profile: TestRuntimeProfile
    q1_row: str
    q4_row: str


def _manual(booked: date, amount: str, description: str) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=_BUCKET,
        booked_date=booked,
        amount=Decimal(amount),
        direction=TransactionDirection.OUTGOING,
        counterparty="Proveedor Sintetico SL",
        description=description,
        actor=_ACTOR,
    )


def _ports(operation: PinnedAuthorityOperation) -> LedgerActionPorts:
    return compose_ledger_action_ports(bucket_id=_BUCKET, operation=operation)


def _store(ports: LedgerActionPorts) -> ReadinessOutcomeStore:
    store = ports.readiness_store
    assert store is not None, "the composed ledger ports must keep readiness outcomes"
    return store


def _live(ports: LedgerActionPorts, period: Period) -> LedgerPreflightReport:
    return preflight_ledger_tax_readiness(
        bucket_id=_BUCKET,
        period=period,
        transaction_repository=ports.transaction_repository,
        usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
        invoice_reader=ports.invoice_repository,
        operation=ports.operation,
    )


def _kept(ports: LedgerActionPorts, period: Period) -> LedgerPreflightReport | None:
    store = _store(ports)
    return stored_readiness_report(
        store, period, state=readiness_state(store, bucket_id=_BUCKET, operation=ports.operation)
    )


def _keep_every_period(operation: PinnedAuthorityOperation) -> None:
    ports = _ports(operation)
    for period in _PERIODS:
        report, kept = readiness_report(
            ports.readiness_store,
            period,
            bucket_id=_BUCKET,
            operation=operation,
            check=lambda period=period: _live(ports, period),
        )
        assert report == _live(ports, period)
        del kept
    assert all(_kept(ports, period) is not None for period in _PERIODS), "every period must be kept once checked"


@pytest.fixture
def bucket(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> Iterator[_Bucket]:
    """A real bucket with movements in two quarters and the next year, every period kept."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        q1 = create_manual_transaction(
            _manual(date(_YEAR, 2, 10), "40.00", "first quarter"),
            ports=_ports(authority_operation),
            operation=authority_operation,
        )
        q4 = create_manual_transaction(
            _manual(date(_YEAR, 11, 10), "100.00", "fourth quarter"),
            ports=_ports(authority_operation),
            operation=authority_operation,
        )
        create_manual_transaction(
            _manual(date(_NEXT, 3, 1), "25.00", "next year"),
            ports=_ports(authority_operation),
            operation=authority_operation,
        )
        _keep_every_period(authority_operation)
        yield _Bucket(profile=profile, q1_row=q1.ref.transaction_id, q4_row=q4.ref.transaction_id)


def _invoice(issued: date, number: str) -> Invoice:
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": InvoiceKind.RECEIVED,
            "bucket_id": _BUCKET,
            "invoice_number": number,
            "issued_at": issued,
            "counterparty_name": "Proveedor Sintetico SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "payment_status": PaymentStatus.PAID,
            "lines": (
                InvoiceLine(
                    description="Servicio sintetico",
                    quantity=Decimal("1"),
                    unit_price=Decimal("100.00"),
                    subtotal=Decimal("100.00"),
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=Decimal("21.00"),
                ),
            ),
        }
    )


def _store_invoice(invoice: Invoice, *, operation: PinnedAuthorityOperation) -> None:
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET)
    current = repository.load(operation=operation)
    repository.save(InvoiceCatalogue(invoices={**current.invoices, invoice.invoice_id: invoice}), operation=operation)


def _assert_kept_equal_live(ports: LedgerActionPorts) -> set[Period]:
    """Require every kept report a read would serve to equal the check now; return the periods served kept."""
    current: set[Period] = set()
    for period in _PERIODS:
        kept = _kept(ports, period)
        if kept is not None:
            assert kept == _live(ports, period), f"a kept report for {period} differs from the check"
            current.add(period)
    return current


def _assert_refresh_restores(ports: LedgerActionPorts, stale: set[Period]) -> None:
    store = _store(ports)
    refreshed = refresh_kept_readiness(
        store, bucket_id=_BUCKET, operation=ports.operation, check=lambda period: _live(ports, period)
    )
    assert {Period.from_year_and_code(int(token[:4]), token[5:]) for token in refreshed} == stale, (
        "the refresh checks again exactly the periods that went stale"
    )
    for period in _PERIODS:
        kept = _kept(ports, period)
        assert kept is not None, f"{period} must be current after the refresh"
        assert kept == _live(ports, period)
    _assert_counts(ports)


def _assert_counts(ports: LedgerActionPorts) -> None:
    store = _store(ports)
    state = readiness_state(store, bucket_id=_BUCKET, operation=ports.operation)
    for periods in ((_Q4,), (_ANNUAL,), (_ANNUAL, _NEXT_Q1)):
        counts = read_ledger_readiness_counts(store, periods, state=state)
        assert counts is not None
        reports = [_live(ports, period) for period in periods]
        assert counts.checked == sum(report.checked_transaction_count for report in reports)
        assert counts.issues == sum(len(report.issues) for report in reports)
        assert counts.to_fix == len(
            {
                issue.transaction_id
                for report in reports
                for issue in report.issues
                if issue.reason is not LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION
                and issue.transaction_id != PERIOD_ISSUE_ANCHOR
            }
        )


type _Write = Callable[[_Bucket, PinnedAuthorityOperation], None]


def _create_in_q2(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    del bucket
    create_manual_transaction(
        _manual(date(_YEAR, 5, 20), "60.00", "second quarter"), ports=_ports(operation), operation=operation
    )


def _edit_q4(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    update_manual_transaction_fields(
        bucket_id=_BUCKET,
        transaction_id=bucket.q4_row,
        patch=ManualLedgerTransactionPatch(description="fourth quarter, edited"),
        actor=_ACTOR,
        source_command="aeat app ledger edit",
        ports=_ports(operation),
        occurred_at=datetime(_NEXT, 2, 3, 10, 0, tzinfo=UTC),
    )


def _split_q4(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    split_transaction(
        bucket_id=_BUCKET,
        transaction_id=bucket.q4_row,
        children=(
            SplitChildCommand(amount=Decimal("70.00"), description="slice a"),
            SplitChildCommand(amount=Decimal("30.00"), description="slice b"),
        ),
        actor=_ACTOR,
        ports=_ports(operation),
        occurred_at=datetime(_NEXT, 2, 4, 10, 0, tzinfo=UTC),
    )


def _move_q1_to_q4(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    update_manual_transaction_fields(
        bucket_id=_BUCKET,
        transaction_id=bucket.q1_row,
        patch=ManualLedgerTransactionPatch(booked_date=date(_YEAR, 12, 1)),
        actor=_ACTOR,
        source_command="aeat app ledger edit",
        ports=_ports(operation),
        occurred_at=datetime(_NEXT, 2, 5, 10, 0, tzinfo=UTC),
    )


def _save_catalogue(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    del bucket
    repository = TransactionCatalogueRepository(bucket_id=_BUCKET)
    repository.save(every_transaction(repository, operation=operation), operation=operation)


def _adopt(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    del bucket
    TransactionCatalogueRepository(bucket_id=_BUCKET).adopt_stored_layout(operation=operation)


def _link_q1(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    invoice = _invoice(date(_YEAR, 2, 5), "SINT-0001")
    _store_invoice(invoice, operation=operation)
    link_manual_transaction_invoice(
        bucket_id=_BUCKET,
        transaction_id=bucket.q1_row,
        invoice_id=invoice.invoice_id,
        actor=_ACTOR,
        ports=_ports(operation),
        occurred_at=datetime(_NEXT, 2, 6, 10, 0, tzinfo=UTC),
        operation=operation,
    )


def _write_invoice(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    del bucket
    _store_invoice(_invoice(date(_YEAR, 6, 1), "SINT-0002"), operation=operation)


def _edit_profile(bucket: _Bucket, operation: PinnedAuthorityOperation) -> None:
    del bucket
    repository = ProfileRecordRepository.for_current_session(
        _BUCKET, profile_decode_context=operation.profile_decode_context()
    )
    record = repository.load(_BUCKET)
    repository.apply_fact_changes(
        _BUCKET,
        facts=(*record.facts, UserProfileFact(path="identity.tax_id", value="00000000T")),
        expected_revision=record.record_revision,
        expected_content_digest=record.content_digest,
        event_type=BucketEventType.CENSO_APPLIED,
        event_payload={"adopted_count": "1", "divergence_count": "0"},
    )


_EVERY = frozenset(_PERIODS)

#: Each change, and the periods it makes stale: stated from the filing months
#: it touches, or every period when it reaches beyond the movements.
_CHANGES: dict[str, tuple[_Write, frozenset[Period] | None]] = {
    "create": (_create_in_q2, frozenset({_Q2, _ANNUAL})),
    "edit": (_edit_q4, frozenset({_Q4, _ANNUAL})),
    "split": (_split_q4, frozenset({_Q4, _ANNUAL})),
    "move between quarters": (_move_q1_to_q4, frozenset({_Q1, _Q4, _ANNUAL})),
    "catalogue save": (_save_catalogue, None),
    "upgrade": (_adopt, None),
    "invoice link": (_link_q1, _EVERY),
    "invoice write": (_write_invoice, _EVERY),
    "profile edit": (_edit_profile, _EVERY),
}


@pytest.mark.parametrize("change", tuple(_CHANGES))
def test_kept_outcomes_equal_the_check_after_each_change(
    bucket: _Bucket, authority_operation: PinnedAuthorityOperation, change: str
) -> None:
    """A change leaves every period it cannot reach current and equal to the check, and the refresh mends the rest."""
    write, expected_stale = _CHANGES[change]
    write(bucket, authority_operation)
    ports = _ports(authority_operation)
    current = _assert_kept_equal_live(ports)
    stale = set(_PERIODS) - current
    if expected_stale is not None:
        assert stale == expected_stale, f"{change} made {sorted(map(str, stale))} stale"
    _assert_refresh_restores(ports, stale)


def test_another_authority_generation_serves_no_kept_outcome(
    bucket: _Bucket, authority_operation: PinnedAuthorityOperation
) -> None:
    """An outcome computed under one generation is never served under another."""
    del bucket
    ports = _ports(authority_operation)
    store = _store(ports)
    state = readiness_state(store, bucket_id=_BUCKET, operation=authority_operation)
    other = replace(
        state,
        inputs=readiness_inputs(
            logical_generation="f" * 64,
            revisions=state.revisions,
            record=bucket_profile_record(_BUCKET, operation=authority_operation),
            language=served_preflight_language().value,
        ),
    )
    assert other.inputs != state.inputs
    for period in _PERIODS:
        assert stored_readiness_report(store, period, state=other) is None, f"{period} was served across generations"
    assert _assert_kept_equal_live(ports) == set(_PERIODS)


def test_an_unrecorded_ledger_step_makes_every_period_stale(
    bucket: _Bucket, authority_operation: PinnedAuthorityOperation
) -> None:
    """A write of the ledger store that records no change is never read as touching nothing."""
    from ...adapters.persistence.storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
    from ...core.secure_object_write import SecureObjectWrite

    bucket.profile.repository.apply_batch(
        (
            SecureObjectWrite(
                namespace=TRANSACTION_CATALOGUE_NAMESPACE.namespace,
                object_key="unrecorded-step",
                classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
                schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
                written_at=datetime(_NEXT, 2, 7, tzinfo=UTC),
                payload=b"{}",
            ),
        )
    )
    ports = _ports(authority_operation)
    assert all(_kept(ports, period) is None for period in _PERIODS)


def test_the_refresh_keeps_every_year_the_ledger_holds_movements_in_though_none_was_kept(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The refresh a sign-in starts keeps each tallied year's outcome, so Home's count needs no live check."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET):
        create_manual_transaction(
            _manual(date(_YEAR, 2, 10), "40.00", "first"),
            ports=_ports(authority_operation),
            operation=authority_operation,
        )
        create_manual_transaction(
            _manual(date(_NEXT, 3, 1), "25.00", "next year"),
            ports=_ports(authority_operation),
            operation=authority_operation,
        )
        ports = _ports(authority_operation)
        tallied = tallied_readiness_periods(ports, operation=authority_operation)
        assert tallied is not None, "the store's tally must be complete"
        next_annual = Period.from_year_and_code(_NEXT, "0A")
        assert set(tallied) == {_ANNUAL, next_annual}
        assert all(_kept(ports, period) is None for period in tallied)
        assert kept_movements_to_fix(bucket_id=_BUCKET, ports=ports) is None

        refreshed = refresh_kept_readiness(
            _store(ports),
            bucket_id=_BUCKET,
            operation=authority_operation,
            check=lambda period: _live(ports, period),
            also=tallied,
        )

        assert {Period.from_year_and_code(int(token[:4]), token[5:]) for token in refreshed} == set(tallied)
        for period in tallied:
            assert _kept(ports, period) == _live(ports, period)
        assert kept_movements_to_fix(bucket_id=_BUCKET, ports=ports) is not None
