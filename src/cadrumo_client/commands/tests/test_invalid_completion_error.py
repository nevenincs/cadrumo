"""A reply its command cannot read keeps the operation's effect: committed work never reads as refused."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from cadrumo.core.errors.error_codes import ErrorCategory, get_registered_error_code, resolve_error_message
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo_client.commands.errors import CliOperationReplyUnreadableError, CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.contracts.contracts import RefusalCode

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_OPERATION_ID = "a" * 64


class _Reply(BaseModel):
    pass


def _completion(effect: OperationEffect) -> RegisteredOperationCompletion[_Reply]:
    return RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=_Reply(),
        effect=effect,
        terminal_condition=OperationTerminalCondition.SUCCEEDED,
    )


@pytest.mark.parametrize("effect", [OperationEffect.UPDATED, OperationEffect.UNKNOWN])
def test_an_unreadable_reply_after_an_effect_is_not_a_refusal_and_names_the_operation(effect: OperationEffect) -> None:
    error = invalid_completion_error(_completion(effect), committed_effect=OperationEffect.UPDATED)

    assert isinstance(error, CliOperationReplyUnreadableError)
    assert not isinstance(error, CliRefusedBoundaryError)
    registered = get_registered_error_code(error)
    assert registered.category is ErrorCategory.ERROR
    assert registered.retryable is False
    assert error.context == {"operation_id": _OPERATION_ID, "effect": effect.value, "terminal_condition": "succeeded"}
    for locale in ("es", "en", "ca", "hu"):
        message = resolve_error_message(error, registered, locale=locale)
        assert _OPERATION_ID in message, message
        assert RefusalCode.INVALID_FRAME.value not in message
        assert not message.startswith("errors."), message
    assert resolve_error_message(error, registered, locale="es") != resolve_error_message(
        invalid_completion_error(
            _completion(OperationEffect.UNKNOWN if effect is OperationEffect.UPDATED else OperationEffect.UPDATED),
            committed_effect=OperationEffect.UPDATED,
        ),
        registered,
        locale="es",
    )


@pytest.mark.parametrize(
    ("effect", "committed_effect"),
    [
        (OperationEffect.NONE, OperationEffect.UPDATED),
        (OperationEffect.NONE, None),
        # A read that reports an effect broke its own contract: the reply is refused, not taken as saved work.
        (OperationEffect.UPDATED, None),
    ],
)
def test_a_reply_without_the_commands_committed_effect_is_refused_in_words_not_its_frame_code(
    effect: OperationEffect, committed_effect: OperationEffect | None
) -> None:
    error = invalid_completion_error(_completion(effect), committed_effect=committed_effect)

    assert isinstance(error, CliRefusedBoundaryError)
    assert error.context is not None and error.context["reason"] == RefusalCode.INVALID_FRAME.value
    registered = get_registered_error_code(error)
    for locale in ("es", "en", "ca", "hu"):
        message = resolve_error_message(error, registered, locale=locale)
        assert message != RefusalCode.INVALID_FRAME.value
        assert not message.startswith("errors."), message
