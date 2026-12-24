"""``aeat app ledger duplicate``: the stored movements a movement not saved yet may already be."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import typer
from pydantic import ValidationError

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.commands.secure_input import (
    MachineSecretPayload,
    read_machine_secret_payload,
    select_machine_secret_channel,
)

from ...application.ledger.duplicate_check_operation import (
    LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
    LedgerDuplicateRequest,
    LedgerDuplicateResult,
)
from ...core.bucket_pointer import require_active_bucket_id
from ...core.i18n.render import tr
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from .common import emit_envelope
from .ledger_results import LedgerDuplicateEnvelope


class MovementDuplicateSecrets(MachineSecretPayload):
    """Machine-channel facts of the movement asked about; blank is not stated, and a blank currency is EUR."""

    booked_date: str = ""
    value_date: str = ""
    amount: str = ""
    direction: str = ""
    currency: str = ""
    own_account_id: str = ""


def _request(profile_id: UUID, facts: MovementDuplicateSecrets) -> LedgerDuplicateRequest:
    try:
        return LedgerDuplicateRequest(
            profile_id=profile_id,
            booked_date=date.fromisoformat(facts.booked_date),
            value_date=date.fromisoformat(facts.value_date) if facts.value_date else None,
            amount=facts.amount,
            direction=TransactionDirection(facts.direction).value,
            currency=facts.currency or "EUR",
            own_account_id=facts.own_account_id or None,
        )
    except (ValueError, ValidationError) as exc:
        # The values are private facts, so the refusal names the shape and not the input.
        raise TransactionValidationError(tr("cli.ledger.duplicate_invalid")) from exc


def movement_duplicate(ctx: typer.Context, secrets_stdin: bool = False, secrets_fd: int | None = None) -> None:
    """Answer which stored movements a movement not saved yet may already be."""
    client = require_profile_client(ctx, expected_profile_id=UUID(require_active_bucket_id()))
    selection = select_machine_secret_channel(secrets_stdin=secrets_stdin, secrets_fd=secrets_fd)
    facts = (
        read_machine_secret_payload(MovementDuplicateSecrets, selection=selection)
        if selection is not None
        else MovementDuplicateSecrets()
    )
    completed = run_registered_operation(
        client,
        _request(client.profile_id, facts),
        definition_id=LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerDuplicateResult,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=False,
    )
    if (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code is not None
        or completed.projection.profile_id != client.profile_id
    ):
        raise invalid_completion_error(completed)
    answer = completed.projection
    emit_envelope(
        ctx,
        command="ledger.duplicate",
        result=LedgerDuplicateEnvelope.model_validate(answer.model_dump(mode="json", exclude={"profile_id"})),
        lines=tuple(match.transaction_id[:12] for match in answer.matches)
        or ("none" if answer.checked else str(answer.not_checked_reason),),
    )


__all__ = ["MovementDuplicateSecrets", "movement_duplicate"]
