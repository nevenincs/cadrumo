"""Remove the native credentials one ladder run made; run by a package's interpreter, by path.

``ROOT REFERENCE NAMESPACE ACCOUNT [NAMESPACE ACCOUNT ...]`` deletes each
credential named by its namespace and account, the identifier form every
native store addresses (the Windows Credential Manager, the Secret Service and
the macOS keychain alike). A client-key identifier must name ``REFERENCE``
(``-`` when the run issued no key); a control-anchor or grant-wrap identifier
must have an account that starts with the digest of ``ROOT``, the run's own
disposable storage root; any other identifier is refused before anything is
deleted. Every deletion goes through the product's own store, which reads the
item back as absent.
"""

from __future__ import annotations

import sys
from pathlib import Path

from cadrumo.adapters.persistence.storage.custody.automation_native_identity import (
    CLIENT_NAMESPACE,
    CONTROL_NAMESPACE,
    WRAP_NAMESPACE,
    automation_root_digest,
)
from cadrumo.adapters.persistence.storage.custody.automation_store_composition import installed_automation_secret_store


def owned_by_run(namespace: str, account: str, *, root: Path, reference: str | None) -> bool:
    """Say whether ``namespace``/``account`` is a credential this run's root or key made."""
    if namespace == CLIENT_NAMESPACE:
        return reference is not None and account == reference
    if namespace in {CONTROL_NAMESPACE, WRAP_NAMESPACE}:
        return account.startswith(automation_root_digest(root) + "/")
    return False


def remove_identifiers(root: Path, reference: str | None, identifiers: list[tuple[str, str]]) -> None:
    """Delete each identifier of this run and read it back as absent; refuse any other before deleting."""
    if not all(owned_by_run(namespace, account, root=root, reference=reference) for namespace, account in identifiers):
        raise SystemExit("an identifier outside this run's root and key was refused")
    store = installed_automation_secret_store()
    for namespace, account in identifiers:
        store.delete(namespace, account)
        if store.read(namespace, account) is not None:
            raise SystemExit("a deleted credential is still present")


def _pairs(values: list[str]) -> list[tuple[str, str]]:
    if len(values) % 2:
        raise SystemExit("every namespace needs its account")
    return list(zip(values[::2], values[1::2], strict=True))


if __name__ == "__main__":
    remove_identifiers(Path(sys.argv[1]), None if sys.argv[2] == "-" else sys.argv[2], _pairs(sys.argv[3:]))
