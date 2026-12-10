"""A secret reply is taken once, by the session it is bound to, and wiped when its worker closes."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cadrumo.application.operations.models import new_operation_id
from cadrumo.application.operations.secret_reply import MAXIMUM_SECRET_REPLY_BYTES, OperationSecretReplies

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_a_secret_reply_is_taken_once_and_only_by_its_own_session() -> None:
    replies = OperationSecretReplies()
    operation_id, session_id = new_operation_id(), uuid4()
    handed = bytearray(b'{"kind":"api_key"}')

    replies.deposit(operation_id, session_id, handed)

    assert handed == bytes(len(handed))
    assert replies.take(operation_id, uuid4()) is None
    assert replies.take(operation_id, session_id) == b'{"kind":"api_key"}'
    assert replies.take(operation_id, session_id) is None


def test_an_operation_leaves_one_bounded_reply_and_a_closed_worker_wipes_and_refuses() -> None:
    replies = OperationSecretReplies()
    operation_id, session_id = new_operation_id(), uuid4()
    replies.deposit(operation_id, session_id, bytearray(b"first"))
    second = bytearray(b"second")
    with pytest.raises(ValueError, match="one secret reply"):
        replies.deposit(operation_id, session_id, second)
    assert second == bytes(len(second))
    oversized = bytearray(MAXIMUM_SECRET_REPLY_BYTES + 1)
    with pytest.raises(ValueError, match="bounded"):
        replies.deposit(new_operation_id(), session_id, oversized)

    replies.close()

    assert replies.take(operation_id, session_id) is None
    with pytest.raises(ValueError, match="one secret reply"):
        replies.deposit(new_operation_id(), session_id, bytearray(b"late"))
