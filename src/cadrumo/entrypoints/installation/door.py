"""Send one installation act to the running runtime and say how it settled.

The interface holds no session and starts no runtime here. Each act opens its
own verified connection, sends one request, and closes the connection again,
which is what the command line does for the same act.

The repair report is the one act that may reach further. The act diagnoses
with no profile open, so the rows that need a profile's stored data come
back not checked. When a person is signed in to a profile, the same
diagnosis runs again as a registered operation in that profile's worker,
and its rows fill the ones the act could not check.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from logging import WARNING
from typing import TYPE_CHECKING, Final

from pydantic import SecretBytes

from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.contracts.installation_requests import (
    InstallationActContract,
    InstallationActRequest,
    InstallationCompleted,
    InstallationFailed,
    InstallationRefused,
    RepairReportReply,
    installation_request_facts,
)
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError, frontend_failure_code
from cadrumo_client.transport.installation_client import (
    InstallationClient,
    InstallationSecretHolder,
    installation_passphrase_document,
)

from ...application.diagnostic_models import DiagnosticStatus
from ...application.diagnostics_repair_documents import RepairReportDocument, with_profile_rows
from ...application.diagnostics_repair_operations import (
    REPAIR_REPORT_OPERATION_DEFINITION_ID,
    RepairReportRequest,
)
from ...core.async_cleanup import await_cancellation_complete, close_async_resources
from ...core.diagnostic_log import diagnostic_error_fields, diagnostic_event
from ...core.logging import get_logger
from ...core.operations import OperationTerminalCondition, profile_operation_subject

if TYPE_CHECKING:
    from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
    from cadrumo_client.transport.frontend_client import FrontendClient

type InstallationClientOpener = Callable[[], Awaitable[InstallationClient]]
"""Open one verified connection that names no profile session."""

type ProfileClientOpener = Callable[[], Awaitable[FrontendClient | None]]
"""Open a connection to the profile a person is signed in to, or return ``None`` when no one is."""

_PROFILE_REPORT_TIMEOUT_SECONDS: Final = 120.0

_LOGGER = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ActCompleted:
    """The act ran to its end and answered with its own reply."""

    reply: InstallationCompleted


@dataclass(frozen=True, slots=True)
class ActRefused:
    """The act's handler stopped it with a registered error."""

    reply: InstallationRefused


@dataclass(frozen=True, slots=True)
class ActFailed:
    """The act stopped on a fault the runtime gives no public facts about."""

    reply: InstallationFailed
    may_have_changed_records: bool


@dataclass(frozen=True, slots=True)
class ActUnreachable:
    """The runtime could not be reached, refused admission, or broke off the exchange.

    ``effect_unknown`` is true when a request that may change records had
    already been handed to the connection: the exchange ending is then no
    proof that nothing changed.
    """

    code: str
    effect_unknown: bool


@dataclass(frozen=True, slots=True)
class ActSecretDeclined:
    """The person did not keep the secret the act delivered, so the runtime committed nothing that needed it."""


type ActOutcome = ActCompleted | ActRefused | ActFailed | ActUnreachable | ActSecretDeclined


def _settled_outcome(
    settled: InstallationCompleted | InstallationRefused | InstallationFailed, changes_records: bool
) -> ActOutcome:
    if isinstance(settled, InstallationRefused):
        return ActRefused(settled)
    if isinstance(settled, InstallationFailed):
        return ActFailed(settled, may_have_changed_records=changes_records)
    return ActCompleted(settled)


async def perform_act(
    open_client: InstallationClientOpener,
    request: InstallationActRequest,
    contract: InstallationActContract,
    *,
    passphrase: bytearray | None = None,
    hold_secret: InstallationSecretHolder | None = None,
) -> ActOutcome:
    """Perform one act on its own connection.

    Args:
        open_client: Opens the connection the act is sent on.
        request: The act's request.
        contract: The act's row of the runtime's table.
        passphrase: The passphrase an act that takes one proves. It is
            consumed and wiped on every path, including a failed connection.
        hold_secret: Receives the secret an act that delivers one hands out.
    """
    changes_records = installation_request_facts(request).changes_records
    secret: bytearray | None = None
    declined = False

    def holding(delivered: bytearray) -> SecretBytes | None:
        nonlocal declined
        held = hold_secret(delivered) if hold_secret is not None else None
        declined = held is None
        return held

    try:
        try:
            client = await open_client()
        except Exception as error:
            return ActUnreachable(frontend_failure_code(error), effect_unknown=False)
        try:
            if passphrase is not None:
                secret = installation_passphrase_document(passphrase)
            settled = await await_cancellation_complete(
                asyncio.to_thread(
                    partial(
                        client.perform,
                        request,
                        contract.reply,
                        secret=secret,
                        hold_secret=None if hold_secret is None else holding,
                    )
                ),
                task_name="installation-act",
            )
        except FrontendRefusedError as error:
            if declined:
                return ActSecretDeclined()
            # The runtime answered: it refused before the act ran.
            return ActUnreachable(error.reason, effect_unknown=False)
        except Exception as error:
            return ActUnreachable(frontend_failure_code(error), effect_unknown=changes_records)
        finally:
            await _close(client)
    finally:
        for buffer in (passphrase, secret):
            if buffer is not None:
                buffer[:] = bytes(len(buffer))
    return _settled_outcome(settled, changes_records)


async def with_open_profile_rows(outcome: ActOutcome, open_profile: ProfileClientOpener | None) -> ActOutcome:
    """Fill a settled repair report's not-checked rows from the signed-in profile's own diagnosis.

    Any other outcome, a report with every row checked, or no opener is
    returned as it is. With no one signed in, or when the profile's diagnosis
    does not succeed, the act's report stands, its unread rows still not checked.
    """
    if open_profile is None or not isinstance(outcome, ActCompleted):
        return outcome
    reply = outcome.reply
    if not isinstance(reply, RepairReportReply) or all(
        check.status != DiagnosticStatus.NOT_CHECKED for check in reply.checks
    ):
        return outcome
    try:
        profile = await _profile_report(open_profile)
    except Exception as error:
        diagnostic_event(
            _LOGGER,
            "installation_profile_report_unavailable",
            fields={**diagnostic_error_fields(error), "outcome": "act_report_kept"},
            level=WARNING,
            primary_error=error,
        )
        return outcome
    return outcome if profile is None else ActCompleted(with_profile_rows(reply, profile))


async def _profile_report(open_profile: ProfileClientOpener) -> RepairReportDocument | None:
    """Run the diagnosis in the signed-in profile's worker; ``None`` when no one is signed in or it did not succeed."""
    client = await open_profile()
    if client is None:
        return None

    def report() -> RegisteredOperationCompletion[RepairReportDocument]:
        return run_registered_operation(
            client,
            RepairReportRequest(profile_id=client.profile_id),
            definition_id=REPAIR_REPORT_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(client.profile_id)),
            result_type=RepairReportDocument,
            request_version=1,
            result_version=1,
            timeout=_PROFILE_REPORT_TIMEOUT_SECONDS,
        )

    try:
        completed = await asyncio.to_thread(report)
    except BaseException as error:
        await close_async_resources(
            client.cleanup_owner(primary_error=error),
            task_name="installation-profile-report-close",
            primary_error=error,
        )
        raise
    await close_async_resources(
        client.cleanup_owner(primary_error=None), task_name="installation-profile-report-close", primary_error=None
    )
    if completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED:
        return None
    return completed.projection


async def _close(client: InstallationClient) -> None:
    """Release the act's connection; a failed release cannot change how the act settled."""
    try:
        await await_cancellation_complete(asyncio.to_thread(client.close), task_name="installation-close")
    except Exception as error:
        diagnostic_event(
            _LOGGER,
            "installation_act_connection_release_failed",
            fields={**diagnostic_error_fields(error), "outcome": "release_failed"},
            level=WARNING,
            primary_error=error,
        )


__all__ = [
    "ActCompleted",
    "ActFailed",
    "ActOutcome",
    "ActRefused",
    "ActSecretDeclined",
    "ActUnreachable",
    "InstallationClientOpener",
    "ProfileClientOpener",
    "perform_act",
    "with_open_profile_rows",
]
