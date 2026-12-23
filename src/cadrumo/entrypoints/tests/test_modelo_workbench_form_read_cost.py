"""An uncached form read takes what it can from stored answers and reads each store once.

The form's ledger hold comes from the period's kept readiness outcome, read as
``ledger.preflight`` reads it, so a read whose outcome is current runs no
readiness check and reads no period of movements; the calculation catalogue is
loaded once for the whole read, and so is the work-unit catalogue. The form it
serves is the one a read that checks the ledger live and loads its own catalogue
gives, for a declaration
held by its ledger, one held by its IVA wallet, one refused for editing and
one calculated cleanly.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from ...adapters.persistence.profile import modelos_calculation
from ...adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ...adapters.persistence.profile.modelos_calculation import (
    CalculationRevisionCatalogueRepository,
    _SessionValidatedCatalogues,
)
from ...adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...application.ledger import preflight
from ...application.modelo import export_accounts
from ...application.modelo.work_lifecycle import discard_work_unit
from ...application.modelo.workbench_operations import (
    MODELO_WORK_FORM_OPERATION_DEFINITION_ID,
    ModeloWorkbenchFormExecutor,
    ModeloWorkbenchFormRequest,
)
from ...application.modelo.workbench_projection import ModeloWorkbenchFormProjectionV1, project_modelo_workbench_form
from ...application.modelo.workbench_read import read_modelo_workbench_form
from ...application.operations.models import OperationIdentity, OperationRequest
from ...application.operations.owner import OperationExecutorContext
from ...application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
from ...core.external_constants import OutputLanguage
from ...core.hashing import content_hash_hex
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.iva.schema import InvoiceKind
from ...domain.modelos.calculation_revision import CalculationRevisionCatalogue
from ...domain.transactions.models import TransactionCatalogue
from ..adapter_composition_work_ports import build_work_lifecycle_ports
from ..operation_composition_inputs import build_modelo_workbench_read_ports
from .executor_context_stand_ins import RecordedEvents, RecordedOperands, UninterruptedCancellation
from .modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work
from .production_operation_registry import production_operation_registry

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_LIFETIME = frozenset({"baseline_id", "issued_at", "expires_at"})


@dataclass(frozen=True, slots=True)
class _Context:
    identity: OperationIdentity
    authority_operation: PinnedAuthorityOperation
    events: RecordedEvents = field(default_factory=RecordedEvents)
    cancellation: UninterruptedCancellation = field(default_factory=UninterruptedCancellation)
    operands: RecordedOperands = field(default_factory=RecordedOperands)


def _served(work: SeededOperatorWork) -> ModeloWorkbenchFormProjectionV1:
    """The form the registered read serves to a session that holds nothing yet."""
    contracts = production_operation_registry().public_contract_set
    owner = WorkbenchCaptureMemoryOwner()
    executor = ModeloWorkbenchFormExecutor(
        ports_factory=build_modelo_workbench_read_ports, contracts=lambda: contracts, capture_memory=owner
    )
    payload = ModeloWorkbenchFormRequest(
        profile_id=UUID(work.work_unit.bucket_id), work_unit_id=work.work_unit_id, output_language=OutputLanguage.EN
    )
    definition_id = MODELO_WORK_FORM_OPERATION_DEFINITION_ID
    context = _Context(
        identity=OperationIdentity(
            operation_id=content_hash_hex({"read": definition_id, "nonce": str(uuid4())}),
            definition_id=definition_id,
            subject_ref=work.work_unit_id,
        ),
        authority_operation=work.operation,
    )
    request = OperationRequest(definition_id=definition_id, subject_ref=work.work_unit_id, payload=payload)
    try:
        asyncio.run(executor.execute(request, cast(OperationExecutorContext, context)))
    finally:
        owner.close()
    (result,) = context.operands.results
    assert isinstance(result, ModeloWorkbenchFormProjectionV1)
    return result


def _checked_live(work: SeededOperatorWork) -> ModeloWorkbenchFormProjectionV1:
    """The form as a read that checks the period's ledger itself and loads its own catalogue projects it."""
    bucket_id = work.work_unit.bucket_id
    ports = build_modelo_workbench_read_ports(bucket_id, work.operation)
    assert ports.ledger is not None
    live = dataclasses.replace(ports, ledger=dataclasses.replace(ports.ledger, readiness=None))
    read = read_modelo_workbench_form(
        work.work_unit_id,
        bucket_id=bucket_id,
        ports=live,
        operation=work.operation,
        operation_contracts=production_operation_registry().public_contract_set,
        language=OutputLanguage.EN,
    )
    return project_modelo_workbench_form(UUID(bucket_id), work.work_unit_id, read)


def _without_lifetime(projection: ModeloWorkbenchFormProjectionV1) -> dict[str, Any]:
    dumped = projection.model_dump(mode="json")
    if dumped["admitted_baseline"] is not None:
        dumped["admitted_baseline"] = {
            name: value for name, value in dumped["admitted_baseline"].items() if name not in _LIFETIME
        }
    return dumped


def _store_uncategorised_invoice(work: SeededOperatorWork) -> str:
    """Store a received invoice of the declaration's period that states no IVA category, which holds its calculation."""
    bucket_id = work.work_unit.bucket_id
    invoice = Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": InvoiceKind.RECEIVED,
            "bucket_id": bucket_id,
            "invoice_number": "SYN-0001",
            "issued_at": work.work_unit.period.start_date + timedelta(days=10),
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
    repository = InvoiceCatalogueRepository(bucket_id=bucket_id)
    current = repository.load(operation=work.operation)
    repository.save(
        InvoiceCatalogue(invoices={**current.invoices, invoice.invoice_id: invoice}), operation=work.operation
    )
    return invoice.invoice_id


@dataclass(slots=True)
class _Calls:
    readiness_checks: int = 0
    period_reads: int = 0
    aggregations: int = 0
    catalogue_loads: int = 0
    work_catalogue_loads: int = 0
    loading_calculations: bool = False
    movements_read: list[str] = field(default_factory=list)


def _counting[**P, R](function: Callable[P, R], count: Callable[..., None]) -> Callable[P, R]:
    def counted(*args: P.args, **kwargs: P.kwargs) -> R:
        count(*args, **kwargs)
        return function(*args, **kwargs)

    return counted


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Calls]:
    """Count the ledger checks, period reads, aggregations and catalogue loads a read makes."""
    seen = _Calls()

    def readiness_check(*_args: object, **_kwargs: object) -> None:
        seen.readiness_checks += 1

    def period_read(*_args: object, **_kwargs: object) -> None:
        seen.period_reads += 1

    def aggregation(*_args: object, **_kwargs: object) -> None:
        seen.aggregations += 1

    def catalogue_load(*_args: object, **_kwargs: object) -> None:
        seen.catalogue_loads += 1

    def work_catalogue_load(*_args: object, **_kwargs: object) -> None:
        if not seen.loading_calculations:
            seen.work_catalogue_loads += 1

    monkeypatch.setattr(
        preflight,
        "preflight_ledger_tax_readiness",
        _counting(preflight.preflight_ledger_tax_readiness, readiness_check),
    )
    monkeypatch.setattr(
        export_accounts,
        "aggregate_iva_ledger_observations_from_repositories",
        _counting(export_accounts.aggregate_iva_ledger_observations_from_repositories, aggregation),
    )
    monkeypatch.setattr(
        TransactionCatalogueRepository,
        "partition_by_date_range",
        _counting(TransactionCatalogueRepository.partition_by_date_range, period_read),
    )
    load_by_ids = TransactionCatalogueRepository.load_by_ids

    def movements(
        repository: TransactionCatalogueRepository, ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = tuple(ids)
        seen.movements_read.extend(named)
        return load_by_ids(repository, named, operation=operation)

    monkeypatch.setattr(TransactionCatalogueRepository, "load_by_ids", movements)
    load_calculations = _counting(CalculationRevisionCatalogueRepository.load, catalogue_load)

    def calculations(
        repository: CalculationRevisionCatalogueRepository, *, operation: PinnedAuthorityOperation
    ) -> CalculationRevisionCatalogue:
        # The catalogue checks its revisions against the work units it loads itself; that load is the catalogue's.
        seen.loading_calculations = True
        try:
            return load_calculations(repository, operation=operation)
        finally:
            seen.loading_calculations = False

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "load", calculations)
    monkeypatch.setattr(
        WorkUnitCatalogueRepository,
        "load",
        _counting(WorkUnitCatalogueRepository.load, work_catalogue_load),
    )
    yield seen


def _reset(calls: _Calls) -> None:
    calls.readiness_checks = calls.period_reads = calls.aggregations = calls.catalogue_loads = 0
    calls.work_catalogue_loads = 0
    calls.movements_read.clear()


def test_an_uncached_read_takes_the_ledger_hold_from_the_kept_readiness_outcome(tmp_path: Path, calls: _Calls) -> None:
    with seeded_operator_work(tmp_path, modelo="303") as work:
        held_invoice = _store_uncategorised_invoice(work)
        first = _served(work)
        assert calls.readiness_checks == 1, "the first read checks the period and keeps its outcome"
        _reset(calls)

        again = _served(work)

    hold = again.ledger_hold
    assert hold is not None
    assert hold.invoice_id == held_invoice
    assert calls.readiness_checks == 0
    assert calls.period_reads == 0
    assert calls.aggregations == 0
    assert calls.movements_read == [], "the kept outcome names an invoice, so no movement is read"
    assert calls.catalogue_loads == 1
    assert calls.work_catalogue_loads == 1
    assert _without_lifetime(again) == _without_lifetime(first)


def _ledger_held(work: SeededOperatorWork) -> None:
    _store_uncategorised_invoice(work)


def _refused(work: SeededOperatorWork) -> None:
    discard_work_unit(
        work.work_unit_id,
        actor="test:form-read-cost",
        ports=build_work_lifecycle_ports(bucket_id=work.work_unit.bucket_id),
        clock=SEEDED_AT,
    )


def _calculated(work: SeededOperatorWork) -> None:
    work.recalculate()


@pytest.mark.parametrize(
    ("modelo", "period_code", "seed_opening", "prepare", "held"),
    [
        pytest.param("303", "1T", True, _ledger_held, "ledger", id="ledger-hold"),
        pytest.param("303", "2T", False, None, "wallet", id="iva-wallet-hold"),
        pytest.param("130", "1T", True, _refused, "refused", id="edit-refusal"),
        pytest.param("130", "1T", True, _calculated, "clean", id="clean-calculation"),
    ],
)
def test_the_served_form_is_the_one_a_live_checked_read_gives(
    tmp_path: Path,
    calls: _Calls,
    *,
    modelo: str,
    period_code: str,
    seed_opening: bool,
    prepare: Callable[[SeededOperatorWork], None] | None,
    held: str,
) -> None:
    with seeded_operator_work(
        tmp_path, modelo=modelo, period_code=period_code, seed_iva_opening_balance=seed_opening
    ) as work:
        if prepare is not None:
            prepare(work)
        expected = _checked_live(work)
        _reset(calls)
        served = _served(work)

    assert calls.catalogue_loads == 1
    assert calls.work_catalogue_loads == 1
    assert _without_lifetime(served) == _without_lifetime(expected)
    if held == "ledger":
        assert served.ledger_hold is not None
    elif held == "wallet":
        assert served.iva_wallet_hold is not None
    elif held == "refused":
        assert served.admission_refusal is not None
    else:
        assert served.ledger_hold is None
        assert served.iva_wallet_hold is None
        assert served.admission_refusal is None
        assert served.calculation_revision_id is not None


def test_a_form_read_decodes_only_the_revisions_of_its_own_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile holding other declarations' calculations reads none of them to serve one declaration's form."""
    with seeded_operator_work(tmp_path, modelo="130", period_code="4T") as work:
        for code in ("1T", "2T", "3T"):
            other = work.sibling(code)
            other.recalculate()
            other.recalculate()
        work.recalculate()
        stored = work.ports.calculation_repository.load(operation=work.operation)
        own = {revision.calculation_revision_id for revision in stored.for_work_unit(work.work_unit_id)}
        decoded: set[str] = set()
        validate = CalculationRevisionCatalogueRepository._validated_catalogue

        def validating(repository: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
            decoded.update(json.loads(payload)["payload"]["revisions"])
            return validate(repository, payload, **arguments)

        # Nothing is held validated, as after a start.
        monkeypatch.setattr(modelos_calculation, "_SESSION_VALIDATED_CATALOGUES", _SessionValidatedCatalogues())
        monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validating)
        served = _served(work)

    assert len(stored) > len(own) > 0
    assert served.calculation_revision_id in own
    assert decoded == own
