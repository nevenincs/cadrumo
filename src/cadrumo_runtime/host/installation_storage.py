"""Installation acts over the storage tree: where it is, whether it matches its declaration, what may go.

Each handler calls the application function the matching ``config storage``
command calls, so the terminal interface and external client get the command line's work
and the command line's refusals. Each reply carries the members of the
document the command prints, projected by the same function, so an act and its
command print one document. Every act works on the storage root this runtime
serves: it runs with settings resolved over that root, whatever root the
runtime's own process settings name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.profile_persistence_composition import composed_profile_persistence_ports
from cadrumo_client.contracts.installation_requests import (
    StorageCheckReply,
    StorageCheckRequest,
    StorageInitReply,
    StorageInitRequest,
    StorageInventoryReply,
    StorageInventoryRequest,
    StorageReclaimReply,
    StorageReclaimRequest,
)

if TYPE_CHECKING:
    from .installation_composition import InstallationActRegistry
    from .installation_door import InstallationActExchange


def _members(document: BaseModel) -> dict[str, object]:
    """Name each member of a command's document, so the reply carries exactly those."""
    return {name: getattr(document, name) for name in type(document).model_fields}


def _serve_inventory(request: StorageInventoryRequest, exchange: InstallationActExchange) -> StorageInventoryReply:
    # The inventory and reclaim read custody journals to find profile creations a crash abandoned.
    from cadrumo.application.storage_management.documents import ConfigStorageListResult, ConfigStorageViewResult
    from cadrumo.application.storage_management.service import collect_storage_area_inventory

    with exchange.served_settings(), composed_profile_persistence_ports(automation_secrets_store=None):
        report = collect_storage_area_inventory()
    document = (
        ConfigStorageListResult.from_report(report)
        if request.area is None
        else ConfigStorageViewResult.from_report(report, request.area)
    )
    return exchange.reply(StorageInventoryReply, **_members(document))


def _serve_check(request: StorageCheckRequest, exchange: InstallationActExchange) -> StorageCheckReply:
    from cadrumo.application.storage_management.documents import ConfigStorageCheckResult
    from cadrumo.application.storage_management.service import inspect_storage_tree

    del request
    with exchange.served_settings():
        report = inspect_storage_tree()
    return exchange.reply(StorageCheckReply, **_members(ConfigStorageCheckResult.from_report(report)))


def _serve_init(request: StorageInitRequest, exchange: InstallationActExchange) -> StorageInitReply:
    from cadrumo.application.storage_management.documents import ConfigStorageInitResult
    from cadrumo.application.storage_management.service import materialise_storage_tree

    del request
    exchange.require_login()
    with exchange.served_settings():
        exchange.changes_begin()
        report = materialise_storage_tree()
    return exchange.reply(StorageInitReply, **_members(ConfigStorageInitResult.from_report(report)))


def _serve_reclaim(request: StorageReclaimRequest, exchange: InstallationActExchange) -> StorageReclaimReply:
    from cadrumo.application.storage_management.documents import ConfigStorageReclaimResult
    from cadrumo.application.storage_management.service import reclaim_storage_area

    exchange.require_login()
    with exchange.served_settings(), composed_profile_persistence_ports(automation_secrets_store=None):
        if request.confirmed:
            # An unconfirmed reclaim deletes nothing: the service refuses it with what a confirmed one would remove.
            exchange.changes_begin()
        report = reclaim_storage_area(request.area, confirmed=request.confirmed)
    return exchange.reply(StorageReclaimReply, **_members(ConfigStorageReclaimResult.from_report(report)))


def register_storage_acts(registry: InstallationActRegistry) -> None:
    """Serve the four storage acts on ``registry``."""
    registry.register(StorageInventoryRequest, _serve_inventory)
    registry.register(StorageCheckRequest, _serve_check)
    registry.register(StorageInitRequest, _serve_init)
    registry.register(StorageReclaimRequest, _serve_reclaim)
