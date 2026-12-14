"""The installation acts that diagnose and repair an installation with no profile open.

``repair_report``, ``repair_logs`` and ``repair_profile`` do the work of
``config repair``, ``config repair logs`` and ``config repair profile``. Each
handler calls the application function the command calls, over the storage
root this runtime owns, and opens no profile: what it reports is what a
process holding no profile session can see.

Each reply is the document its command prints, with the real identifier of
every profile it names, so a frontend shows the reply and renders nothing of
its own. The command line alone hides those identifiers, where it prints.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

from cadrumo.adapters.persistence.storage.profile_persistence_composition import composed_profile_persistence_ports
from cadrumo.application.diagnostics_repair_documents import (
    printed,
    profile_pointer_repair_document,
    profile_record_document,
    repair_report_document,
)
from cadrumo.core.bucket_pointer import corrupt_pointer_reads_as_unselected
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo_client.contracts.installation_requests import (
    InstallationCompleted,
    RepairLogsReply,
    RepairLogsRequest,
    RepairProfileReply,
    RepairProfileRequest,
    RepairReportReply,
    RepairReportRequest,
)

if TYPE_CHECKING:
    from pydantic import BaseModel

    from .installation_composition import InstallationActRegistry
    from .installation_door import InstallationActExchange

__all__ = ["register_repair_acts"]


@contextmanager
def _served_root(exchange: InstallationActExchange, *, repairs_pointer: bool = False) -> Generator[None]:
    """Resolve settings over the storage root this runtime serves, for the length of one act.

    Composing settings reads the active-profile pointer, so a corrupt pointer
    refuses the act as it refuses a command at startup. Only the act that
    repairs the pointer reads a corrupt record as no selection, so that it can
    reach the record it repairs.
    """
    with ExitStack() as scope:
        if repairs_pointer:
            scope.enter_context(corrupt_pointer_reads_as_unselected())
        scope.enter_context(exchange.served_settings())
        yield


@contextmanager
def _profile_stores(exchange: InstallationActExchange, *, repairs_pointer: bool = False) -> Generator[None]:
    """Add the composed profile persistence the health and repair reads resolve their ports from."""
    with (
        _served_root(exchange, repairs_pointer=repairs_pointer),
        composed_profile_persistence_ports(automation_secrets_store=exchange.secret_store()),
    ):
        yield


def _reply_with[ReplyT: InstallationCompleted](
    exchange: InstallationActExchange, reply_type: type[ReplyT], document: BaseModel
) -> ReplyT:
    """Reply with ``document`` as its command writes it out when identifiers are revealed."""
    return exchange.reply(reply_type, **dict(printed(document)))


class _RepairActs:
    """The three repair handlers."""

    def report(self, request: RepairReportRequest, exchange: InstallationActExchange, /) -> RepairReportReply:
        """Diagnose local configuration, profile, sign-in and log state, changing nothing."""
        from cadrumo.application.diagnostics import build_config_repair_report
        from cadrumo.entrypoints.adapter_composition_ports import build_diagnostics_ports

        del request
        with _profile_stores(exchange):
            with bundled_indexed_authority().operation() as operation:
                report = build_config_repair_report(ports=build_diagnostics_ports(), operation=operation)
            document = repair_report_document(report)
        return _reply_with(exchange, RepairReportReply, document)

    def logs(self, request: RepairLogsRequest, exchange: InstallationActExchange, /) -> RepairLogsReply:
        """Return the configured log file's path and its most recent lines."""
        from cadrumo.application.diagnostics_repair import read_log_tail

        with _served_root(exchange):
            tail = read_log_tail(request.lines)
        return _reply_with(exchange, RepairLogsReply, tail)

    def profile(self, request: RepairProfileRequest, exchange: InstallationActExchange, /) -> RepairProfileReply:
        """Inspect one named profile's record, or assess and repair the active-profile pointer.

        A pointer repair that names a profile other than the active one, and
        a request to clear the pointer without confirming it, are refused with
        the refusal the command gives. A confirmed clear runs only after the
        login is reobserved; a request that asks for no clear reports the
        pointer's health and changes nothing.
        """
        from cadrumo.application.workflow.profile_health import repair_active_profile_pointer
        from cadrumo.application.workflow.profile_repair import (
            inspect_profile_record,
            pointer_repair_refusal,
            resolve_repair_profile,
        )
        from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
        from cadrumo.entrypoints.diagnostics_repair_composition import read_session_profile_record

        with _profile_stores(exchange, repairs_pointer=True):
            pointer = None if request.profile is None else resolve_repair_profile(request.profile)
            if pointer is not None and not request.clear_active:
                with bundled_indexed_authority().operation() as operation:
                    inspection = inspect_profile_record(
                        pointer, read_profile_record=read_session_profile_record, operation=operation
                    )
                document = profile_record_document(inspection)
                return _reply_with(exchange, RepairProfileReply, document)
            named = None if request.profile is None or pointer is None else (request.profile, pointer)
            refusal = pointer_repair_refusal(named, clear_active=request.clear_active, confirmed=request.confirmed)
            if refusal is not None:
                raise refusal.recorded()
            if request.clear_active:
                exchange.require_login()
                exchange.changes_begin()
            with bundled_indexed_authority().operation() as operation:
                result = repair_active_profile_pointer(
                    clear_active=request.clear_active, confirmed=request.confirmed, operation=operation
                )
            document = profile_pointer_repair_document(result)
        return _reply_with(exchange, RepairProfileReply, document)


def register_repair_acts(registry: InstallationActRegistry) -> None:
    """Serve the three repair acts from ``registry``.

    A verdict's recovery action is served with its words and the action it
    targets; the runtime holds no command graph, so the command line resolves
    the command it names where it prints.
    """
    acts = _RepairActs()
    registry.register(RepairReportRequest, acts.report)
    registry.register(RepairLogsRequest, acts.logs)
    registry.register(RepairProfileRequest, acts.profile)
