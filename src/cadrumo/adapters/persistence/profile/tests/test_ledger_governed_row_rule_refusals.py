"""A ledger door refuses a row its governed row rules refuse, and takes one whose amounts disagree.

The governed cross-field rules (the art. 20.Uno exemption article and the
cash-accounting axis) run where the transaction repository writes a row, under
the operation's pinned authority. Amounts that do not agree with each other are
no such rule: the row is stored as written and served with a mark naming the
field. These cases drive the registered add, classify, batch classify and update
executors, and the catalogue replacement helper, against a real active-profile
store.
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
from .....application.ledger.add_operation import LedgerAddExecutor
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
from .....application.ledger.ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LedgerAddExecutionResult,
    LedgerAddRequest,
)
from .....application.ledger.models import BulkClassifyResult
from .....application.ledger.own_account_ports import OwnAccountRepositoryProtocol
from .....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from .....application.ledger.tests.bulk_classify_operation_support import CommitFence, EffectEvents, PrivateOperands
from .....application.operations.models import OperationRequest
from .....application.operations.owner import OperationExecutorContext
from .....application.operations.refusal_evidence import OperationRefusalEvidence
from .....application.prorrata_register.ports import ProrrataRegisterServiceRepositoryProtocol
from .....core.external_constants import OutputLanguage
from .....core.i18n.render import tr
from .....core.operations import profile_operation_subject
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.iva.schema import IvaCashAccountingTreatment, IvaCategory, IvaExemptionArticle
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ready_profile_support import seed_ready_profile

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
    exempt: bool = False,
) -> Transaction:
    """One stored movement; ``split`` is its declared base and IVA amount at 21 %, ``exempt`` an exempt lesson."""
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
    if exempt:
        fields |= {
            "iva_category": IvaCategory("domestic_exempt"),
            "exemption_article": IvaExemptionArticle(_EDUCATION),
        }
    return Transaction.model_validate(fields)


def _unused_own_accounts(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"unexpected own-account lookup for {bucket_id}")


def _unused_prorrata_register(**_: object) -> ProrrataRegisterServiceRepositoryProtocol:
    raise AssertionError("an add naming no prorrata must not reach the register")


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
        del operation
        return self.repository().load_revision()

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


# ---- Add: base plus cuota that is not the amount ----------------------------------------------


def test_an_added_movement_whose_figures_disagree_is_stored_and_served_marked(ledger: _StoredLedger) -> None:
    """100.00 plus 50.00 is not the 121.00 that moved: the row is written and the answer names the field."""
    seed_ready_profile(bucket_id=_BUCKET_ID, at=_NOW)
    request = OperationRequest[LedgerAddRequest](
        definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET_ID),
        payload=LedgerAddRequest(
            profile_id=_PROFILE,
            booked_date=_BOOKED.isoformat(),
            amount="121.00",
            direction="OUTGOING",
            description="synthetic office materials",
            business_classification="BUSINESS",
            taxable_base="100.00",
            iva_rate="0.21",
            iva_amount="50.00",
        ),
    )
    executor = LedgerAddExecutor(ledger.compose, _unused_prorrata_register, _unused_own_accounts)

    outcome = asyncio.run(executor.execute(request, ledger.context(LEDGER_ADD_OPERATION_DEFINITION_ID)))

    assert not isinstance(outcome, OperationRefusalEvidence)
    (stored,) = every_transaction(ledger.repository(), operation=pinned_operation_for_tests()).transactions.values()
    assert (stored.raw.amount, stored.taxable_base, stored.iva_amount) == (
        Decimal("121.00"),
        Decimal("100.00"),
        Decimal("50.00"),
    )
    answer = ledger.operands.values[-1]
    assert isinstance(answer, LedgerAddExecutionResult)
    assert answer.outcome == "created"
    assert answer.result is not None and answer.result.transaction is not None
    assert answer.result.transaction.transaction_id == stored.transaction_id
    mark = answer.result.transaction.amount_inconsistency
    assert mark is not None
    assert mark.field == "taxable_base"
    assert "150.00" in mark.words and "121.00" in mark.words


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


@pytest.mark.parametrize(
    ("taxable_base", "iva_amount", "field"),
    [("4000", "840", "irpf_category"), ("1000", "210", "taxable_base")],
    ids=["above the cash", "below the cash"],
)
def test_a_substrate_the_cash_does_not_match_is_stored_and_served_marked(
    taxable_base: str, iva_amount: str, field: str, ledger: _StoredLedger
) -> None:
    """Above the cash only a withholding category settles the gap; below it, an unrecorded surcharge."""
    stored = _unclassified_receipt(ledger, "withholding-row", _CLASSIFY_CASH, operation=pinned_operation_for_tests())

    result = _classify(ledger, stored, _substrate(taxable_base, iva_amount))

    assert result.outcome == "classified"
    assert result.validation_kind == "none"
    row = ledger.row(stored, operation=pinned_operation_for_tests())
    assert (row.taxable_base, row.iva_amount) == (Decimal(taxable_base), Decimal(iva_amount))
    assert result.result is not None and result.result.transaction is not None
    mark = result.result.transaction.amount_inconsistency
    assert mark is not None
    assert mark.field == field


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


# ---- Batch classify: a row fails alone, and only for a rule -----------------------------------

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


def test_the_batch_stores_a_net_of_withholding_row_as_written(ledger: _StoredLedger) -> None:
    """2420.00 declared against the 2120.00 that moved is applied like any other row."""
    stored = _business_receipt(ledger, "withholding-row", _BATCH_CASH, operation=pinned_operation_for_tests())

    result = _batch(
        ledger,
        _BATCH_HEADER + f"{stored},BUSINESS,{_BATCH_BASE},0.21,{_BATCH_CUOTA}\n",
        language=OutputLanguage.ES,
    )

    assert result.applied == 1
    assert result.failures == ()
    row = ledger.row(stored, operation=pinned_operation_for_tests())
    assert (row.taxable_base, row.iva_amount) == (_BATCH_BASE, _BATCH_CUOTA)


def test_a_rule_breaking_row_is_refused_on_its_own_and_the_batch_applies_the_rest(ledger: _StoredLedger) -> None:
    """An exemption article cannot stay beside another IVA category, so that row fails alone."""
    refused = ledger.store(
        _row(
            "exempt-lesson",
            Decimal("300.00"),
            direction=TransactionDirection.INCOMING,
            classification=BusinessClassification.BUSINESS,
            exempt=True,
        ),
        operation=pinned_operation_for_tests(),
    )
    # 1000.00 plus 210.00 IVA reconstitutes the 1210.00 that moved.
    valid = _business_receipt(ledger, "plain-row", Decimal("1210.00"), operation=pinned_operation_for_tests())
    refused_before = ledger.row(refused, operation=pinned_operation_for_tests())

    result = _batch(
        ledger,
        "transaction_id,classification,iva_category,taxable_base,iva_rate,iva_amount\n"
        + f"{refused},BUSINESS,domestic_general,,,\n"
        + f"{valid},BUSINESS,domestic_general,1000.00,0.21,210.00\n",
        language=OutputLanguage.EN,
    )

    assert result.applied == 1
    (failure,) = result.failures
    assert failure.transaction_id == refused
    assert "pydantic" not in failure.reason.lower()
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
def test_a_new_amount_the_split_no_longer_matches_is_stored_with_a_sentence_naming_the_figures(
    language: OutputLanguage, ledger: _StoredLedger
) -> None:
    stored = _office_rent(ledger, operation=pinned_operation_for_tests())

    outcome = _correct(ledger, stored, language=language, amount="850")

    assert not isinstance(outcome, OperationRefusalEvidence)
    (row,) = every_transaction(ledger.repository(), operation=pinned_operation_for_tests()).transactions.values()
    assert (row.raw.amount, row.taxable_base, row.iva_amount) == (
        Decimal("850"),
        Decimal("661.16"),
        Decimal("138.84"),
    )
    detail = ledger.operands.values[-1]
    assert isinstance(detail, update_contracts.LedgerUpdateExecutionResult)
    assert detail.outcome == "updated"
    assert detail.result is not None and detail.result.transaction is not None
    mark = detail.result.transaction.amount_inconsistency
    assert mark is not None
    assert (mark.field, mark.words_language) == ("taxable_base", language)
    assert mark.words == tr(
        "errors.error.ledger_gross_does_not_reconstitute",
        locale=language.value,
        reconstituted=Decimal("800.00"),
        expected=Decimal("850.00"),
    )
    assert "800.00" in mark.words and "850.00" in mark.words
    for developer_text in ("taxable_base", "iva_amount", "recargo_amount", "--recargo", "to the cent"):
        assert developer_text not in mark.words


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

    _correct(ledger, stored, amount="850", taxable_base_eur="661.16")

    (line,) = sink.lines
    assert line.startswith("ledger update refused ")
    assert "ERROR_TRANSACTION_VALIDATION:errors.transaction.eur_figures.pair_incomplete" in line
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
