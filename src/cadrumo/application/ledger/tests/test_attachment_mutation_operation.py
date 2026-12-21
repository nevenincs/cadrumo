"""Attachment operation receipts preserve the canonical action's effect boundary."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ....application.ledger import attachment_mutation_operation as operation_module
from ....application.ledger.action_ports import LedgerActionPorts
from ....application.ledger.actions_common import verify_evidence_references
from ....application.ledger.attachment_mutation_operation import (
    LEDGER_ATTACH_OPERATION_DEFINITION_ID,
    LEDGER_DETACH_OPERATION_DEFINITION_ID,
    LedgerAttachExecutor,
    LedgerAttachmentExecutionResult,
    LedgerAttachmentProjection,
    LedgerAttachmentValidationRefusedError,
    LedgerAttachRequest,
    LedgerDetachExecutor,
    LedgerDetachRequest,
)
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.operations import profile_guard
from ....application.operations.error_detail import build_operation_error_detail, served_words_language
from ....application.operations.models import OperationRequest
from ....application.operations.owner import OperationExecutorContext
from ....application.review.filter import LedgerReviewStatus
from ....application.user_profile.access_errors import ProfileAccessRefusedError
from ....core.errors.error_codes import get_registered_error_code
from ....core.errors.hierarchy import CadrumoError
from ....core.i18n.render import tr
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.attachments.errors import AttachmentNotFoundError
from ....domain.attachments.protocols import AttachmentStoreProtocol
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.errors import TransactionAttachmentLinkedElsewhereError, TransactionValidationError
from .transaction_projection_support import ledger_transaction_projection

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_TRANSACTION_ID = "a" * 64
_ATTACHMENT_ID = "b" * 64
_AT = datetime(_HORIZON, 5, 8, 10, 15, tzinfo=UTC)


def _projection(
    *,
    operation_id: operation_module.LedgerAttachmentOperationId = LEDGER_ATTACH_OPERATION_DEFINITION_ID,
    attachment_ids: tuple[str, ...] = (_ATTACHMENT_ID,),
) -> LedgerAttachmentProjection:
    return LedgerAttachmentProjection(
        profile_id=_PROFILE,
        operation_id=operation_id,
        transaction=ledger_transaction_projection(
            transaction_id=_TRANSACTION_ID,
            date=f"{_HORIZON}-05-08",
            booked_date=f"{_HORIZON}-05-08",
            amount="1.00",
            direction="outgoing",
            counterparty="Supplier SL",
            description="Invoice payment",
            business_classification="not_yet_processed",
            business_pct=None,
            attachment_ids=attachment_ids,
            lifecycle_state="active",
            created_at=_AT.isoformat(),
            modified_at=_AT.isoformat(),
        ),
        review_status=LedgerReviewStatus.PENDING,
        bucket_event_ids=("e" * 64,),
    )


def _context(
    effects: list[OperationEffect],
    *,
    profile_id: UUID = _PROFILE,
    operation_id: operation_module.LedgerAttachmentOperationId = LEDGER_ATTACH_OPERATION_DEFINITION_ID,
    identity_definition_id: operation_module.LedgerAttachmentOperationId | None = None,
    phase_calls: list[str] | None = None,
    published: list[LedgerAttachmentExecutionResult] | None = None,
):
    active = False

    class Cancellation:
        @asynccontextmanager
        async def irreversible_section(self):
            nonlocal active
            assert not active
            active = True
            try:
                yield
            finally:
                active = False

    class Events:
        async def phase(self, phase: str) -> None:
            if phase_calls is not None:
                phase_calls.append(phase)
            assert phase == operation_id

        async def effect(self, effect: OperationEffect) -> None:
            if effect is OperationEffect.NONE and not effects:
                assert not active
            else:
                assert active
            effects.append(effect)

    class Operands:
        async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
            assert not active
            assert written_at.tzinfo is not None
            assert isinstance(operand, LedgerAttachmentExecutionResult)
            if published is not None:
                published.append(operand)
            return "d" * 64

    subject = profile_operation_subject(str(profile_id))
    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=operation_id if identity_definition_id is None else identity_definition_id,
                subject_ref=subject,
            ),
            authority_operation=object(),
            cancellation=Cancellation(),
            events=Events(),
            operands=Operands(),
        ),
    )


def _request() -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=LEDGER_ATTACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerAttachRequest(
            profile_id=_PROFILE,
            transaction_id=_TRANSACTION_ID[:12],
            attachment_ids=(_ATTACHMENT_ID,),
        ),
    )


def _detach_request() -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=LEDGER_DETACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerDetachRequest(
            profile_id=_PROFILE,
            transaction_id=_TRANSACTION_ID[:12],
            attachment_ids=(_ATTACHMENT_ID,),
        ),
    )


def _ports_factory_for(context: OperationExecutorContext):
    class TransactionRepository:
        bucket_id = str(_PROFILE)

        def load(self, *, operation: PinnedAuthorityOperation):
            return SimpleNamespace(transactions={_TRANSACTION_ID: SimpleNamespace(purchase_invoice_evidence_id=None)})

    return lambda *, bucket_id, operation: cast(
        LedgerActionPorts,
        SimpleNamespace(
            operation=operation,
            transaction_repository=TransactionRepository(),
            invoice_repository=SimpleNamespace(bucket_id=bucket_id),
            work_unit_repository=SimpleNamespace(bucket_id=bucket_id),
            calculation_repository=SimpleNamespace(bucket_id=bucket_id),
        ),
    )


@pytest.mark.asyncio
async def test_attach_marks_unknown_then_updated_and_publishes_outside_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects: list[OperationEffect] = []
    context = _context(effects)
    action_calls: list[dict[str, object]] = []

    def attach(**kwargs: object) -> object:
        action_calls.append(kwargs)
        assert effects == [OperationEffect.UNKNOWN]
        return SimpleNamespace(bucket_event_ids=("e" * 64,))

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        operation_module,
        "open_stored_transaction",
        lambda _prefix, repository, *, operation: (_TRANSACTION_ID, repository.load(operation=operation)),
    )
    monkeypatch.setattr(operation_module, "attach_manual_transaction_evidence", attach)
    monkeypatch.setattr(operation_module, "operation_projection", lambda *_args, **_kwargs: _projection())

    executor = LedgerAttachExecutor(_ports_factory_for(context))
    completed = await executor.execute(_request(), context)

    assert effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert isinstance(completed, str)
    assert action_calls[0]["bucket_id"] == str(_PROFILE)
    assert action_calls[0]["transaction_id"] == _TRANSACTION_ID
    assert action_calls[0]["attachment_ids"] == (_ATTACHMENT_ID,)


@pytest.mark.asyncio
async def test_attach_canonical_validation_refusal_restores_none_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects: list[OperationEffect] = []
    context = _context(effects)

    def attach(**_kwargs: object) -> object:
        raise TransactionValidationError("attachment reference is not valid")

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        operation_module,
        "open_stored_transaction",
        lambda _prefix, repository, *, operation: (_TRANSACTION_ID, repository.load(operation=operation)),
    )
    monkeypatch.setattr(operation_module, "attach_manual_transaction_evidence", attach)

    executor = LedgerAttachExecutor(_ports_factory_for(context))
    with pytest.raises(LedgerAttachmentValidationRefusedError) as raised:
        await executor.execute(_request(), context)

    assert effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert get_registered_error_code(raised.value).code == "REFUSED_LEDGER_ATTACHMENT_VALIDATION"
    # An unkeyed cause carries no free text into the refusal: its words are the code's own sentence.
    assert raised.value.translated_message is None
    detail = build_operation_error_detail(raised.value)
    assert detail is not None
    assert detail.refusal_words == tr(
        "errors.refused.refused_cli_validation_boundary", locale=served_words_language().value
    )
    assert "attachment reference is not valid" not in detail.refusal_words


def _store_holding(manifest: SimpleNamespace | None):
    """An attachment store whose one manifest is ``manifest``, or that holds none."""

    def load_manifest(attachment_id: str) -> SimpleNamespace:
        if manifest is None:
            raise AttachmentNotFoundError("no such manifest")
        return manifest

    return SimpleNamespace(load_manifest=load_manifest, verify_blob=lambda attachment_id: None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manifest", "key", "code"),
    [
        pytest.param(
            SimpleNamespace(bucket_id=str(_PROFILE), linked_transaction_ids=("c" * 64,)),
            "errors.transaction.attachment_linked_elsewhere",
            "REFUSED_LEDGER_ATTACHMENT_LINKED_ELSEWHERE",
            id="linked_to_another_movement",
        ),
        pytest.param(
            SimpleNamespace(bucket_id="another-profile", linked_transaction_ids=()),
            "errors.transaction.attachment_other_profile",
            "REFUSED_LEDGER_ATTACHMENT_VALIDATION",
            id="belongs_to_another_profile",
        ),
        pytest.param(
            None,
            "errors.transaction.attachment_not_found",
            "REFUSED_LEDGER_ATTACHMENT_VALIDATION",
            id="not_stored",
        ),
    ],
)
async def test_attach_of_a_document_the_ledger_cannot_take_is_refused_in_the_words_of_its_reason(
    monkeypatch: pytest.MonkeyPatch, manifest: SimpleNamespace | None, key: str, code: str
) -> None:
    effects: list[OperationEffect] = []
    published: list[LedgerAttachmentExecutionResult] = []
    context = _context(effects, published=published)

    def attach(**kwargs: object) -> object:
        # The real admission of an attachment reference, against the store this case holds.
        verify_evidence_references(
            ManualLedgerTransactionCommand(
                bucket_id=str(_PROFILE),
                booked_date=date(_HORIZON, 5, 8),
                amount=Decimal("1.00"),
                direction=TransactionDirection.OUTGOING,
                description="Invoice payment",
                attachment_ids=(_ATTACHMENT_ID,),
            ),
            transaction_id=_TRANSACTION_ID,
            invoice_repository=None,
            attachment_store=cast(AttachmentStoreProtocol, _store_holding(manifest)),
            operation=cast(PinnedAuthorityOperation, kwargs["operation"]),
        )
        raise AssertionError("the attachment reference was admitted")

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        operation_module,
        "open_stored_transaction",
        lambda _prefix, repository, *, operation: (_TRANSACTION_ID, repository.load(operation=operation)),
    )
    monkeypatch.setattr(operation_module, "attach_manual_transaction_evidence", attach)

    with pytest.raises(CadrumoError) as raised:
        await LedgerAttachExecutor(_ports_factory_for(context)).execute(_request(), context)

    # A real refusal: its own registered code, nothing written, no result published.
    assert get_registered_error_code(raised.value).code == code
    assert effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert published == []
    detail = build_operation_error_detail(raised.value)
    assert detail is not None
    assert detail.error_code == code
    language = served_words_language().value
    words = detail.refusal_words
    assert words == tr(key, locale=language, attachment_id=_ATTACHMENT_ID).strip()
    assert words != tr("errors.refused.refused_cli_validation_boundary", locale=language)
    assert _ATTACHMENT_ID in words


@pytest.mark.parametrize("locale", ["en", "es", "ca", "hu"])
def test_the_already_attached_refusal_names_the_action_not_a_command(locale: str) -> None:
    """The words a frontend shows for a document attached elsewhere are surface neutral in every language."""
    refusal = TransactionAttachmentLinkedElsewhereError(
        "attachment_id is linked to different ledger transactions", context={"attachment_id": _ATTACHMENT_ID}
    )
    key = get_registered_error_code(refusal).message_key
    assert key == refusal.translated_message == "errors.transaction.attachment_linked_elsewhere"
    words = tr(key, locale=locale, attachment_id=_ATTACHMENT_ID)
    assert words != key
    assert _ATTACHMENT_ID in words
    assert "aeat" not in words
    assert "`" not in words


@pytest.mark.asyncio
async def test_attach_reverse_manifest_failure_is_known_partial_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects: list[OperationEffect] = []
    context = _context(effects)

    def attach(**_kwargs: object) -> object:
        raise AttachmentNotFoundError("manifest disappeared after transaction commit")

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        operation_module,
        "open_stored_transaction",
        lambda _prefix, repository, *, operation: (_TRANSACTION_ID, repository.load(operation=operation)),
    )
    monkeypatch.setattr(operation_module, "attach_manual_transaction_evidence", attach)

    executor = LedgerAttachExecutor(_ports_factory_for(context))
    with pytest.raises(AttachmentNotFoundError):
        await executor.execute(_request(), context)

    assert effects == [OperationEffect.UNKNOWN, OperationEffect.PARTIAL]


@pytest.mark.asyncio
async def test_detach_marks_unknown_then_updated_and_publishes_outside_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects: list[OperationEffect] = []
    context = _context(effects, operation_id=LEDGER_DETACH_OPERATION_DEFINITION_ID)
    action_calls: list[dict[str, object]] = []

    def detach(**kwargs: object) -> object:
        action_calls.append(kwargs)
        assert effects == [OperationEffect.UNKNOWN]
        return SimpleNamespace(bucket_event_ids=("e" * 64,))

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(
        operation_module,
        "open_stored_transaction",
        lambda _prefix, repository, *, operation: (_TRANSACTION_ID, repository.load(operation=operation)),
    )
    monkeypatch.setattr(operation_module, "detach_manual_transaction_attachments", detach)
    monkeypatch.setattr(
        operation_module,
        "operation_projection",
        lambda profile_id, operation_id, _result, **_kwargs: _projection(
            operation_id=operation_id,
            attachment_ids=(),
        ),
    )

    executor = LedgerDetachExecutor(_ports_factory_for(context))
    completed = await executor.execute(_detach_request(), context)

    assert effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert isinstance(completed, str)
    assert action_calls[0]["bucket_id"] == str(_PROFILE)
    assert action_calls[0]["transaction_id"] == _TRANSACTION_ID
    assert action_calls[0]["attachment_ids"] == (_ATTACHMENT_ID,)


@pytest.mark.asyncio
async def test_attach_refuses_matching_wrong_definition_before_phase_or_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects: list[OperationEffect] = []
    phase_calls: list[str] = []
    context = _context(
        effects,
        identity_definition_id=LEDGER_DETACH_OPERATION_DEFINITION_ID,
        phase_calls=phase_calls,
    )
    request = _request().model_copy(update={"definition_id": LEDGER_DETACH_OPERATION_DEFINITION_ID})
    ports_calls: list[str] = []

    def active_bucket_must_not_be_read() -> str:
        raise AssertionError("expected-definition refusal must precede the shared profile guard")

    def unexpected_ports_factory(*, bucket_id: str, operation: object) -> LedgerActionPorts:
        _ = operation
        ports_calls.append(bucket_id)
        raise AssertionError("expected-definition refusal must precede port composition")

    monkeypatch.setattr(profile_guard, "require_active_bucket_id", active_bucket_must_not_be_read)

    with pytest.raises(ProfileAccessRefusedError) as refused:
        await LedgerAttachExecutor(unexpected_ports_factory).execute(request, context)

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert phase_calls == []
    assert ports_calls == []
    assert effects == []
