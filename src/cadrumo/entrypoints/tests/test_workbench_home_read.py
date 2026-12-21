"""The ``workbench.home`` read serves exactly the Home the workbench generation carries.

Home was the ``home`` zone of the full generation; the Home read captures only
what that zone renders. These cases seed one real registered profile with
synthetic ledger rows and invoices, read Home both ways through the secure
composition the runtime host uses, and compare the public results. The Home
read is then submitted through the composed supervisor, so its registration,
executor, access resolution and paged release are exercised as the desktop
uses them.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import FrameType
from typing import Final
from uuid import UUID

import pytest
from sqlalchemy import text
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.profile.payer_fact_answers import PayerFactAnswerRepository
from ...adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from ...application.ledger.whole_ledger_readiness import kept_movements_to_fix, ledger_movements_to_fix
from ...application.modelo.profile_export_binding import resolve_export_identity
from ...application.operations.composition import OperationComposedServices
from ...application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...application.operations.models import OperationIdentity, OperationRequest
from ...application.operations.registry import OperationRegistry
from ...application.overview.home import HomeAccountSession, HomeSessionPosture
from ...application.overview.payer_fact_answers import refresh_payer_fact_answers
from ...application.user_profile.profile_record_repository import ProfileRecordRepository
from ...application.user_profile.tests.persona_profile_facts import persona_profile_facts
from ...application.workbench_capture_memory import WorkbenchCaptureMemory, WorkbenchCaptureMemoryOwner
from ...application.workbench_generation_home_operation import (
    HomeGenerationState,
    WorkbenchHomeOperationProjection,
    WorkbenchHomeOperationRequest,
    project_workbench_home,
)
from ...application.workbench_generation_identity import WORKBENCH_HOME_OPERATION_DEFINITION_ID
from ...application.workbench_generation_projection import project_workbench_generation
from ...core.config import load_settings, override_settings
from ...core.external_constants import OutputLanguage
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..ledger_action_composition import compose_ledger_action_ports
from ..operation_composition import build_production_operation_registry
from ..workbench_generation_composition import (
    compose_secure_stored_answers_refresh,
    compose_secure_workbench_generation_provider,
    compose_secure_workbench_home_reader,
)
from .registered_executor_case_support import OperationRuntimeCloseWitness, conformance_operation_runtime

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.serial, pytest.mark.hex_entrypoint]

_PERSONA: Final = "autonomo-fontanero"
_ROWS_PER_YEAR: Final = 24
_INVOICES_PER_YEAR: Final = 4
#: One row in four is left for review and one in eleven is archived, so the
#: counts Home shows separate active pending rows from every stored row.
_PENDING_EVERY: Final = 4
_ARCHIVED_EVERY: Final = 11
_ACTOR_REF: Final = "test:workbench-home-read"
_EXPIRES_AT: Final = datetime(_HORIZON + 1, 1, 1, tzinfo=UTC)


def _session() -> HomeAccountSession:
    return HomeAccountSession(posture=HomeSessionPosture.ACTIVE, profile_label="home read case", expires_at=_EXPIRES_AT)


def _transaction(idx: int, booked: date) -> Transaction:
    base = Decimal(100 + idx % 37).quantize(Decimal("0.01"))
    iva = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    raw = RawTransaction(
        provider_transaction_id=f"home-read-row-{idx:05d}",
        booked_date=booked,
        value_date=booked,
        amount=base + iva,
        currency="EUR",
        counterparty=f"Proveedor Sintetico {idx % 7} SL",
        description=f"home read row {idx}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="e" * 64,
            source_row_index=idx + 1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(booked.year, booked.month, booked.day, 12, 0, tzinfo=UTC),
            provider_name="home read synthetic provider",
        ),
        raw_fields={"Concepto": f"row {idx}"},
    )
    lifecycle = TransactionLifecycleState.ARCHIVED if idx % _ARCHIVED_EVERY == 0 else TransactionLifecycleState.ACTIVE
    if idx % _PENDING_EVERY == 0:
        return Transaction.model_validate(
            {
                "raw": raw,
                "direction": TransactionDirection.OUTGOING,
                "group_label": None,
                "source_jurisdiction": "ES",
                "business_classification": BusinessClassification.NOT_YET_PROCESSED,
                "business_pct": None,
                "purchase_invoice_evidence_id": None,
                "lifecycle_state": lifecycle,
            }
        )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING if idx % 3 else TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "business_pct": None,
            "purchase_invoice_evidence_id": None,
            "category_id": "material_oficina",
            "taxable_base": base,
            "iva_rate": Decimal("0.21"),
            "iva_amount": iva,
            "lifecycle_state": lifecycle,
            "classified_at": datetime(booked.year, booked.month, booked.day, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        }
    )


def _invoice(idx: int, year: int, bucket_id: str) -> Invoice:
    base = Decimal(250 + idx * 13).quantize(Decimal("0.01"))
    iva = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    return Invoice.model_validate(
        {
            "kind": InvoiceKind.RECEIVED if idx % 2 else InvoiceKind.ISSUED,
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": bucket_id,
            "invoice_number": f"HOME-READ-{year}-{idx:03d}",
            "issued_at": date(year, 1 + idx % 9, 1 + idx % 27),
            "counterparty_name": f"Contraparte Sintetica {idx % 5} SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": base,
            "iva_total": iva,
            "grand_total": base + iva,
            "currency": "EUR",
            "payment_status": PaymentStatus.PAID,
            "lines": (
                InvoiceLine(
                    description=f"Servicio sintetico {idx}",
                    quantity=Decimal("1"),
                    unit_price=base,
                    subtotal=base,
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=iva,
                ),
            ),
        }
    )


def _seed(bucket_id: str, *, operation: PinnedAuthorityOperation) -> None:
    envelope = filing_year_envelope()
    years = range(envelope.horizon - 2, envelope.horizon + 1)
    rows: list[Transaction] = []
    for year in years:
        for offset in range(_ROWS_PER_YEAR):
            rows.append(_transaction(len(rows), date(year, 1 + offset % 12, 1 + offset % 27)))
    TransactionCatalogueRepository(bucket_id=bucket_id).save(
        TransactionCatalogue.from_transactions(rows, authority=operation), operation=operation
    )
    invoices = [_invoice(idx, year, bucket_id) for year in years for idx in range(_INVOICES_PER_YEAR)]
    InvoiceCatalogueRepository(bucket_id=bucket_id).save(
        InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}), operation=operation
    )


@dataclass(frozen=True, slots=True)
class _HomeWorld:
    services: OperationComposedServices
    registry: OperationRegistry
    profile_id: UUID
    operation: PinnedAuthorityOperation


def _home_reader(
    operation: PinnedAuthorityOperation,
) -> Callable[[OperationIdentity, WorkbenchHomeOperationRequest], Awaitable[HomeGenerationState]]:
    """The Home reader a host binds: the secure composition for the request's profile and language."""

    async def read(_identity: OperationIdentity, payload: WorkbenchHomeOperationRequest) -> HomeGenerationState:
        def capture() -> HomeGenerationState:
            with override_settings(cadrumo_output_language=payload.output_language.value):
                return compose_secure_workbench_home_reader(
                    profile_id=str(payload.profile_id), operation=operation, account_session_reader=_session
                )()

        return await asyncio.to_thread(capture)

    return read


@contextmanager
def _home_world(tmp_path: Path) -> Generator[_HomeWorld]:
    with bundled_indexed_authority().operation() as operation:
        registry = build_production_operation_registry(workbench_home_reader=_home_reader(operation))
        with conformance_operation_runtime(
            tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness(), registry=registry
        ) as (driver, composed, profile_id):
            upsert_test_profile_facts(profile_id, persona_profile_facts(_PERSONA))
            _seed(str(profile_id), operation=operation)
            yield _HomeWorld(services=driver.services, registry=composed, profile_id=profile_id, operation=operation)


def _without_capture_instants(value: object) -> object:
    """The value without the instants each capture stamps from its own clock reading."""
    if isinstance(value, dict):
        return {
            key: _without_capture_instants(item)
            for key, item in value.items()
            if key not in {"observed_at", "generated_at"}
        }
    if isinstance(value, list):
        return [_without_capture_instants(item) for item in value]
    return value


def _generation_home(world: _HomeWorld) -> object:
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        generation = compose_secure_workbench_generation_provider(
            profile_id=str(world.profile_id),
            operation=world.operation,
            operation_contracts=world.registry.public_contract_set,
            account_session_reader=_session,
        )()
    return project_workbench_generation(world.profile_id, generation).model_dump(mode="json")["generation"]["home"]


def _direct_home(world: _HomeWorld) -> object:
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        home = compose_secure_workbench_home_reader(
            profile_id=str(world.profile_id), operation=world.operation, account_session_reader=_session
        )()
    return project_workbench_home(world.profile_id, home).model_dump(mode="json")["home"]


async def _submitted_home(world: _HomeWorld) -> WorkbenchHomeOperationProjection:
    services = world.services
    submitted = await services.submission.submit(
        OperationRequest(
            definition_id=WORKBENCH_HOME_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(world.profile_id)),
            payload=WorkbenchHomeOperationRequest(profile_id=world.profile_id, output_language=OutputLanguage.ES),
        ),
        actor_ref=_ACTOR_REF,
    )
    operation_id = submitted.receipt.operation_id
    await services.submission.start(operation_id)
    await services.submission.settled(operation_id)
    observed = await services.observation.observe(
        OperationObservationRequestV1(operation_id=operation_id, after_cursor=0, page_limit=256)
    )
    assert isinstance(observed, OperationObservationSuccessV1)
    settled = observed.projection
    assert settled.terminal_condition is OperationTerminalCondition.SUCCEEDED, (
        f"workbench.home settled {settled.terminal_condition} ({settled.refusal_ref or settled.failure_error_code})"
    )
    assert settled.effect is OperationEffect.NONE
    contract = world.registry.lookup_public_contract(WORKBENCH_HOME_OPERATION_DEFINITION_ID)
    assert contract.result_schema is not None
    resolved = await services.result.resolve(
        OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=settled.revision,
            definition_contract_digest=contract.definition_contract_digest,
            result_schema=contract.result_schema,
        ),
        WorkbenchHomeOperationProjection,
    )
    assert isinstance(resolved, OperationResultProjectionSuccessV1)
    projection = resolved.projection
    assert isinstance(projection, WorkbenchHomeOperationProjection)
    return projection


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Generator[_HomeWorld]:
    with _home_world(tmp_path_factory.mktemp("workbench-home-read")) as seeded:
        yield seeded


def test_the_home_read_serves_the_generations_home(world: _HomeWorld) -> None:
    """Home read alone is the Home the full generation carries, zone for zone, on a ledger with work in it."""
    generation_home = _generation_home(world)
    home = _direct_home(world)

    assert _without_capture_instants(home) == _without_capture_instants(generation_home)
    assert isinstance(generation_home, dict)
    projection = generation_home["projection"]
    assert isinstance(projection, dict)
    ledger = projection["ledger"]
    assert isinstance(ledger, dict), "the seeded ledger must be measured, or the comparison proves nothing about it"
    rows = 3 * _ROWS_PER_YEAR
    archived = len(range(0, rows, _ARCHIVED_EVERY))
    active_pending = sum(1 for idx in range(0, rows, _PENDING_EVERY) if idx % _ARCHIVED_EVERY)
    assert (ledger["entries"], ledger["to_classify"]) == (rows, active_pending)
    assert archived and active_pending < len(range(0, rows, _PENDING_EVERY)), (
        "the seed must hold archived pending rows, so to-classify is shown to count active rows only"
    )


def test_the_registered_home_read_settles_with_the_same_home(world: _HomeWorld) -> None:
    """Submitted through the composed supervisor, ``workbench.home`` settles with no effect and the same Home."""
    projection = asyncio.run(_submitted_home(world))

    assert projection.profile_id == world.profile_id
    assert _without_capture_instants(projection.model_dump(mode="json")["home"]) == _without_capture_instants(
        _direct_home(world)
    )
    assert projection.home.projection is not None


def test_home_refuses_a_tally_short_of_a_row_until_adoption_rebuilds_it(world: _HomeWorld) -> None:
    """A tally short of one row is never served nor replaced by a whole decode: Home refuses until the upgrade."""
    tallied = _direct_home(world)
    bucket_id = str(world.profile_id)
    objects = secure_object_repository_for_bucket(bucket_id, load_settings())
    missing = next(
        iter(
            every_transaction(
                TransactionCatalogueRepository(bucket_id=bucket_id), operation=pinned_operation_for_tests()
            ).transactions
        )
    )
    with objects.engine.begin() as connection:
        connection.execute(text("DELETE FROM ledger_transaction_tally WHERE transaction_id = :row"), {"row": missing})
    try:
        with pytest.raises(ProfileStoreNeedsUpgradeError):
            TransactionCatalogueRepository(bucket_id=bucket_id).state_tally(operation=pinned_operation_for_tests())
        with pytest.raises(ProfileStoreNeedsUpgradeError):
            _direct_home(world)
    finally:
        # Adoption rebuilds a tally only once its built marker is gone; it then records every stored row again.
        with objects.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM ledger_transaction_tally WHERE bucket_id = :bucket AND transaction_id = ''"),
                {"bucket": bucket_id},
            )
        TransactionCatalogueRepository(bucket_id=bucket_id).adopt_stored_layout(operation=pinned_operation_for_tests())

    assert _without_capture_instants(_direct_home(world)) == _without_capture_instants(tallied)
    assert (
        TransactionCatalogueRepository(bucket_id=bucket_id).state_tally(operation=pinned_operation_for_tests())
        is not None
    )


def test_home_reads_the_stored_payer_fact_answers_and_shows_what_resolving_the_invoices_shows(
    world: _HomeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """Answers stored for the current invoices, profile and generation give the same Home as resolving the invoices."""
    bucket_id = str(world.profile_id)
    store = PayerFactAnswerRepository(secure_object_repository_for_bucket(bucket_id, load_settings()), bucket_id)
    answers_logger = "cadrumo.application.overview.payer_fact_answers"
    with caplog.at_level(logging.INFO, logger=answers_logger):
        resolved = _direct_home(world)
    assert any("not current" in record.getMessage() for record in caplog.records if record.name == answers_logger)

    profiles = ProfileRecordRepository.for_current_session(
        bucket_id, profile_decode_context=world.operation.profile_decode_context()
    )
    with validating_governed_facts(world.operation):
        assert refresh_payer_fact_answers(
            store=store,
            invoices=InvoiceCatalogueRepository(bucket_id=bucket_id),
            load_record=lambda: profiles.load(bucket_id),
            operation=world.operation,
        )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=answers_logger):
        stored = _direct_home(world)

    # A refresh another read of this module started may still report storing; none of this read's answers was stale.
    assert not [
        record for record in caplog.records if record.name == answers_logger and "not current" in record.getMessage()
    ]
    assert _without_capture_instants(stored) == _without_capture_instants(resolved)


def test_one_home_read_resolves_the_taxpayer_identity_once(world: _HomeWorld) -> None:
    """The read door and its ledger ports share one calculation binding, so the profile is read for it once."""
    resolved = resolve_export_identity.__code__
    calls = 0
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        nonlocal calls
        del arg
        if event == "call" and frame.f_code is resolved:
            calls += 1

    sys.setprofile(observe)
    try:
        _direct_home(world)
    finally:
        sys.setprofile(previous)

    assert calls == 1, calls


#: Every read a ledger store decodes stored rows through; a Home read whose stored answers are current calls none.
_DECODING_READS: Final = (
    (
        TransactionCatalogueRepository,
        (
            "iter_filed_pages",
            "_load_catalogue",
            "load_dated_in_range",
            "load_for_date_range",
            "load_date_page",
            "load_facet_page",
            "load_by_ids",
            "load_fully_validated_by_ids",
            "partition_by_date_range",
        ),
    ),
    (
        InvoiceCatalogueRepository,
        ("load", "load_authenticated", "load_authenticated_by_ids", "load_by_ids", "load_revisioned"),
    ),
)


def _home_to_fix(home: object) -> object:
    assert isinstance(home, dict)
    projection = home["projection"]
    assert isinstance(projection, dict)
    ledger = projection["ledger"]
    assert isinstance(ledger, dict), "Home must measure the seeded ledger"
    return ledger["to_fix"]


def _live_to_fix(world: _HomeWorld) -> int:
    """The movements to fix as the readiness check finds them now, with no kept outcome consulted or kept."""
    bucket_id = str(world.profile_id)
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value), validating_governed_facts(world.operation):
        ports = compose_ledger_action_ports(bucket_id=bucket_id, operation=world.operation)
        return ledger_movements_to_fix(
            bucket_id=bucket_id,
            ports=replace(ports, readiness_store=None),
            invoices=ports.invoice_repository.load(operation=world.operation),
        )


def _kept_to_fix(world: _HomeWorld) -> int | None:
    bucket_id = str(world.profile_id)
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value), validating_governed_facts(world.operation):
        return kept_movements_to_fix(
            bucket_id=bucket_id, ports=compose_ledger_action_ports(bucket_id=bucket_id, operation=world.operation)
        )


def test_home_counts_movements_to_fix_from_kept_outcomes_and_checks_live_when_one_is_stale(
    world: _HomeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    """Kept readiness outcomes give Home the live count; a stale one is never served, the check runs and says so."""
    live = _live_to_fix(world)
    assert live, "the seed must hold movements to fix, or equal counts prove nothing"
    _direct_home(world)
    assert _kept_to_fix(world) == live, "a Home read keeps every year's outcome, and the kept count is the live one"
    fresh = _home_to_fix(_direct_home(world))

    bucket_id = str(world.profile_id)
    objects = secure_object_repository_for_bucket(bucket_id, load_settings())
    with objects.engine.begin() as connection:
        connection.execute(
            text("UPDATE ledger_readiness_period SET inputs = 'stale' WHERE bucket_id = :bucket"), {"bucket": bucket_id}
        )
    assert _kept_to_fix(world) is None
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="cadrumo.application.ledger.state_counts"):
        stale = _home_to_fix(_direct_home(world))

    assert fresh == stale == live
    assert any("checked live" in record.getMessage() for record in caplog.records)
    assert _kept_to_fix(world) == live, "the live check keeps its outcomes again for the next read"


def test_a_home_read_whose_stored_answers_are_current_decodes_no_ledger_catalogue(
    world: _HomeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the tally, the kept readiness outcomes and the payer-fact answers current, Home decodes no stored row."""
    bucket_id = str(world.profile_id)
    decoded_home = _direct_home(world)
    store = PayerFactAnswerRepository(secure_object_repository_for_bucket(bucket_id, load_settings()), bucket_id)
    profiles = ProfileRecordRepository.for_current_session(
        bucket_id, profile_decode_context=world.operation.profile_decode_context()
    )
    with validating_governed_facts(world.operation):
        refresh_payer_fact_answers(
            store=store,
            invoices=InvoiceCatalogueRepository(bucket_id=bucket_id),
            load_record=lambda: profiles.load(bucket_id),
            operation=world.operation,
        )
    assert _kept_to_fix(world) is not None, "the earlier read must have kept every year's readiness outcome"

    decodes: list[str] = []

    def counting(owner: type, name: str) -> Callable[..., object]:
        original = getattr(owner, name)

        def counted(self: object, *args: object, **kwargs: object) -> object:
            decodes.append(f"{owner.__name__}.{name}")
            return original(self, *args, **kwargs)

        return counted

    for owner, names in _DECODING_READS:
        for name in names:
            monkeypatch.setattr(owner, name, counting(owner, name))
    home = _direct_home(world)
    monkeypatch.undo()

    assert decodes == []
    assert _without_capture_instants(home) == _without_capture_instants(decoded_home)


def _stale_stored_answers(world: _HomeWorld) -> None:
    """Make every stored answer Home serves out of date, as an upgrade or a write elsewhere leaves them."""
    bucket_id = str(world.profile_id)
    objects = secure_object_repository_for_bucket(bucket_id, load_settings())
    store = PayerFactAnswerRepository(objects, bucket_id)
    current = store.read()
    assert current is not None, "an earlier read must have stored the payer-fact answers"
    store.store(replace(current, invoice_revision="stale"))
    with objects.engine.begin() as connection:
        connection.execute(
            text("UPDATE ledger_readiness_period SET inputs = 'stale' WHERE bucket_id = :bucket"), {"bucket": bucket_id}
        )


def _join_stored_answers_refresh() -> None:
    for thread in threading.enumerate():
        if thread.name == "stored-answers-refresh":
            thread.join(timeout=120)
            assert not thread.is_alive(), "the stored-answers refresh must finish"


def _remembered_home(world: _HomeWorld, memory: WorkbenchCaptureMemory) -> object:
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        home = compose_secure_workbench_home_reader(
            profile_id=str(world.profile_id),
            operation=world.operation,
            account_session_reader=_session,
            capture_memory=memory,
        )()
    return project_workbench_home(world.profile_id, home).model_dump(mode="json")["home"]


def test_a_cold_home_read_says_what_is_being_prepared_and_the_prepared_home_is_the_live_one(
    world: _HomeWorld,
) -> None:
    """A session that keeps the background refresh answers at once; once it stored the answers, Home is the live one."""
    live = _direct_home(world)
    _stale_stored_answers(world)
    busy = threading.Event()
    busy.set()
    stored: list[str] = []
    owner = WorkbenchCaptureMemoryOwner(deferred=busy.is_set, refreshed=lambda: stored.append("stored"))
    try:
        memory = owner.for_profile(str(world.profile_id))
        started = time.perf_counter()
        cold = _remembered_home(world, memory)
        took = time.perf_counter() - started
        assert isinstance(cold, dict)
        projection = cold["projection"]
        assert isinstance(projection, dict)
        assert projection["ledger_state"]["availability"] == "being_prepared"
        assert projection["ledger"]["to_fix"] is None
        assert projection["ledger"]["entries"] == _home_entries(live), "the tally is current and always shown"
        assert projection["agenda_state"]["availability"] == "being_prepared"
        assert projection["agenda"] == []
        assert took < 0.5, f"a cold Home read took {took:.3f} s"
        assert stored == []

        busy.clear()
        _join_stored_answers_refresh()
        assert stored == ["stored"], "the session is told once the answers are stored"
        prepared = _remembered_home(world, memory)
    finally:
        owner.close()
    assert _without_capture_instants(prepared) == _without_capture_instants(live)


def test_the_sign_in_refresh_stores_the_answers_before_home_is_read(world: _HomeWorld) -> None:
    """The refresh a worker starts once the profile's store is adopted leaves Home nothing to prepare."""
    live = _direct_home(world)
    _stale_stored_answers(world)
    owner = WorkbenchCaptureMemoryOwner()
    try:
        memory = owner.for_profile(str(world.profile_id))
        with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
            thread = compose_secure_stored_answers_refresh(
                profile_id=str(world.profile_id), operation=world.operation, capture_memory=memory
            )()
        assert thread is not None
        thread.join(timeout=120)
        assert _kept_to_fix(world) == _home_to_fix(live)
        home = _remembered_home(world, memory)
    finally:
        owner.close()
    assert _without_capture_instants(home) == _without_capture_instants(live)


def _home_entries(home: object) -> object:
    assert isinstance(home, dict)
    projection = home["projection"]
    assert isinstance(projection, dict)
    ledger = projection["ledger"]
    assert isinstance(ledger, dict)
    return ledger["entries"]
