"""The stored payer-fact answers decide every fact as resolving the invoices would, and are never stale-as-current.

Each test runs against the encrypted SQL store and the real invoice source
resolver. After every kind of invoice write, a profile edit, a store adoption
and another authority generation, the stored answers must read as not current
until a refresh, and a refresh must store exactly what a live resolution of
the invoices gives, deciding every payer fact of every supported filing year
the same way.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath

from .....application.overview.applicability_evidence import derive_ledger_payer_facts, loaded_invoice_source_ports
from .....application.overview.payer_fact_answers import (
    StoredPayerFactAnswers,
    compute_payer_fact_answers,
    current_payer_fact_answers,
    derivation_of,
    refresh_payer_fact_answers,
    stale_reason,
)
from .....domain.calculations.registry.applicability_models import LedgerPayerFactDerivation
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from .....domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from .....domain.iva.schema import InvoiceKind
from .....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ...storage.envelope.contract import Envelope
from ...storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..invoices import InvoiceCatalogueRepository
from ..payer_fact_answers import PayerFactAnswerRepository, payer_fact_answers_object_key

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("operation")]

_THRESHOLD_FACT = "exceeds_third_party_threshold"


def _filing_year(operation: PinnedAuthorityOperation) -> int:
    """A supported filing year that has ended by the reads below."""
    return operation.supported_filing_years().horizon - 1


def _invoice(year: int, number: str, *, tax_id: str, base: str, iva: str, kind: InvoiceKind) -> Invoice:
    """A domestic invoice at 21 % whose gross total is what Modelo 347 sums for its counterparty."""
    issued_at = date(year, 6, 10)
    base_total, iva_total = Decimal(base), Decimal(iva)
    grand_total = base_total + iva_total
    return Invoice(
        invoice_id=derive_invoice_id(
            kind=kind,
            invoice_number=number,
            issued_at=issued_at,
            counterparty_tax_id=tax_id,
            currency="EUR",
            grand_total=grand_total,
        ),
        kind=kind,
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_number=number,
        issued_at=issued_at,
        counterparty_name="CONTRAPARTE SL",
        counterparty_tax_id=tax_id,
        counterparty_country="ES",
        base_total=base_total,
        iva_total=iva_total,
        grand_total=grand_total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Operacion interior",
                quantity=Decimal("1"),
                unit_price=base_total,
                subtotal=base_total,
                iva_rate=IvaRate.from_registry("RATE_21"),
                iva_amount=iva_total,
            ),
        ),
        payment_status=PaymentStatus.PAID,
    )


# 2.483,53 + 21 % = 3.005,07, one cent above the floor; 1.652,89 + 21 % = 2.000,00, below it.
def _above_floor(year: int, number: str) -> Invoice:
    return _invoice(year, number, tax_id="B00015057", base="2483.53", iva="521.54", kind=InvoiceKind.ISSUED)


def _below_floor(year: int, number: str) -> Invoice:
    return _invoice(year, number, tax_id="B00015016", base="1652.89", iva="347.11", kind=InvoiceKind.RECEIVED)


def _record(operation: PinnedAuthorityOperation, bucket_id: str, *extra: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=bucket_id,
        facts=persona_facts_beneath((UserProfileFact(path="identity.tax_id", value="X0001500M"), *extra)),
        setup_state=ProfileSetupState.COMPLETE,
    )


def _live(
    repo: InvoiceCatalogueRepository, record: UserProfileRecord, operation: PinnedAuthorityOperation
) -> StoredPayerFactAnswers:
    catalogue, revision = repo.load_revisioned(operation=operation)
    return compute_payer_fact_answers(
        loaded_invoice_source_ports(catalogue), invoice_revision=revision, record=record, operation=operation
    )


def _refresh(
    store: PayerFactAnswerRepository,
    repo: InvoiceCatalogueRepository,
    record: UserProfileRecord,
    operation: PinnedAuthorityOperation,
) -> bool:
    return refresh_payer_fact_answers(store=store, invoices=repo, load_record=lambda: record, operation=operation)


def _assert_decides_as_live(
    store: PayerFactAnswerRepository,
    repo: InvoiceCatalogueRepository,
    record: UserProfileRecord,
    operation: PinnedAuthorityOperation,
) -> StoredPayerFactAnswers:
    """The stored answers are current, equal a live resolution, and decide every year's facts as it does."""
    current = current_payer_fact_answers(
        store, operation=operation, record=record, invoice_revision=repo.load_revision()
    )
    assert current is not None
    assert current == _live(repo, record, operation)
    ports = loaded_invoice_source_ports(repo.load(operation=operation))
    today = date(operation.supported_filing_years().horizon + 1, 3, 1)
    for year in operation.supported_filing_years().years:
        live = derive_ledger_payer_facts(
            year, bucket_id=record.profile_id, invoice_source_ports=ports, operation=operation, today=today
        )
        stored = derive_ledger_payer_facts(
            year,
            bucket_id=record.profile_id,
            invoice_source_ports=ports,
            operation=operation,
            today=today,
            stored_answers=current.years[year],
        )
        assert stored == live, year
    return current


def _threshold(answers: StoredPayerFactAnswers, year: int) -> LedgerPayerFactDerivation:
    return derivation_of(answers.years[year][_THRESHOLD_FACT], year_ended=True)


def _insert(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del profile
    repo.insert_with_secure_object_writes((_above_floor(year, "V-NEW"),), (), operation=operation)


def _save(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del profile
    current = repo.load(operation=operation)
    kept = {key: invoice for key, invoice in current.invoices.items() if invoice.invoice_number != "V-1"}
    repo.save(
        InvoiceCatalogue(invoices={**kept, _above_floor(year, "V-NEW").invoice_id: _above_floor(year, "V-NEW")}),
        operation=operation,
    )


def _mutate(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del profile, year

    def drop_sale(catalogue: InvoiceCatalogue) -> InvoiceCatalogue:
        return InvoiceCatalogue(
            invoices={key: invoice for key, invoice in catalogue.invoices.items() if invoice.invoice_number != "V-1"}
        )

    repo.mutate(drop_sale, operation=operation)


def _save_with_writes(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del profile
    catalogue, revision = repo.load_revisioned(operation=operation)
    added = _above_floor(year, "V-NEW")
    repo.save_with_secure_object_writes(
        InvoiceCatalogue(invoices={**catalogue.invoices, added.invoice_id: added}),
        expected_revision_id=revision,
        extra_writes=(),
        operation=operation,
    )


def _guarded_rows(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del year
    opened = next(
        invoice for invoice in repo.load(operation=operation).invoices.values() if invoice.invoice_number == "V-1"
    )
    changed = opened.model_copy(update={"payment_status": PaymentStatus.PENDING})
    profile.repository.apply_batch(repo.guarded_row_writes((opened,), (changed,), operation=operation))


def _remove(
    repo: InvoiceCatalogueRepository, profile: TestRuntimeProfile, year: int, operation: PinnedAuthorityOperation
) -> None:
    del profile, year
    opened = next(
        invoice for invoice in repo.load(operation=operation).invoices.values() if invoice.invoice_number == "V-1"
    )
    repo.remove_with_secure_object_writes(opened, (), operation=operation)


@pytest.mark.parametrize(
    "write",
    [_insert, _save, _mutate, _save_with_writes, _guarded_rows, _remove],
    ids=["insert", "save", "mutate", "save_with_secure_object_writes", "guarded_row_writes", "remove"],
)
def test_every_invoice_write_makes_the_stored_answers_stale_until_a_refresh_stores_the_live_ones(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    write: Callable[[InvoiceCatalogueRepository, TestRuntimeProfile, int, PinnedAuthorityOperation], None],
) -> None:
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes(
            (_above_floor(year, "V-1"), _below_floor(year, "C-1")), (), operation=operation
        )
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        assert _refresh(store, repo, record, operation)
        before = _assert_decides_as_live(store, repo, record, operation)
        assert _threshold(before, year) is LedgerPayerFactDerivation.DERIVED_YES

        write(repo, profile, year, operation)

        assert (
            stale_reason(store.read(), operation=operation, record=record, invoice_revision=repo.load_revision())
            == "the invoices changed since"
        )
        assert (
            current_payer_fact_answers(store, operation=operation, record=record, invoice_revision=repo.load_revision())
            is None
        )
        assert _refresh(store, repo, record, operation)
        _assert_decides_as_live(store, repo, record, operation)
        assert not _refresh(store, repo, record, operation)


def test_a_write_that_changes_a_verdict_is_reflected_once_refreshed(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Removing the only sale above the floor turns the year's derived yes into a derived no."""
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes(
            (_above_floor(year, "V-1"), _below_floor(year, "C-1")), (), operation=operation
        )
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        _refresh(store, repo, record, operation)
        _remove(repo, profile, year, operation=operation)
        _refresh(store, repo, record, operation)
        after = _assert_decides_as_live(store, repo, record, operation)
        assert _threshold(after, year) is LedgerPayerFactDerivation.DERIVED_NO


def test_a_profile_edit_makes_the_stored_answers_stale(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes((_above_floor(year, "V-1"),), (), operation=operation)
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        _refresh(store, repo, record, operation)
        edited = _record(
            operation,
            profile.bucket_id,
            UserProfileFact(path="obligations.third_party_transactions_above_347_threshold", value=True),
        )

        assert (
            stale_reason(store.read(), operation=operation, record=edited, invoice_revision=repo.load_revision())
            == "the profile changed since"
        )
        assert _refresh(store, repo, edited, operation)
        _assert_decides_as_live(store, repo, edited, operation)


def test_answers_of_another_authority_generation_are_stale(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes((_above_floor(year, "V-1"),), (), operation=operation)
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        _refresh(store, repo, record, operation)
        stored = store.read()
        assert stored is not None
        store.store(dataclasses.replace(stored, logical_generation=f"{stored.logical_generation}-earlier"))

        assert (
            stale_reason(store.read(), operation=operation, record=record, invoice_revision=repo.load_revision())
            == "another authority generation"
        )
        assert _refresh(store, repo, record, operation)
        _assert_decides_as_live(store, repo, record, operation)


def test_adopting_a_store_held_as_one_document_is_answered_as_live(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A store written before invoices had rows is adopted, then answered; adopting it again keeps them current."""
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        invoices = (_above_floor(year, "V-1"), _below_floor(year, "C-1"))
        envelope = Envelope[InvoiceCatalogue](
            schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
            written_at=datetime(year, 1, 2, tzinfo=UTC),
            classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
            payload=InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}),
        )
        profile.repository.save(
            namespace=INVOICE_CATALOGUE_NAMESPACE.namespace,
            object_key=INVOICE_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
            schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
        )
        repo = InvoiceCatalogueRepository()
        repo.adopt_stored_layout(operation=operation)
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        assert _refresh(store, repo, record, operation)
        _assert_decides_as_live(store, repo, record, operation)

        InvoiceCatalogueRepository().adopt_stored_layout(operation=operation)

        assert not _refresh(store, repo, record, operation)
        _assert_decides_as_live(store, repo, record, operation)


def test_the_answers_are_stored_only_encrypted(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """The object holds the answers under the profile key; its stored bytes do not carry them in the clear."""
    year = _filing_year(operation)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes((_above_floor(year, "V-1"),), (), operation=operation)
        store = PayerFactAnswerRepository(profile.repository, profile.bucket_id)
        record = _record(operation, profile.bucket_id)
        _refresh(store, repo, record, operation)
        stored = store.read()
        assert stored is not None
        assert PayerFactAnswerRepository(profile.repository, profile.bucket_id).read() == stored

        database = profile.repository._engine.url.database
        assert database is not None
        raw = Path(database).read_bytes()
        assert _THRESHOLD_FACT.encode() not in raw
        assert stored.invoice_revision.encode() not in raw
        assert payer_fact_answers_object_key(profile.bucket_id).encode() not in raw
