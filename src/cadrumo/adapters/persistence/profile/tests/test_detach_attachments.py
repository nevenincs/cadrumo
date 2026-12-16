"""``ledger detach`` is the inverse of ``ledger attach`` for supplementary evidence.

Real secure storage, real repositories, real bucket-event history throughout: the
attachments are genuine content-addressed secure objects, because the transaction
boundary refuses an ``attachment_id`` that is not a 64-character digest naming a
stored manifest and blob. A test that invented ids would prove nothing about the
door it is exercising.

Detaching removes one transaction's REFERENCE to an attachment; it never deletes
the attachment's bytes, which are content-addressed and may be referenced by
other transactions and by finalized revisions.
"""

from __future__ import annotations

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.manual_update import (
    attach_manual_transaction_evidence,
    detach_manual_transaction_attachments,
)
from cadrumo.domain.transactions.errors import TransactionValidationError

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)
from .ledger_attachment_support import attachment_store, seed_attachment, seed_manual_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PDF_BYTES = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\nledger-detach\n%%EOF\n"


def _seed_attachment(secure_objects: SecureObjectRepository, *, marker: bytes) -> str:
    return seed_attachment(secure_objects, pdf_bytes=_PDF_BYTES, marker=marker)


def _attach(
    secure_objects: SecureObjectRepository,
    *,
    transaction_id: str,
    attachment_ids: tuple[str, ...],
    operation: PinnedAuthorityOperation,
):
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        attachment_store=attachment_store(secure_objects),
    ) as ports:
        return attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            actor="operator",
            attachment_ids=attachment_ids,
            ports=ports,
            operation=operation,
        )


def _detach(
    secure_objects: SecureObjectRepository,
    *,
    transaction_id: str,
    attachment_ids: tuple[str, ...],
    operation: PinnedAuthorityOperation,
):
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        attachment_store=attachment_store(secure_objects),
    ) as ports:
        return detach_manual_transaction_attachments(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            actor="operator",
            attachment_ids=attachment_ids,
            ports=ports,
            operation=operation,
        )


def test_detach_removes_only_the_named_attachment(secure_objects: SecureObjectRepository) -> None:
    """A detach that cleared the whole tuple would drop evidence nobody named."""
    transaction_id = seed_manual_transaction(
        secure_objects, idempotency_key="detach-one", operation=pinned_operation_for_tests()
    )
    first = _seed_attachment(secure_objects, marker=b"one")
    second = _seed_attachment(secure_objects, marker=b"two")
    attached = _attach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(first, second),
        operation=pinned_operation_for_tests(),
    )
    assert set(attached.transaction.attachment_ids) == {first, second}

    detached = _detach(
        secure_objects, transaction_id=transaction_id, attachment_ids=(first,), operation=pinned_operation_for_tests()
    )

    assert detached.transaction.attachment_ids == (second,)
    assert detached.bucket_event_ids, "detaching must emit its own lifecycle event"


def test_detach_leaves_the_attachment_bytes_in_the_store(secure_objects: SecureObjectRepository) -> None:
    """Detaching drops a REFERENCE, never the content-addressed object itself.

    Other transactions and finalized revisions may reference the same digest, so
    removing the bytes on a detach would destroy evidence beyond this caller's
    subject.
    """
    transaction_id = seed_manual_transaction(
        secure_objects, idempotency_key="detach-keeps-bytes", operation=pinned_operation_for_tests()
    )
    attachment_id = _seed_attachment(secure_objects, marker=b"kept")
    _attach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attachment_id,),
        operation=pinned_operation_for_tests(),
    )

    _detach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attachment_id,),
        operation=pinned_operation_for_tests(),
    )

    assert attachment_store(secure_objects).load_manifest(attachment_id) is not None


def test_detach_can_clear_the_last_attachment(secure_objects: SecureObjectRepository) -> None:
    """An empty remainder is a real clear, not a silently-skipped no-op.

    ``ManualLedgerTransactionPatch`` separates set from unset by
    ``model_fields_set``, so an explicitly-set empty tuple applies. Without that
    the last attachment could never come off, which is exactly the case an
    operator correcting a mistake reaches.
    """
    transaction_id = seed_manual_transaction(
        secure_objects, idempotency_key="detach-last", operation=pinned_operation_for_tests()
    )
    attachment_id = _seed_attachment(secure_objects, marker=b"last")
    _attach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attachment_id,),
        operation=pinned_operation_for_tests(),
    )

    detached = _detach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attachment_id,),
        operation=pinned_operation_for_tests(),
    )

    assert detached.transaction.attachment_ids == ()


def test_detach_refuses_an_attachment_the_transaction_does_not_carry(
    secure_objects: SecureObjectRepository,
) -> None:
    """The control: a silent no-op would let a typo read as a successful detach."""
    transaction_id = seed_manual_transaction(
        secure_objects, idempotency_key="detach-unknown", operation=pinned_operation_for_tests()
    )
    attached_id = _seed_attachment(secure_objects, marker=b"attached")
    stranger_id = _seed_attachment(secure_objects, marker=b"stranger")
    _attach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attached_id,),
        operation=pinned_operation_for_tests(),
    )

    with pytest.raises(TransactionValidationError, match="does not carry attachment"):
        _detach(
            secure_objects,
            transaction_id=transaction_id,
            attachment_ids=(stranger_id,),
            operation=pinned_operation_for_tests(),
        )


def test_detach_requires_at_least_one_attachment_id(secure_objects: SecureObjectRepository) -> None:
    """An empty request is a caller error, never an instruction to clear everything."""
    transaction_id = seed_manual_transaction(
        secure_objects, idempotency_key="detach-empty", operation=pinned_operation_for_tests()
    )
    attachment_id = _seed_attachment(secure_objects, marker=b"present")
    _attach(
        secure_objects,
        transaction_id=transaction_id,
        attachment_ids=(attachment_id,),
        operation=pinned_operation_for_tests(),
    )

    with pytest.raises(TransactionValidationError, match="at least one attachment id"):
        _detach(
            secure_objects, transaction_id=transaction_id, attachment_ids=(), operation=pinned_operation_for_tests()
        )
