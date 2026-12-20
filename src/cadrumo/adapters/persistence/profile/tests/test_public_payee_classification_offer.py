"""An imported Social Security debit is offered its classification, and accepting it reaches the 130 and the 100.

A synthetic N26 statement carries one debit of 250.00 EUR to the "Tesorería
General de la Seguridad Social", the autónomo's monthly RETA cuota, and one
debit to a shop. The registry names the Tesorería as a public payee whose
payment is offered ``cuotas_autonomos_ss`` / BUSINESS. After the real import the
debit is still waiting for the person: nothing classified it. The listed row
carries the offer; the shop's row carries none.

Accepting the offer runs the registered classify command with that
classification and category. The cuota then needs no IVA figure (a Seguridad
Social cuota is not the consideration for a supply, LIVA art. 4.Uno) and is a
gasto of the activity (LIRPF art. 28.1): 250.00 reaches the Modelo 130 expenses
of its quarter and Modelo 100 box 0186. A row the person already gave a category
is offered nothing.

Every case runs at every year of the registry's filing envelope.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.renta_gasto_ledger import aggregate_renta_gasto_ledger
from cadrumo.application.aggregation.renta_ledger import aggregate_renta_ledger_expenses
from cadrumo.application.aggregation.tests.renta_income_aggregation_support import renta_income_aggregation_period
from cadrumo.application.ledger.actions_import import LedgerProviderID
from cadrumo.application.ledger.classify_operation import LedgerClassifyExecutor
from cadrumo.application.ledger.classify_requests import (
    LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerClassifyPatch,
    LedgerClassifyPatchField,
    LedgerClassifyRequest,
)
from cadrumo.application.ledger.import_operation import (
    LEDGER_IMPORT_OPERATION_DEFINITION_ID,
    LedgerImportExecutor,
    LedgerImportOperationPorts,
    LedgerImportRequest,
)
from cadrumo.application.ledger.list_operation import ledger_list_rows
from cadrumo.application.ledger.tests.bulk_classify_operation_support import PROFILE_ID, BulkClassifySubject
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from cadrumo.core.casilla_id import validated_casilla_id
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import profile_operation_subject
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.enums import BusinessClassification
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.own_accounts import OwnAccountRegister

from ..buckets import BucketEventHistoryRepository
from ..transactions import TransactionCatalogueRepository

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_CUOTA = Decimal("250.00")
_RETA = "cuotas_autonomos_ss"
_TGSS = "Tesorería General de la Seguridad Social"


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=str(PROFILE_ID)) as profile:
        yield profile.repository


@pytest.fixture
def operation(monkeypatch: pytest.MonkeyPatch) -> Iterator[PinnedAuthorityOperation]:
    monkeypatch.setattr(
        "cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(PROFILE_ID)
    )
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


class _NoOwnAccounts:
    def load(self) -> OwnAccountRegister:
        return OwnAccountRegister()

    def mutate(self, change: object) -> OwnAccountRegister:
        raise AssertionError("ledger import never writes the own-account register")


def _statement(path: Path, year: int) -> Path:
    """A synthetic N26 export: the RETA cuota debited by the TGSS, and a shop purchase."""
    path.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Transaction ID\n"
        f"{year}-02-28,{_TGSS},REGIMEN ESPECIAL TRABAJADORES AUTONOMOS,-250.00,n26-reta-{year}\n"
        f"{year}-02-27,Papeleria Ejemplo SL,Material,-12.10,n26-shop-{year}\n",
        encoding="utf-8",
    )
    return path


def _imported(secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, statement: Path) -> None:
    def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerImportOperationPorts:
        return LedgerImportOperationPorts(
            import_ports=build_ledger_import_ports(),
            transaction_repository=TransactionCatalogueRepository(bucket_id=bucket_id, objects=secure_objects),
            bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
            currency_normalizer=CurrencyNormalizationService(),
            operation=operation,
            own_accounts=_NoOwnAccounts(),
        )

    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(PROFILE_ID),
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=RecordingOperands("secure-result-reference"),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=LedgerImportRequest(profile_id=PROFILE_ID, files=(statement,), provider=LedgerProviderID.CSV),
    )
    asyncio.run(LedgerImportExecutor(ports).execute(request, context))


def _rows(secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> dict[str, Transaction]:
    catalogue = every_transaction(
        TransactionCatalogueRepository(bucket_id=str(PROFILE_ID), objects=secure_objects), operation=operation
    )
    return {row.raw.counterparty or "": row for row in catalogue.transactions.values()}


def _accept(operation: PinnedAuthorityOperation, row: Transaction, *, offered: str, category: str) -> Transaction:
    """Accept the offer through the registered classify command; return the stored row."""
    subject = BulkClassifySubject(operation=operation, transactions=(row,))
    request = OperationRequest[LedgerClassifyRequest](
        definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=LedgerClassifyRequest(
            profile_id=PROFILE_ID,
            transaction_id=row.transaction_id,
            patch=LedgerClassifyPatch.model_validate({"business_classification": offered, "category_id": category}),
            patch_fields=cast(tuple[LedgerClassifyPatchField, ...], ("business_classification", "category_id")),
        ),
    )
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(PROFILE_ID)),
            ),
            authority_operation=operation,
            cancellation=subject.fence,
            events=subject.events,
            operands=subject.operands,
        ),
    )
    asyncio.run(LedgerClassifyExecutor(subject.compose).execute(request, context))
    return subject.repository.current.transactions[row.transaction_id]


@pytest.mark.parametrize("year", _YEARS)
def test_an_imported_tgss_debit_is_offered_its_classification_and_accepting_it_reaches_130_and_0186(
    year: int, secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    _imported(secure_objects, operation, _statement(tmp_path / "n26.csv", year))
    rows = _rows(secure_objects, operation=operation)
    reta, shop = rows[_TGSS], rows["Papeleria Ejemplo SL"]

    # Offered, never applied: the import left the debit for the person.
    assert reta.business_classification is BusinessClassification.NOT_YET_PROCESSED
    assert reta.category_id is None
    offer = ledger_list_rows((reta,), language=OutputLanguage.ES, operation=operation)[0].public_payee_classification
    assert offer is not None
    assert (offer.payee, offer.offered, offer.category_id) == (
        "tesoreria_general_seguridad_social",
        BusinessClassification.BUSINESS,
        _RETA,
    )
    assert (
        ledger_list_rows((shop,), language=OutputLanguage.ES, operation=operation)[0].public_payee_classification
        is None
    )

    accepted = _accept(operation, reta, offered=offer.offered.value, category=offer.category_id)
    assert accepted.business_classification is BusinessClassification.BUSINESS
    assert accepted.category_id == _RETA
    assert (
        ledger_list_rows((accepted,), language=OutputLanguage.ES, operation=operation)[0].public_payee_classification
        is None
    )

    catalogue = TransactionCatalogue.from_transactions((accepted,), authority=operation)
    quarter = aggregate_renta_gasto_ledger(
        catalogue,
        bucket_id=str(PROFILE_ID),
        period=renta_income_aggregation_period(year, "1T"),
        modelo="130",
        target_casilla_id=validated_casilla_id("gastos-deducibles-previos"),
        accept_activity_marker=True,
        operation=operation,
    )
    assert quarter.issues == ()
    assert sum((o.deductible_amount for o in quarter.observations), Decimal("0.00")) == _CUOTA

    annual = aggregate_renta_ledger_expenses(
        catalogue,
        build_invoice_catalogue(()),
        bucket_id=str(PROFILE_ID),
        period=renta_income_aggregation_period(year, "0A"),
        profile_year=year,
        operation=operation,
    )
    assert annual.casilla_values[validated_casilla_id("0186")] == _CUOTA


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_category_or_a_decided_classification_is_offered_nothing(
    year: int, secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    _imported(secure_objects, operation, _statement(tmp_path / "n26.csv", year))
    reta = _rows(secure_objects, operation=operation)[_TGSS]
    stated = reta.model_copy(update={"category_id": "material_oficina"})
    # What a classification rule the person wrote leaves on the movement at import.
    ruled = reta.model_copy(update={"business_classification": BusinessClassification.PERSONAL})

    assert (
        ledger_list_rows((stated,), language=OutputLanguage.ES, operation=operation)[0].public_payee_classification
        is None
    )
    assert (
        ledger_list_rows((ruled,), language=OutputLanguage.ES, operation=operation)[0].public_payee_classification
        is None
    )
