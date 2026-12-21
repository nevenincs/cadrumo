"""Invoice rows validated once per bucket session, against the real encrypted store.

Composition builds a new repository for every operation, so a read of the
catalogue validated every invoice again. A row the session already validated
under the same pinned operation and day is answered with that invoice while
the store returns it at the same revision with the same bytes; anything else
is validated again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from .....core.time.clock import today_madrid
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.models import Invoice, load_invoice_json
from .....domain.invoices.tests.invoice_catalogue_seed import seed_payloads
from ...storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import (
    TestRuntimeProfile,
    isolated_runtime_profile,
    mutate_encrypted_secure_object_json,
)
from .. import invoices as invoices_module
from ..invoices import InvoiceCatalogueRepository, invoice_object_key

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _catalogue(payloads: list[dict[str, object]], *, authority: GovernedFactSource, bucket_id: str) -> InvoiceCatalogue:
    invoices = [
        load_invoice_json(json.dumps(payload), authority=authority).model_copy(update={"bucket_id": bucket_id})
        for payload in payloads
    ]
    return InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})


def _counting_decodes(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    decoded: list[bytes] = []
    real = invoices_module._decode_invoice

    def counted(payload: bytes, **kwargs: Any) -> Invoice:
        decoded.append(payload)
        return real(payload, **kwargs)

    monkeypatch.setattr(invoices_module, "_decode_invoice", counted)
    return decoded


def _mutate_stored(profile: TestRuntimeProfile, invoice_id: str, mutate: Callable[[dict[str, Any]], None]) -> None:
    from sqlalchemy import select

    from ...storage.sql.tables import secure_objects_table

    mutate_encrypted_secure_object_json(
        profile.repository._engine,
        row_statement=select(secure_objects_table).where(
            secure_objects_table.c.namespace == INVOICE_CATALOGUE_NAMESPACE.namespace,
            secure_objects_table.c.object_key == invoice_object_key(invoice_id),
        ),
        mutate=mutate,
    )


def test_a_later_read_of_the_session_reuses_each_unchanged_validated_row(
    tmp_path: Path, operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        InvoiceCatalogueRepository().save(
            _catalogue(seed_payloads(), authority=operation, bucket_id=profile.bucket_id), operation=operation
        )
        decoded = _counting_decodes(monkeypatch)

        first = InvoiceCatalogueRepository().load(operation=operation)
        assert len(decoded) == len(first.invoices) > 1
        second = InvoiceCatalogueRepository().load(operation=operation)
        assert len(decoded) == len(first.invoices)
        assert second == first
        keyed = InvoiceCatalogueRepository().load_by_ids(list(first.invoices)[:1], operation=operation)
        assert len(decoded) == len(first.invoices)
        assert tuple(keyed.invoices.values()) == (next(iter(first.invoices.values())),)


def test_a_row_whose_stored_bytes_changed_is_validated_again(
    tmp_path: Path, operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        InvoiceCatalogueRepository().save(
            _catalogue(seed_payloads(), authority=operation, bucket_id=profile.bucket_id), operation=operation
        )
        first = InvoiceCatalogueRepository().load(operation=operation)
        changed_id = next(iter(first.invoices))

        def renumber(envelope: dict[str, Any]) -> None:
            envelope["payload"]["invoice_number"] = "PASS-9999"

        _mutate_stored(profile, changed_id, renumber)
        decoded = _counting_decodes(monkeypatch)
        # The edited bytes no longer derive the stored invoice id, so full validation refuses them.
        with pytest.raises(Exception, match="invoice_id"):
            InvoiceCatalogueRepository().load(operation=operation)
        assert len(decoded) == 1


def test_a_read_on_another_day_validates_every_row_afresh(
    tmp_path: Path, operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        InvoiceCatalogueRepository().save(
            _catalogue(seed_payloads(), authority=operation, bucket_id=profile.bucket_id), operation=operation
        )
        first = InvoiceCatalogueRepository().load(operation=operation)
        decoded = _counting_decodes(monkeypatch)
        tomorrow = date.fromordinal(today_madrid().toordinal() + 1)
        monkeypatch.setattr(invoices_module, "today_madrid", lambda: tomorrow)
        again = InvoiceCatalogueRepository().load(operation=operation)
        assert len(decoded) == len(first.invoices)
        assert again == first
