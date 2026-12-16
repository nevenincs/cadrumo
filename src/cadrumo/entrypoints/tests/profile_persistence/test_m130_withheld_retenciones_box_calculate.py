"""A Modelo 130 quarter whose retenciones wait on the imputation criterion calculates, publishes and names box 06.

A professional in estimación directa simplificada (IAE 763) answered the RIRPF
art. 7 imputation criterion for the year before only, and has not stated last
year's net activity income that box 13 reads (RIRPF art. 110.3.c). The first two
quarters are recorded as filed: a sale of base 1.000,00 issued and collected in
April gives box 07 of the second quarter 20 % (RIRPF art. 110.1.a) of 1.000,00
less the provision for gastos de difícil justificación of RIRPF art. 30.2.4.ª at
the rate the registry holds for the year, and box 05 of the third quarter carries
it. In August a second sale of base 2.000,00 is issued and
collected only in October, so accrual places it in the third quarter and cash in
the fourth: with no criterion box 01 cannot be read, and neither can the
retenciones of the window, which follow the income they were practised on (LIRPF
art. 14.1.b; RIRPF art. 79) and which the governed routing fact writes to box 06.

The calculate operation runs under a real supervisor and its public result is
read back the way another process reads it: it publishes the revision, carries
box 05, leaves boxes 01 and 06 (and box 13 where last year's figure is unread)
without a value, names the source each waits on, and calculates nothing from a
box it withholds. Box 06 is never read
as zero while its retenciones are unknown. Every supported year is read from the
registry envelope. Synthetic records only; real encrypted store, published
authority and source mesh.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.operations.tests.supervision_support import run_to_settlement
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.invoices.transaction_linking import link_invoice_transaction_catalogues
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.calculation_operation import (
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.calculation_request_fields import ModeloCalculationInputFieldsV1
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculateCallerContext,
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateRequest,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.public_scalar import PublicDecimal
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.dependency_operation_gating_support import supervisor_with_projections
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile
from ....application.modelo.tests.filed_observation_fixture import persist_filed_revision_observation
from ....domain.calculations.registry.authority import bundled_indexed_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440192"
#: Estimación directa simplificada, one professional activity of IAE 763.
_PERSONA = "intracomunitario-desarrollador"
_CRITERION = "irpf.activity_income_imputation_criterion"
_PRIOR_INCOME = "irpf.previous_year_economic_activity_net_income"
_INCOME = "modelo-130-actividad-economica-ingresos-cumulative"
_WITHHOLDING = "modelo-130-actividad-economica-retenciones-cumulative"
#: What the filer stated when the first two quarters were filed.
_FILED_QUARTER_STATEMENTS = {
    "modelo-130-resultados-negativos-anteriores": Decimal("0.00"),
    _PRIOR_INCOME: Decimal("30000.00"),
}


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _sale(number: str, on: date, base: Decimal) -> Invoice:
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Alfa SL",
            counterparty_tax_id="B00010009",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=on,
            taxable_base=base,
            iva_rate=Decimal("21"),
            currency="EUR",
            retention_amount=None,
            iva_category=None,
            rate_provider=build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation).rate_provider,
            operation=operation,
        )


def _collection(name: str, on: date, amount: Decimal, *, kept_at: datetime) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=name,
                booked_date=on,
                value_date=on,
                amount=amount,
                currency="EUR",
                counterparty="Alfa SL",
                description=name,
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="e" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=kept_at,
                    provider_name="manual",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": None,
            "classified_at": kept_at,
            "classified_by": "manual",
        }
    )


def _keep_the_sales(
    secure_objects: SecureObjectRepository, year: int, kept_at: datetime, *, operation: PinnedAuthorityOperation
) -> None:
    april = _sale("V-0401", date(year, 4, 10), Decimal("1000.00"))
    august = _sale("V-0801", date(year, 8, 10), Decimal("2000.00"))
    april_paid = _collection("cobro-v-0401", date(year, 4, 20), Decimal("1210.00"), kept_at=kept_at)
    october_paid = _collection("cobro-v-0801", date(year, 10, 2), Decimal("2420.00"), kept_at=kept_at)
    linked = link_invoice_transaction_catalogues(
        InvoiceCatalogue.model_validate({"invoices": {april.invoice_id: april, august.invoice_id: august}}),
        TransactionCatalogue.from_transactions((april_paid, october_paid), authority=operation),
        invoice_id=april.invoice_id,
        transaction_id=april_paid.transaction_id,
    )
    linked = link_invoice_transaction_catalogues(
        linked.invoices, linked.transactions, invoice_id=august.invoice_id, transaction_id=october_paid.transaction_id
    )
    InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects).save(linked.invoices, operation=operation)
    TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects).save(
        linked.transactions, operation=operation
    )


def _calculate_third_quarter(
    secure_objects: SecureObjectRepository, tmp_path: Path, operation: PinnedAuthorityOperation, year: int
) -> tuple[ModeloWorkCalculatePublicResultV3, OperationEffect, Decimal]:
    """File the first two quarters, then settle the third quarter's calculation and read its public result back.

    Also returns the instalments the two filed quarters paid, the figure box 05 carries.
    """
    kept_at = datetime(year, 11, 30, 9, 0, tzinfo=UTC)
    earlier_year_only = UserProfileFact.model_validate(
        {"path": _CRITERION, "value": "devengo", "valid_from": date(year - 1, 1, 1), "valid_to": date(year - 1, 12, 31)}
    )
    seed_persona_profile(_PERSONA, bucket_id=_BUCKET, at=kept_at, facts=(earlier_year_only,))
    _keep_the_sales(secure_objects, year, kept_at, operation=operation)
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)

    def quarter(code: str) -> WorkUnit:
        return create_work_unit(
            bucket_id=_BUCKET,
            modelo="130",
            filing_year=year,
            period=Period.from_year_and_code(year, code),
            revision_id=operation.snapshot("130", filing_year=year, period=code).revision.id,
            ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
            clock=kept_at,
            operation=operation,
        )

    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        bucket_event_repository=events,
        transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects),
        invoice_repository=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects),
    ) as ports:
        paid_before = Decimal("0.00")
        for code in ("1T", "2T"):
            filed_unit = quarter(code)
            filed = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                filed_unit.work_unit_id,
                actor="operator-A",
                binding_values={**_FILED_QUARTER_STATEMENTS, "modelo-130-pagos-fraccionados-anteriores": paid_before},
                ports=ports,
                clock=kept_at,
            ).revision
            persist_filed_revision_observation(
                revision=filed,
                work_unit=filed_unit,
                repository=CalculationObservationRepository(objects=secure_objects),
                captured_at=kept_at,
                iva_compensation_history_repository=IvaCompensationHistoryRepository(),
            )
            paid_before += filed.casilla_values["07"]
        third = quarter("3T")
        definition = build_modelo_work_calculate_definition(
            calculation_action_ports_factory=lambda **_composition: ports,
            attachment_store_factory=lambda _bucket_id: AttachmentStore(objects=secure_objects),
        )
        registration = build_modelo_work_calculate_registration(definition)
        supervisor, projections = supervisor_with_projections(
            tmp_path=tmp_path,
            profile_objects=secure_objects,
            authority_operation=operation,
            registry=OperationRegistry(definitions=(definition,), public_registrations=(registration,)),
        )
        request = OperationRequest[BaseModel](
            definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            subject_ref=third.work_unit_id,
            payload=ModeloWorkCalculateRequest(
                work_unit_id=third.work_unit_id,
                actor="operator-A",
                caller_context=ModeloWorkCalculateCallerContext.EXPLICIT,
                inputs=ModeloCalculationInputFieldsV1(),
            ),
        )

        async def settle() -> tuple[object, OperationEffect]:
            operation_id = await supervisor.submit(request, operation_id="9" * 64)
            terminal = await run_to_settlement(supervisor, operation_id)
            receipt = terminal.terminal_receipt
            assert receipt is not None
            assert receipt.condition is OperationTerminalCondition.SUCCEEDED, receipt
            assert registration.contract.result_schema is not None
            resolved = await projections.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=operation_id,
                    terminal_revision=terminal.revision,
                    definition_contract_digest=registration.contract.definition_contract_digest,
                    result_schema=registration.contract.result_schema,
                ),
                ModeloWorkCalculatePublicResultV3,
            )
            return resolved, receipt.effect

        resolved, effect = asyncio.run(settle())
    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    published = resolved.projection
    assert isinstance(published, ModeloWorkCalculatePublicResultV3)
    return published, effect, paid_before


def _box_values(published: ModeloWorkCalculatePublicResultV3) -> dict[str, Decimal]:
    values: dict[str, Decimal] = {}
    for fact in published.calculation.casilla_values:
        assert isinstance(fact.value, PublicDecimal)
        values[fact.key] = Decimal(fact.value.decimal)
    return values


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_third_quarter_waiting_on_the_criterion_publishes_and_names_its_withheld_boxes(
    secure_objects: SecureObjectRepository, tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    published, effect, paid_before = _calculate_third_quarter(secure_objects, tmp_path, operation, year)

    assert effect is OperationEffect.UPDATED
    assert published.revision_published
    boxes = _box_values(published)
    assert paid_before > 0
    assert boxes["05"] == paid_before
    gaps = {row.binding_id: row.casilla_id for row in published.unresolved_bindings}
    assert gaps[_INCOME] == "01"
    assert gaps[_WITHHOLDING] == "06"
    assert "13" in boxes or gaps[_PRIOR_INCOME] == "13"
    # A withheld box holds no figure, and nothing is calculated from one.
    assert not {"01", "06", "07", "19"}.intersection(boxes)
    assert not {row.casilla_id for row in published.unresolved_casillas}.intersection(boxes)
