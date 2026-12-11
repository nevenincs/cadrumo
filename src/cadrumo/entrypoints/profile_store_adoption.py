"""Bring the active profile's stored records to the current layout, once per profile opening."""

from __future__ import annotations

import logging

from ..core.bucket_pointer import require_active_bucket_id

_log = logging.getLogger(__name__)


def adopt_active_profile_store() -> None:
    """Give the active profile's stored ledger and invoices their indexes and lookups.

    Each part commits in its own transaction only when it reproduces what was
    stored, and records that it is done: a store already adopted costs a
    probe per part, and a run cut short is resumed by the next opening. A
    failure is raised to the caller; the affected reads then refuse the store
    instead of presenting part of it, and nothing stored is lost.
    """
    from ..adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from ..adapters.persistence.profile.transactions import TransactionCatalogueRepository

    bucket_id = require_active_bucket_id()
    TransactionCatalogueRepository(bucket_id=bucket_id).adopt_stored_layout()
    InvoiceCatalogueRepository(bucket_id=bucket_id).adopt_stored_layout()
    _log.debug("profile store adoption checked")


__all__ = ["adopt_active_profile_store"]
