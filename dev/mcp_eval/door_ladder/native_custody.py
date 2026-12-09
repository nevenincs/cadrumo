"""Remove the native credentials one ladder run made; run by a package's interpreter, by path.

``client REFERENCE`` deletes the legacy key's client credential. ``root ROOT
TARGET...`` deletes each exact control-anchor or grant-wrap target, refusing
any target outside those namespaces or whose account does not start with the
digest of ``ROOT``, the run's own disposable storage root. Every deletion goes
through the product's own store, which reads the item back as absent.
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import UUID

from cadrumo.adapters.persistence.storage.custody.automation_native_identity import (
    CLIENT_NAMESPACE,
    CONTROL_NAMESPACE,
    WRAP_NAMESPACE,
    automation_root_digest,
)
from cadrumo.adapters.persistence.storage.custody.automation_store_composition import installed_automation_secret_store


def remove_root_targets(root: Path, targets: list[str]) -> None:
    """Delete each exact target of ``root``'s accounts and read it back as absent."""
    digest = automation_root_digest(root) + "/"
    store = installed_automation_secret_store()
    for target in targets:
        namespace, _, account = target.partition(":")
        if namespace not in {CONTROL_NAMESPACE, WRAP_NAMESPACE} or not account.startswith(digest):
            raise SystemExit("a target outside this run's root was refused")
        store.delete(namespace, account)
        if store.read(namespace, account) is not None:
            raise SystemExit("a deleted target is still present")


def remove_client_key(reference: UUID) -> None:
    """Delete the legacy key's client credential and read it back as absent."""
    store = installed_automation_secret_store()
    store.delete(CLIENT_NAMESPACE, str(reference))
    if store.read(CLIENT_NAMESPACE, str(reference)) is not None:
        raise SystemExit("the client key is still present")


if __name__ == "__main__":
    if sys.argv[1] == "client":
        remove_client_key(UUID(sys.argv[2]))
    elif sys.argv[1] == "root":
        remove_root_targets(Path(sys.argv[2]), sys.argv[3:])
    else:
        raise SystemExit("unknown command")
