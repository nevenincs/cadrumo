"""Each invoice is stored as a row of its own, found and guarded by its own key.

The tests run against the encrypted SQL store. They establish that a store
written as one catalogue document becomes rows holding the same invoices, that
adding or changing one invoice costs the same whatever else is stored, that a
write is refused only when its own invoice changed, and that the invoices
citing a movement are found without reading the others.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from test_support.authority_operation import pinned_operation_for_tests

from .....core.classification.policies import SensitivityClass
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.enums import IvaRate
from .....domain.invoices.models import Invoice
from ...storage.envelope.contract import Envelope
from ...storage.errors import SecureObjectRevisionConflictError
from ...storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..invoices import InvoiceCatalogueRepository, invoice_object_key
from .issued_invoice_support import issued_consulting_invoice

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_NAMESPACE = INVOICE_CATALOGUE_NAMESPACE.namespace
_DOCUMENT_KEY = INVOICE_CATALOGUE_NAMESPACE.require_default_object_key()
_MOVEMENT_A = "a" * 64
_MOVEMENT_B = "b" * 64


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _invoice(number: int, *, cites: tuple[str, ...] = ()) -> Invoice:
    invoice = issued_consulting_invoice(f"ROW-{number:05d}", iva_rate=IvaRate.from_registry("RATE_21"))
    return invoice.model_copy(update={"linked_transaction_ids": cites}) if cites else invoice


def _catalogue(*invoices: Invoice) -> InvoiceCatalogue:
    return InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})


def _stored(profile: TestRuntimeProfile, object_key: str) -> bool:
    record = profile.repository.load(
        _NAMESPACE,
        object_key,
        expected_class=SensitivityClass.FINANCIAL,
        max_supported_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
    )
    return record is not None


def _store_as_one_document(profile: TestRuntimeProfile, catalogue: InvoiceCatalogue) -> None:
    """Write ``catalogue`` the way a store held it before invoices had rows of their own."""
    envelope = Envelope[InvoiceCatalogue](
        schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
        written_at=datetime(_anchor_year(), 1, 2, tzinfo=UTC),
        classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        payload=catalogue,
    )
    profile.repository.save(
        namespace=_NAMESPACE,
        object_key=_DOCUMENT_KEY,
        classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode("utf-8"),
    )


@contextmanager
def _statements(engine: Engine) -> Generator[list[str]]:
    """Collect the SQL statements ``engine`` executes inside the block.

    A pragma is left out: the store checkpoints its log by size, not by statement.
    """
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        verb = statement.split(None, 1)[0].upper()
        if verb != "PRAGMA":
            seen.append(verb)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_a_store_held_as_one_document_becomes_rows_holding_the_same_invoices(tmp_path: Path) -> None:
    """The document is replaced by one row per invoice, with the lookups, and a second pass changes nothing."""
    linked = _invoice(2, cites=(_MOVEMENT_A,))
    original = _catalogue(_invoice(1), linked, _invoice(3))
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        _store_as_one_document(profile, original)

        first = InvoiceCatalogueRepository()
        first.adopt_stored_layout(operation=pinned_operation_for_tests())
        loaded = first.load(operation=pinned_operation_for_tests())
        revision = profile.repository.namespace_revision(_NAMESPACE)

        assert loaded == original
        assert list(loaded.invoices) == list(original.invoices)
        assert not _stored(profile, _DOCUMENT_KEY)
        assert all(_stored(profile, invoice_object_key(invoice_id)) for invoice_id in original.invoices)
        assert first.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A] == (linked.invoice_id,)
        assert first.invoice_ids_with_prefix(linked.invoice_id[:12]) == (linked.invoice_id,)

        again = InvoiceCatalogueRepository()
        assert again.load(operation=pinned_operation_for_tests()) == original
        assert profile.repository.namespace_revision(_NAMESPACE) == revision


def test_adding_many_invoices_executes_the_same_statements_as_adding_a_few(tmp_path: Path) -> None:
    """A batch is written set-wise, lookups included: its statements do not grow with its invoices."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.save(_catalogue(_invoice(1)), operation=pinned_operation_for_tests())
        engine = profile.repository._engine

        with _statements(engine) as few:
            repo.insert_with_secure_object_writes(
                tuple(_invoice(number, cites=(_MOVEMENT_A,)) for number in range(2, 5)),
                (),
                operation=pinned_operation_for_tests(),
            )
        with _statements(engine) as many:
            repo.insert_with_secure_object_writes(
                tuple(_invoice(number, cites=(_MOVEMENT_B,)) for number in range(5, 205)),
                (),
                operation=pinned_operation_for_tests(),
            )

        assert many == few
        assert len(repo.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A]) == 3
        assert len(repo.invoice_ids_citing_transactions((_MOVEMENT_B,))[_MOVEMENT_B]) == 200
        repo.save(_catalogue(*(_invoice(number) for number in range(1, 205))), operation=pinned_operation_for_tests())
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A] == ()
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_B,))[_MOVEMENT_B] == ()


def test_adding_one_invoice_executes_the_same_statements_whatever_is_stored(tmp_path: Path) -> None:
    """An addition reads and writes its own row: its statements do not grow with the invoices stored."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.save(_catalogue(_invoice(1)), operation=pinned_operation_for_tests())
        engine = profile.repository._engine

        with _statements(engine) as few:
            repo.insert_with_secure_object_writes((_invoice(2),), (), operation=pinned_operation_for_tests())
        repo.insert_with_secure_object_writes(
            tuple(_invoice(number) for number in range(3, 60)), (), operation=pinned_operation_for_tests()
        )
        with _statements(engine) as many:
            repo.insert_with_secure_object_writes((_invoice(60),), (), operation=pinned_operation_for_tests())
        with _statements(engine) as keyed_read:
            found = repo.load_by_ids((_invoice(60).invoice_id,), operation=pinned_operation_for_tests())

        assert few == many
        assert len(repo.load(operation=pinned_operation_for_tests()).invoices) == 60
        assert list(found.invoices) == [_invoice(60).invoice_id]
        assert keyed_read.count("SELECT") <= 3


def test_an_invoice_already_stored_is_not_added_again(tmp_path: Path) -> None:
    """The row is written only while absent, so a second addition of the same invoice is refused whole."""
    with isolated_runtime_profile(tmp_path=tmp_path):
        repo = InvoiceCatalogueRepository()
        repo.insert_with_secure_object_writes((_invoice(1),), (), operation=pinned_operation_for_tests())

        with pytest.raises(SecureObjectRevisionConflictError):
            repo.insert_with_secure_object_writes(
                (_invoice(2), _invoice(1)), (), operation=pinned_operation_for_tests()
            )

        assert list(repo.load(operation=pinned_operation_for_tests()).invoices) == [_invoice(1).invoice_id]


def test_a_row_write_is_refused_only_when_its_own_invoice_changed(tmp_path: Path) -> None:
    """A change to another invoice leaves the write standing; a change to the same invoice refuses it."""
    first, second = _invoice(1), _invoice(2)
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.save(_catalogue(first, second), operation=pinned_operation_for_tests())
        opened = repo.load_by_ids((first.invoice_id,), operation=pinned_operation_for_tests()).invoices[
            first.invoice_id
        ]
        linked = opened.model_copy(update={"linked_transaction_ids": (_MOVEMENT_A,)})

        other = InvoiceCatalogueRepository()
        other_opened = other.load_by_ids((second.invoice_id,), operation=pinned_operation_for_tests()).invoices[
            second.invoice_id
        ]
        profile.repository.apply_batch(
            other.guarded_row_writes(
                (other_opened,),
                (other_opened.model_copy(update={"linked_transaction_ids": (_MOVEMENT_B,)}),),
                operation=pinned_operation_for_tests(),
            )
        )
        profile.repository.apply_batch(
            repo.guarded_row_writes((opened,), (linked,), operation=pinned_operation_for_tests())
        )
        assert (
            repo.load_by_ids((first.invoice_id,), operation=pinned_operation_for_tests()).invoices[first.invoice_id]
            == linked
        )

        relinked = linked.model_copy(update={"linked_transaction_ids": (_MOVEMENT_A, _MOVEMENT_B)})
        with pytest.raises(SecureObjectRevisionConflictError):
            repo.guarded_row_writes((opened,), (relinked,), operation=pinned_operation_for_tests())
        assert (
            repo.load_by_ids((first.invoice_id,), operation=pinned_operation_for_tests()).invoices[first.invoice_id]
            == linked
        )


def test_the_invoices_citing_a_movement_follow_every_write_and_removal(tmp_path: Path) -> None:
    """The lookup names exactly the invoices whose stored row cites the movement."""
    first, second = _invoice(1, cites=(_MOVEMENT_A,)), _invoice(2, cites=(_MOVEMENT_A, _MOVEMENT_B))
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.save(_catalogue(first, second, _invoice(3)), operation=pinned_operation_for_tests())
        assert set(repo.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A]) == {
            first.invoice_id,
            second.invoice_id,
        }
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_B,))[_MOVEMENT_B] == (second.invoice_id,)

        opened = repo.load_by_ids((second.invoice_id,), operation=pinned_operation_for_tests()).invoices[
            second.invoice_id
        ]
        unlinked = opened.model_copy(update={"linked_transaction_ids": (_MOVEMENT_B,)})
        profile.repository.apply_batch(
            repo.guarded_row_writes((opened,), (unlinked,), operation=pinned_operation_for_tests())
        )
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A] == (first.invoice_id,)

        repo.remove_with_secure_object_writes(
            repo.load_by_ids((first.invoice_id,), operation=pinned_operation_for_tests()).invoices[first.invoice_id],
            (),
            operation=pinned_operation_for_tests(),
        )
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_A,))[_MOVEMENT_A] == ()
        assert repo.invoice_ids_citing_transactions((_MOVEMENT_B,))[_MOVEMENT_B] == (second.invoice_id,)
        assert set(repo.load(operation=pinned_operation_for_tests()).invoices) == {
            second.invoice_id,
            _invoice(3).invoice_id,
        }
