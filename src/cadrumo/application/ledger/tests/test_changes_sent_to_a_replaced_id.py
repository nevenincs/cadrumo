"""Every operation that changes a movement names its new id when the request names one an edit replaced.

An edit of a movement's own facts gives it a new id. A caller that wrote the old one
down must learn the id to use, not that the movement never existed, whichever
operation it sends the change to. Each case drives the real registered executor
against an in-memory ledger that holds the edited movement alone.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from ....core.external_constants import OutputLanguage
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.errors import TransactionIdPrefixError
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...operations.error_detail import build_operation_error_detail
from ...operations.models import OperationRequest
from ...operations.operation_definition import OperationDefinition
from ...operations.owner import OperationExecutorContext
from ...operations.refusal_evidence import OperationRefusalEvidence
from .. import (
    allocate_operation,
    attachment_mutation_operation,
    batch_update_operation,
    classify_operation,
    lifecycle_mutation_operation,
    link_operation,
    merge_operation,
    operator_iva_operation,
    purchase_evidence_release_operation,
    remove_operation,
    row_batch_operation,
    split_operation,
    unlink_operation,
)
from ..action_ports import LedgerActionPorts, LedgerActionPortsFactory
from ..attachment_mutation_operation import LedgerAttachmentValidationRefusedError
from ..manual_update import update_manual_transaction_fields
from ..models import ManualLedgerTransactionPatch
from .ledger_input_rule_support import Cancellation, RecordingEvents, RecordingOperands
from .test_classification_rule_plan import BUCKET, ClassificationScenario, transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_INVOICE = "a" * 64
_EVIDENCE = "b" * 64
_UNKNOWN = "e" * 64


@dataclass(frozen=True)
class _Ledger:
    """A ledger whose one movement was edited: the id it had, and the row it is now."""

    ports: LedgerActionPorts
    replaced_id: str
    current: Transaction

    def rows(self) -> tuple[Transaction, ...]:
        return tuple(
            every_transaction(self.ports.transaction_repository, operation=self.ports.operation).transactions.values()
        )


@pytest.fixture
def ledger(operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Ledger]:
    """Store one movement and correct its description, which gives it a new id."""
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: BUCKET)
    monkeypatch.setattr(lifecycle_mutation_operation, "require_active_bucket_id", lambda: BUCKET)
    first = transaction(provider_id="replaced-id", description="Office rent")
    ports = ClassificationScenario(
        TransactionCatalogue.from_transactions((first,), authority=operation), operation=operation
    ).ports
    update_manual_transaction_fields(
        bucket_id=BUCKET,
        transaction_id=first.transaction_id,
        patch=ManualLedgerTransactionPatch(description="Office rent, corrected"),
        actor="operator",
        source_command="test",
        ports=ports,
    )
    held = _Ledger(ports, first.transaction_id, first)
    (current,) = held.rows()
    assert current.transaction_id != first.transaction_id
    yield _Ledger(ports, first.transaction_id, current)


async def _run(
    ledger: _Ledger, executor_type: Callable[..., Any], definition_id: str, payload: BaseModel
) -> tuple[object, BaseModel | None, list[OperationEffect]]:
    """Execute the request, read by the request type its definition registers."""
    events, operands = RecordingEvents(), RecordingOperands()
    subject = profile_operation_subject(BUCKET)
    context = SimpleNamespace(
        identity=SimpleNamespace(definition_id=definition_id, subject_ref=subject),
        authority_operation=ledger.ports.operation,
        cancellation=Cancellation(),
        events=events,
        operands=operands,
    )
    executor = executor_type(cast(LedgerActionPortsFactory, lambda **_kwargs: ledger.ports))
    request = OperationRequest[BaseModel](definition_id=definition_id, subject_ref=subject, payload=payload)
    try:
        returned: object = await executor.execute(request, cast(OperationExecutorContext, context))
    except (TransactionIdPrefixError, LedgerAttachmentValidationRefusedError) as error:
        returned = error
    return returned, operands.value, events.effects


def _unused_ports(**_kwargs: object) -> LedgerActionPorts:
    raise AssertionError("a definition opens no ports")


@dataclass(frozen=True)
class _Single:
    """One operation that changes one movement: how it is registered, run and asked."""

    build: Callable[..., OperationDefinition]
    executor: Callable[..., Any]
    fields: dict[str, object]
    #: The request field that names the movement.
    names: str = "transaction_id"


_STAMP = f"{filing_year_envelope().horizon}-04-10T09:30:00+00:00"
_SINGLE = {
    "classify": _Single(
        classify_operation.build_ledger_classify_definition,
        classify_operation.LedgerClassifyExecutor,
        {"patch": {"business_classification": "PERSONAL"}, "patch_fields": ("business_classification",)},
    ),
    "iva": _Single(
        operator_iva_operation.build_ledger_operator_iva_definition,
        operator_iva_operation.LedgerOperatorIvaExecutor,
        {"iva_category": "domestic_standard"},
    ),
    "allocate": _Single(
        allocate_operation.build_ledger_allocate_definition,
        allocate_operation.LedgerAllocateExecutor,
        {"business_pct": "1"},
    ),
    "link": _Single(
        link_operation.build_ledger_link_definition, link_operation.LedgerLinkExecutor, {"invoice_id": _INVOICE}
    ),
    "unlink": _Single(
        unlink_operation.build_ledger_unlink_definition,
        unlink_operation.LedgerUnlinkExecutor,
        {
            "invoice_id": _INVOICE,
            "expected_modified_at": _STAMP,
            "expected_invoice_linked_transaction_ids": (),
        },
    ),
    "release": _Single(
        purchase_evidence_release_operation.build_ledger_purchase_evidence_release_definition,
        purchase_evidence_release_operation.LedgerPurchaseEvidenceReleaseExecutor,
        {
            "expected_purchase_invoice_evidence_id": _EVIDENCE,
            "expected_modified_at": _STAMP,
            "disposition": "detach",
        },
    ),
    "remove": _Single(
        remove_operation.build_ledger_remove_definition, remove_operation.LedgerRemoveExecutor, {"reason": "twice"}
    ),
    "merge": _Single(
        merge_operation.build_ledger_merge_definition, merge_operation.LedgerMergeExecutor, {}, names="child_ids"
    ),
    "split": _Single(
        split_operation.build_ledger_split_definition,
        split_operation.LedgerSplitExecutor,
        {"children": ({"amount": "4", "description": "a"}, {"amount": "6", "description": "b"})},
    ),
    "attach": _Single(
        attachment_mutation_operation.build_ledger_attach_definition,
        attachment_mutation_operation.LedgerAttachExecutor,
        {"purchase_invoice_evidence_id": _EVIDENCE},
    ),
    "detach": _Single(
        attachment_mutation_operation.build_ledger_detach_definition,
        attachment_mutation_operation.LedgerDetachExecutor,
        {"attachment_ids": (_EVIDENCE,)},
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _SINGLE)
async def test_a_change_of_one_movement_is_refused_with_the_id_it_carries_now(ledger: _Ledger, name: str) -> None:
    case = _SINGLE[name]
    definition = case.build(_unused_ports)
    named: object = (ledger.replaced_id, _UNKNOWN) if case.names == "child_ids" else ledger.replaced_id
    payload = definition.request_type.model_validate({"profile_id": UUID(BUCKET), case.names: named, **case.fields})

    returned, stored, effects = await _run(ledger, case.executor, definition.definition_id, payload)

    assert isinstance(returned, Exception), returned
    # The supervisor stores this detail for the caller only when the definition opts in.
    assert definition.public_error_detail
    detail = build_operation_error_detail(returned)
    assert detail is not None and detail.refusal_words is not None
    assert ledger.current.transaction_id in detail.refusal_words
    assert stored is None
    # The lookup comes before any write, so the caller is never told the outcome is unknown.
    assert effects[-1:] in ([], [OperationEffect.NONE])
    assert ledger.rows() == (ledger.current,)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["unlink", "release"])
async def test_an_id_no_movement_ever_had_keeps_its_typed_refusal(ledger: _Ledger, name: str) -> None:
    case = _SINGLE[name]
    definition = case.build(_unused_ports)
    payload = definition.request_type.model_validate(
        {"profile_id": UUID(BUCKET), "transaction_id": _UNKNOWN, **case.fields}
    )

    returned, stored, _effects = await _run(ledger, case.executor, definition.definition_id, payload)

    assert isinstance(returned, OperationRefusalEvidence)
    assert stored is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("language", list(OutputLanguage))
@pytest.mark.parametrize("verb", ["Archive", "Stash", "Restore", "Exclude"])
async def test_a_lifecycle_change_is_refused_in_words_with_the_id_it_carries_now(
    ledger: _Ledger, verb: str, language: OutputLanguage
) -> None:
    build = getattr(lifecycle_mutation_operation, f"build_ledger_{verb.lower()}_definition")
    definition = build(_unused_ports)
    payload = definition.request_type.model_validate(
        {
            "profile_id": UUID(BUCKET),
            "transaction_id": ledger.replaced_id,
            "reason": "kept apart",
            "output_language": language,
        }
    )

    returned, stored, effects = await _run(
        ledger, getattr(lifecycle_mutation_operation, f"Ledger{verb}Executor"), definition.definition_id, payload
    )

    assert isinstance(returned, OperationRefusalEvidence)
    assert stored is not None
    (message,) = cast(Any, stored).result.validation.messages
    assert ledger.current.transaction_id in message
    assert "application.ledger" not in message
    assert effects == [OperationEffect.NONE]


def _batch_rows(ledger: _Ledger, **fields: object) -> tuple[dict[str, object], ...]:
    stamp = ledger.current.modified_at.isoformat()
    return tuple(
        {"transaction_id": named, "expected_modified_at": stamp, **fields} for named in (ledger.replaced_id, _UNKNOWN)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["preview", "exclude", "link", "attach"])
async def test_a_batch_row_says_the_id_its_movement_carries_now(ledger: _Ledger, name: str) -> None:
    extra: dict[str, object] = {}
    if name == "preview":
        definition = batch_update_operation.build_ledger_batch_update_preview_definition(_unused_ports)
        executor: Callable[..., Any] = batch_update_operation.LedgerBatchUpdatePreviewExecutor
        rows = _batch_rows(ledger, properties={"fields": ("notes",), "notes": "seen"})
    else:
        definition = row_batch_operation.build_ledger_row_batch_definition(
            cast(Any, f"ledger.{name}.batch"), _unused_ports
        )
        executor = getattr(row_batch_operation, f"Ledger{name.title()}BatchExecutor")
        own: dict[str, dict[str, object]] = {
            "exclude": {},
            "link": {"invoice_id": _INVOICE},
            "attach": {"purchase_invoice_evidence_id": _EVIDENCE},
        }
        rows = _batch_rows(ledger, **own[name])
        extra = {"reason": "not of this activity"} if name == "exclude" else {}
    payload = definition.request_type.model_validate({"profile_id": UUID(BUCKET), "rows": rows, **extra})

    _returned, stored, _effects = await _run(ledger, executor, definition.definition_id, payload)

    assert stored is not None
    body = stored.model_dump(mode="json")
    answered = (body.get("result") or body)["rows"]
    replaced, unknown = answered
    assert (replaced["outcome"], replaced["cause"]) == ("conflict", "not_found")
    (message,) = replaced["messages"]
    assert ledger.current.transaction_id in message
    assert (unknown["cause"], tuple(unknown["messages"])) == ("not_found", ())
    assert ledger.rows() == (ledger.current,)
