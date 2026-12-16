"""A ledger door refuses a row its governed row rules refuse, through the real encrypted repository.

The governed cross-field rules (the gross reconstitution, the withholding gap,
the art. 20.Uno exemption article and the cash-accounting axis) run where the
transaction repository writes a row, under the operation's pinned authority.
These cases drive the registered classify, batch classify and update executors,
and the catalogue replacement helper, against a real active-profile store, so
each refusal below is the repository's own: what the person reads, what is
logged, and that the stored catalogue revision does not move.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from .....application.ledger import update_contracts, update_operation
from .....application.ledger.action_ports import LedgerActionPorts
from .....application.ledger.actions_common import replace_transaction
from .....application.ledger.bulk_classify_operation import (
    LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerBulkClassifyExecutionResult,
    LedgerBulkClassifyExecutor,
    LedgerBulkClassifyRequest,
)
from .....application.ledger.classify_operation import LedgerClassifyExecutor
from .....application.ledger.classify_requests import (
    LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
    LedgerClassifyPatch,
    LedgerClassifyPatchField,
    LedgerClassifyRequest,
)
from .....application.ledger.classify_result_contracts import LedgerClassifyExecutionResult
from .....application.ledger.models import BulkClassifyResult
from .....application.ledger.own_account_ports import OwnAccountRepositoryProtocol
from .....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from .....application.ledger.tests.bulk_classify_operation_support import CommitFence, EffectEvents, PrivateOperands
from .....application.operations.models import OperationRequest
from .....application.operations.owner import OperationExecutorContext
from .....application.operations.refusal_evidence import OperationRefusalEvidence
from .....core.external_constants import OutputLanguage
from .....core.i18n.render import tr
from .....core.operations import OperationEffect, profile_operation_subject
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.iva.schema import IvaCashAccountingTreatment
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_BUCKET_ID = "45454545-4545-4545-8545-454545454545"
_PROFILE = UUID(_BUCKET_ID)
_NOW = datetime(filing_year_envelope().horizon, 5, 4, 9, 30, tzinfo=UTC)
_BOOKED = date(filing_year_envelope().horizon, 5, 2)
_ACTIVITY_CATEGORY = "actividad_economica"
_EDUCATION = "art_20_uno_9"


def _row(
    key: str,
    amount: Decimal,
    *,
    direction: TransactionDirection,
    classification: BusinessClassification,
    split: tuple[Decimal, Decimal] | None = None,
) -> Transaction:
    """One stored movement; ``split`` is its declared base and IVA amount at 21 %."""
    raw = RawTransaction(
        provider_transaction_id=key,
        booked_date=_BOOKED,
        value_date=_BOOKED,
        amount=amount,
        currency="EUR",
        counterparty="Contraparte SL",
        description=f"Movement {key}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=_NOW,
            provider_name="test",
        ),
        raw_fields={},
    )
    fields: dict[str, object] = {
        "raw": raw,
        "direction": direction,
        "business_classification": classification,
        "source_jurisdiction": "ES",
        "group_label": None,
        "created_at": _NOW,
        "modified_at": _NOW,
    }
    if split is not None:
        fields |= {"taxable_base": split[0], "iva_rate": Decimal("0.21"), "iva_amount": split[1]}
    return Transaction.model_validate(fields)


def _unused_own_accounts(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"unexpected own-account lookup for {bucket_id}")


class _StoredLedger:
    """One active profile whose ledger ports are the production repositories over its encrypted store."""

    def __init__(self, objects: SecureObjectRepository, ports: LedgerActionPorts) -> None:
        self.objects = objects
        self.ports = ports
        self.operation = ports.operation
        self.fence = CommitFence()
        self.events = EffectEvents()
        self.operands = PrivateOperands()

    def repository(self) -> TransactionCatalogueRepository:
        return TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=self.objects)

    def store(self, row: Transaction, *, operation: PinnedAuthorityOperation) -> str:
        self.repository().insert_with_secure_object_writes((row,), (), operation=operation)
        return row.transaction_id

    def revision(self, *, operation: PinnedAuthorityOperation) -> str:
        return self.repository().load_revisioned(operation=operation)[1]

    def row(self, transaction_id: str, *, operation: PinnedAuthorityOperation) -> Transaction:
        return every_transaction(self.repository(), operation=operation).transactions[transaction_id]

    def compose(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        assert bucket_id == _BUCKET_ID
        assert operation is self.operation
        return self.ports

    def context(self, definition_id: str) -> OperationExecutorContext:
        return cast(
            OperationExecutorContext,
            SimpleNamespace(
                identity=SimpleNamespace(
                    definition_id=definition_id, subject_ref=profile_operation_subject(_BUCKET_ID)
                ),
                authority_operation=self.operation,
                cancellation=self.fence,
                events=self.events,
                operands=self.operands,
            ),
        )


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[_StoredLedger]:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: _BUCKET_ID)
    with (
        isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=_BUCKET_ID) as runtime,
        ledger_ports_for_test(bucket_id=_BUCKET_ID, objects=runtime.repository) as ports,
    ):
        yield _StoredLedger(runtime.repository, ports)


# ---- Single classify: the withholding gap and the exemption article ---------------------------

# A received invoice of 4000.00 plus 840.00 IVA, settled net of a 600.00 withholding.
_CLASSIFY_CASH = Decimal("4240.00")


def _classify(ledger: _StoredLedger, transaction_id: str, patch: dict[str, str]) -> LedgerClassifyExecutionResult:
    """Run the registered single classify and return the private result it stored."""
    request = OperationRequest[LedgerClassifyRequest](
        definition_id=LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=LedgerClassifyRequest(
            profile_id=_PROFILE,
            transaction_id=transaction_id[:12],
            patch=LedgerClassifyPatch.model_validate(patch),
            patch_fields=cast(tuple[LedgerClassifyPatchField, ...], tuple(sorted(patch))),
        ),
    )
    executor = LedgerClassifyExecutor(ledger.compose)
    asyncio.run(executor.execute(request, ledger.context(LEDGER_CLASSIFY_OPERATION_DEFINITION_ID)))
    return cast(LedgerClassifyExecutionResult, ledger.operands.values[-1])


def _unclassified_receipt(
    ledger: _StoredLedger, key: str, amount: Decimal, *, operation: PinnedAuthorityOperation
) -> str:
    return ledger.store(
        _row(
            key,
            amount,
            direction=TransactionDirection.INCOMING,
            classification=BusinessClassification.NOT_YET_PROCESSED,
        ),
        operation=operation,
    )


def _substrate(taxable_base: str, iva_amount: str) -> dict[str, str]:
    return {
        "business_classification": "BUSINESS",
        "taxable_base": taxable_base,
        "iva_rate": "0.21",
        "iva_amount": iva_amount,
    }


def test_a_substrate_above_the_cash_is_refused_as_a_missing_withholding_category(ledger: _StoredLedger) -> None:
    """The refusal carries the typed kind the window's blocker is built from, and writes nothing."""
    stored = _unclassified_receipt(ledger, "withholding-row", _CLASSIFY_CASH, operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())

    result = _classify(ledger, stored, _substrate("4000", "840"))

    assert result.outcome == "validation_error"
    assert result.validation_kind == "needs_withholding_category"
    assert ledger.revision(operation=pinned_operation_for_tests()) == before
    assert ledger.events.effects[-1] is OperationEffect.NONE


def test_a_gap_no_category_explains_stays_the_bare_input_refusal(ledger: _StoredLedger) -> None:
    """A substrate below the cash is an unrecorded surcharge, which no IRPF category settles."""
    stored = _unclassified_receipt(ledger, "withholding-row", _CLASSIFY_CASH, operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())

    result = _classify(ledger, stored, _substrate("1000", "210"))

    assert result.outcome == "validation_error"
    assert result.validation_kind == "input"
    assert ledger.revision(operation=pinned_operation_for_tests()) == before


def test_an_article_on_a_row_that_is_not_domestic_exempt_is_refused(ledger: _StoredLedger) -> None:
    """The article qualifies only a domestic exempt row, so it is refused beside another IVA category."""
    stored = _unclassified_receipt(ledger, "exempt-lesson", Decimal("300.00"), operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())

    result = _classify(
        ledger,
        stored,
        {"business_classification": "BUSINESS", "iva_category": "domestic_general", "exemption_article": _EDUCATION},
    )

    assert result.outcome == "validation_error"
    assert any("exemption_article" in message for message in result.validation_messages)
    assert ledger.revision(operation=pinned_operation_for_tests()) == before
    assert ledger.row(stored, operation=pinned_operation_for_tests()).exemption_article is None


# ---- Batch classify: the row's reason is the registered refusal -------------------------------

# A received invoice of 2000.00 plus 420.00 IVA, settled net of a 300.00 withholding.
_BATCH_CASH = Decimal("2120.00")
_BATCH_BASE = Decimal("2000.00")
_BATCH_CUOTA = Decimal("420.00")
_BATCH_HEADER = "transaction_id,classification,taxable_base,iva_rate,iva_amount\n"


def _business_receipt(ledger: _StoredLedger, key: str, amount: Decimal, *, operation: PinnedAuthorityOperation) -> str:
    return ledger.store(
        _row(key, amount, direction=TransactionDirection.INCOMING, classification=BusinessClassification.BUSINESS),
        operation=operation,
    )


def _batch(ledger: _StoredLedger, csv_text: str, *, language: OutputLanguage) -> BulkClassifyResult:
    """Run one table through the registered batch executor, in the language it asks for."""
    request = OperationRequest[LedgerBulkClassifyRequest](
        definition_id=LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=LedgerBulkClassifyRequest(profile_id=_PROFILE, csv_text=csv_text, output_language=language),
    )
    executor = LedgerBulkClassifyExecutor(ledger.compose)
    asyncio.run(executor.execute(request, ledger.context(LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID)))
    result = cast(LedgerBulkClassifyExecutionResult, ledger.operands.values[-1]).projection.result
    assert result is not None
    return result


@pytest.mark.parametrize("language", [OutputLanguage.EN, OutputLanguage.ES])
def test_the_batch_says_why_a_net_of_withholding_row_was_not_taken(
    language: OutputLanguage, ledger: _StoredLedger
) -> None:
    """The row's reason is the registered refusal, not Pydantic's arithmetic report."""
    stored = _business_receipt(ledger, "withholding-row", _BATCH_CASH, operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())

    result = _batch(ledger, _BATCH_HEADER + f"{stored},BUSINESS,{_BATCH_BASE},0.21,{_BATCH_CUOTA}\n", language=language)

    assert result.applied == 0
    assert len(result.failures) == 1
    reason = result.failures[0].reason
    assert reason == tr("errors.error.ledger_gross_above_cash_needs_withholding_category", locale=language.value)
    for leaked in ("pydantic", "taxable_base", "iva_amount", "validation error"):
        assert leaked not in reason.lower()
    assert ledger.revision(operation=pinned_operation_for_tests()) == before


def test_a_rule_breaking_row_is_refused_on_its_own_and_the_batch_applies_the_rest(ledger: _StoredLedger) -> None:
    """One row the governed rules refuse fails alone; the valid row beside it is stored."""
    refused = _business_receipt(ledger, "withholding-row", _BATCH_CASH, operation=pinned_operation_for_tests())
    # 1000.00 plus 210.00 IVA reconstitutes the 1210.00 that moved.
    valid = _business_receipt(ledger, "plain-row", Decimal("1210.00"), operation=pinned_operation_for_tests())
    refused_before = ledger.row(refused, operation=pinned_operation_for_tests())

    result = _batch(
        ledger,
        _BATCH_HEADER
        + f"{refused},BUSINESS,{_BATCH_BASE},0.21,{_BATCH_CUOTA}\n"
        + f"{valid},BUSINESS,1000.00,0.21,210.00\n",
        language=OutputLanguage.EN,
    )

    assert result.applied == 1
    (failure,) = result.failures
    assert failure.transaction_id == refused
    assert failure.reason == tr("errors.error.ledger_gross_above_cash_needs_withholding_category", locale="en")
    stored = every_transaction(ledger.repository(), operation=pinned_operation_for_tests()).transactions
    assert stored[refused] == refused_before
    (applied,) = (row for row in stored.values() if row.transaction_id != refused)
    assert (applied.taxable_base, applied.iva_amount) == (Decimal("1000.00"), Decimal("210.00"))


# ---- Update: an amount the split no longer matches --------------------------------------------


def _office_rent(ledger: _StoredLedger, *, operation: PinnedAuthorityOperation) -> Transaction:
    """A stored business expense of 800.00 split into 661.16 base and 138.84 IVA at 21 %."""
    row = _row(
        "amount-correction-row",
        Decimal("800.00"),
        direction=TransactionDirection.OUTGOING,
        classification=BusinessClassification.BUSINESS,
        split=(Decimal("661.16"), Decimal("138.84")),
    )
    ledger.store(row, operation=operation)
    return row


def _correct(
    ledger: _StoredLedger, stored: Transaction, *, language: OutputLanguage = OutputLanguage.EN, **patch: str
) -> str | OperationRefusalEvidence:
    executor = update_operation.LedgerUpdateExecutor(
        ledger.compose, own_account_repository_factory=_unused_own_accounts
    )
    request = OperationRequest[update_contracts.LedgerUpdateRequest](
        definition_id=update_contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=update_contracts.LedgerUpdateRequest(
            profile_id=_PROFILE,
            transaction_id=stored.transaction_id[:12],
            patch=update_contracts.LedgerUpdatePatch.model_validate(patch),
            patch_fields=cast(tuple[update_contracts.LedgerUpdatePatchField, ...], tuple(sorted(patch))),
            output_language=language,
        ),
    )
    return asyncio.run(
        executor.execute(request, ledger.context(update_contracts.LEDGER_UPDATE_OPERATION_DEFINITION_ID))
    )


@pytest.mark.parametrize("language", [OutputLanguage.EN, OutputLanguage.ES])
def test_a_new_amount_the_split_no_longer_matches_is_refused_with_a_sentence_naming_the_figures(
    language: OutputLanguage, ledger: _StoredLedger
) -> None:
    stored = _office_rent(ledger, operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())
    catalogue_before = every_transaction(ledger.repository(), operation=pinned_operation_for_tests()).transactions
    events_before = ledger.ports.bucket_event_repository.load().events

    outcome = _correct(ledger, stored, language=language, amount="850")

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == update_contracts.LEDGER_UPDATE_VALIDATION_REFUSAL_CODE
    assert ledger.events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    detail = ledger.operands.values[-1]
    assert isinstance(detail, update_contracts.LedgerUpdateExecutionResult)
    assert detail.outcome == "validation_error"
    (sentence,) = detail.validation_messages
    assert sentence == tr(
        "errors.error.ledger_gross_does_not_reconstitute",
        locale=language.value,
        reconstituted=Decimal("800.00"),
        expected=Decimal("850.00"),
    )
    assert "800.00" in sentence and "850.00" in sentence
    for developer_text in ("taxable_base", "iva_amount", "recargo_amount", "--recargo", "to the cent"):
        assert developer_text not in sentence
    assert ledger.revision(operation=pinned_operation_for_tests()) == before
    assert set(catalogue_before) == {stored.transaction_id}
    assert (
        every_transaction(ledger.repository(), operation=pinned_operation_for_tests()).transactions == catalogue_before
    )
    assert ledger.ports.bucket_event_repository.load().events == events_before


class _Lines:
    """The log sink: the logger delivers on another thread, so the test reads what it was handed."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, template: str, *arguments: object) -> None:
        self.lines.append(template % arguments)


def test_the_refusal_is_logged_with_the_rule_that_refused_and_no_figure(
    ledger: _StoredLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = _Lines()
    monkeypatch.setattr(update_operation, "_log", sink)
    stored = _office_rent(ledger, operation=pinned_operation_for_tests())

    _correct(ledger, stored, amount="850")

    (line,) = sink.lines
    assert line.startswith("ledger update refused ")
    assert "ERROR_TRANSACTION_VALIDATION:errors.error.ledger_gross_does_not_reconstitute" in line
    for figure in ("850", "800", "661", "138"):
        assert figure not in line


# ---- Catalogue replacement: the cash-accounting axis ------------------------------------------


def test_a_replacement_breaking_the_cash_accounting_axis_is_refused(ledger: _StoredLedger) -> None:
    """TEETH: cross-field invariants are re-checked on the newcomer where it is written, not assumed."""
    first = _row(
        "member-check",
        Decimal("18.50"),
        direction=TransactionDirection.OUTGOING,
        classification=BusinessClassification.BUSINESS,
    )
    ledger.store(first, operation=pinned_operation_for_tests())
    before = ledger.revision(operation=pinned_operation_for_tests())
    forged = first.model_copy(
        update={"cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"), "operation_date": None},
    )
    repository = ledger.repository()
    replaced = replace_transaction(
        every_transaction(repository, operation=pinned_operation_for_tests()),
        old_transaction_id=first.transaction_id,
        replacement=forged,
    )

    with pytest.raises(LedgerWriteRefusedBeforeWriteError) as refused:
        repository.save(replaced, operation=pinned_operation_for_tests())

    assert isinstance(refused.value.__cause__, (TransactionValidationError, ValidationError))
    assert "operation_date" in str(refused.value.__cause__)
    assert ledger.revision(operation=pinned_operation_for_tests()) == before
    assert ledger.row(first.transaction_id, operation=pinned_operation_for_tests()) == first
