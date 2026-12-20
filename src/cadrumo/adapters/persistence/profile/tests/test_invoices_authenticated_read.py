"""The invoice repository's authenticated read, against the real encrypted store.

:meth:`InvoiceCatalogueRepository.load_authenticated` returns what full
validation returns, invoice for invoice, while skipping one re-derivation the
store's authentication proves: the stored invoice id. These tests hold it to
that, show every write path still reading through full validation, show the
schema and ownership gates still refusing before anything is trusted, and pin
the trusted entry point to that one method.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.errors import InvoiceValidationError
from .....domain.invoices.models import load_invoice_json
from .....domain.invoices.tests.invoice_catalogue_seed import SeedCase, fields_set, seed_payload, seed_payloads
from .....tests.inventory import production_python_files, repo_relative
from ...storage.errors import EnvelopeVersionError
from ...storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import (
    TestRuntimeProfile,
    isolated_runtime_profile,
    mutate_encrypted_secure_object_json,
)
from ..invoices import InvoiceCatalogueRepository, invoice_object_key

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_DERIVED_ID_REFUSAL: Final = "invoice_id must match the stable hash derived from identity fields"


def _catalogue(
    payloads: list[dict[str, object]],
    *,
    authority: GovernedFactSource,
    bucket_id: str | None = None,
) -> InvoiceCatalogue:
    invoices = [load_invoice_json(json.dumps(payload), authority=authority) for payload in payloads]
    if bucket_id is not None:
        invoices = [invoice.model_copy(update={"bucket_id": bucket_id}) for invoice in invoices]
    return InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices})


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


def test_an_authenticated_read_returns_what_full_validation_returns(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Values, JSON, set fields and order agree with ``load`` for every stored invoice."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        repo.save(_catalogue(seed_payloads(), authority=operation, bucket_id=profile.bucket_id), operation=operation)

        full = repo.load(operation=operation)
        trusted = repo.load_authenticated(operation=operation)

        assert trusted.invoice_ids() == tuple(full.invoices)
        for invoice_id in trusted.invoice_ids():
            read = trusted.require(invoice_id, authority=operation)
            assert read == full.invoices[invoice_id]
            assert read.model_dump_json() == full.invoices[invoice_id].model_dump_json()
            assert fields_set(read) == fields_set(full.invoices[invoice_id])
        assert trusted.values(authority=operation) == tuple(full.values())


def test_an_absent_catalogue_reads_empty(tmp_path: Path) -> None:
    """No stored row is an empty catalogue, as ``load`` reports it."""
    with isolated_runtime_profile(tmp_path=tmp_path):
        trusted = InvoiceCatalogueRepository().load_authenticated(operation=pinned_operation_for_tests())

        assert len(trusted) == 0
        assert trusted.invoice_ids() == ()


def test_every_write_path_reads_the_stored_catalogue_through_full_validation(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A stored id no longer derived from its fields refuses ``load``, ``load_revisioned`` and ``mutate``.

    Only the read-only authenticated read accepts it. Routing any write path
    through the trusted decode makes one of these refusals disappear.
    """
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        original = _catalogue([seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",)))], authority=operation)
        repo.save(original, operation=operation)
        (invoice_id,) = original.invoices

        def renumber(envelope: dict[str, Any]) -> None:
            envelope["payload"]["invoice_number"] = "PASS-9999"

        _mutate_stored(profile, invoice_id, renumber)

        assert (
            repo.load_authenticated(operation=operation).require(invoice_id, authority=operation).invoice_number
            == "PASS-9999"
        )
        with pytest.raises(InvoiceValidationError, match=_DERIVED_ID_REFUSAL):
            repo.load(operation=operation)
        with pytest.raises(InvoiceValidationError, match=_DERIVED_ID_REFUSAL):
            repo.load_revisioned(operation=operation)
        with pytest.raises(InvoiceValidationError, match=_DERIVED_ID_REFUSAL):
            repo.mutate(lambda catalogue: catalogue, operation=operation)


def _unknown_category(envelope: dict[str, Any]) -> None:
    envelope["payload"]["iva_category"] = "not_a_category"


def _no_issue_date(envelope: dict[str, Any]) -> None:
    del envelope["payload"]["issued_at"]
    del envelope["payload"]["iva_category"]


@pytest.mark.parametrize(
    ("tamper", "named"),
    # The before-validator meets the incomplete record whole, so pydantic locates that
    # refusal at the envelope's payload, the stored invoice itself.
    [(_unknown_category, {"field": "iva_category"}), (_no_issue_date, {"field": "payload"})],
    ids=["validator-refusal", "pydantic-refusal"],
)
def test_a_stored_row_that_fails_to_decode_is_named_by_its_invoice_id(
    tamper: Callable[[dict[str, Any]], None],
    named: dict[str, str],
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """Both forms a decode refuses in: a validator's own refusal, and pydantic's."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        catalogue = _catalogue(
            [
                seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
                seed_payload(SeedCase(2, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
            ],
            authority=operation,
        )
        repo.save(catalogue, operation=operation)
        _fine_id, failing_id = catalogue.invoices
        _mutate_stored(profile, failing_id, tamper)

        with pytest.raises(InvoiceValidationError) as whole:
            repo.load(operation=operation)
        with pytest.raises(InvoiceValidationError) as keyed:
            repo.load_by_ids([failing_id], operation=operation)

        for refused in (whole, keyed):
            assert refused.value.context == {"invoice_id": failing_id, **named}
            assert isinstance(refused.value.__cause__, ValidationError)


def test_a_stored_row_whose_envelope_fails_an_authenticated_read_is_named_by_its_invoice_id(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        original = _catalogue([seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",)))], authority=operation)
        repo.save(original, operation=operation)
        (invoice_id,) = original.invoices

        def unreadable_stamp(envelope: dict[str, Any]) -> None:
            envelope["written_at"] = "not-a-timestamp"

        _mutate_stored(profile, invoice_id, unreadable_stamp)

        with pytest.raises(InvoiceValidationError) as refused:
            repo.load_authenticated(operation=operation)

        assert refused.value.context == {"invoice_id": invoice_id, "field": "written_at"}
        assert isinstance(refused.value.__cause__, ValidationError)


def test_a_stored_row_that_fails_validation_on_an_authenticated_read_is_named_by_its_invoice_id(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        catalogue = _catalogue(
            [
                seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
                seed_payload(SeedCase(2, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
            ],
            authority=operation,
        )
        repo.save(catalogue, operation=operation)
        _fine_id, failing_id = catalogue.invoices
        _mutate_stored(profile, failing_id, _unknown_category)
        trusted = repo.load_authenticated(operation=operation)

        with pytest.raises(InvoiceValidationError) as one:
            trusted.require(failing_id, authority=operation)
        with pytest.raises(InvoiceValidationError) as every:
            trusted.values(authority=operation)

        for refused in (one, every):
            assert refused.value.context == {"invoice_id": failing_id, "field": "iva_category"}


def test_a_rate_not_in_force_still_refuses_the_invoice_an_authenticated_read_returns(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Dated registry rules stay on the authenticated read; only the returned invoice is checked."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        stale = seed_payload(SeedCase(1, date(_HORIZON - 2, 11, 15), ("RATE_2",)))
        fine = seed_payload(SeedCase(2, date(_HORIZON - 1, 7, 7), ("RATE_21",)))
        catalogue = _catalogue([stale, fine], authority=operation)
        repo.save(catalogue, operation=operation)
        stale_id, fine_id = catalogue.invoices

        def move_out_of_window(envelope: dict[str, Any]) -> None:
            envelope["payload"]["issued_at"] = f"{_HORIZON - 1}-02-03"

        _mutate_stored(profile, stale_id, move_out_of_window)
        trusted = repo.load_authenticated(operation=operation)

        assert trusted.require(fine_id, authority=operation).invoice_id == fine_id
        with pytest.raises(
            (ValidationError, InvoiceValidationError), match="line rate RATE_2 was not in force on 2025-02-03"
        ):
            trusted.require(stale_id, authority=operation)
        with pytest.raises(
            (ValidationError, InvoiceValidationError), match="line rate RATE_2 was not in force on 2025-02-03"
        ):
            trusted.values(authority=operation)


def test_an_inner_schema_stamp_other_than_current_is_refused_before_anything_is_trusted(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A catalogue not written under the current schema is never handed to the trusted decode."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        original = _catalogue([seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",)))], authority=operation)
        repo.save(original, operation=operation)
        (invoice_id,) = original.invoices

        def restamp_and_renumber(envelope: dict[str, Any]) -> None:
            envelope["schema_version"] = INVOICE_CATALOGUE_NAMESPACE.schema_version + 1
            envelope["payload"]["invoice_number"] = "PASS-9999"

        _mutate_stored(profile, invoice_id, restamp_and_renumber)

        with pytest.raises(EnvelopeVersionError):
            repo.load_authenticated(operation=operation)


def test_a_foreign_record_refuses_the_read_though_no_read_returns_it(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The ownership guard reads every stored record's bucket, validated or not."""
    from .....domain.invoices.errors import InvoicePersistenceError

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        repo = InvoiceCatalogueRepository()
        catalogue = _catalogue(
            [
                seed_payload(SeedCase(1, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
                seed_payload(SeedCase(2, date(_HORIZON - 1, 7, 7), ("RATE_21",))),
            ],
            authority=operation,
            bucket_id=profile.bucket_id,
        )
        repo.save(catalogue, operation=operation)
        _first, second = catalogue.invoices

        def attribute_elsewhere(envelope: dict[str, Any]) -> None:
            envelope["payload"]["bucket_id"] = "00000000-0000-4000-8000-0000000000ff"

        _mutate_stored(profile, second, attribute_elsewhere)

        with pytest.raises(InvoicePersistenceError, match="carries invoices attributed to"):
            repo.load_authenticated(operation=operation)


_ENTRY_POINT: Final = "decode_authenticated_invoice_catalogue"
_REPOSITORY_MODULE: Final = "src/cadrumo/adapters/persistence/profile/invoices.py"
_REPOSITORY_METHOD: Final = "_authenticated"


def _entry_point_references(source: str) -> list[str]:
    """Return the enclosing function of every reference to the trusted entry point."""
    tree = ast.parse(source)
    found: list[str] = []

    def visit(node: ast.AST, enclosing: str) -> None:
        for child in ast.iter_child_nodes(node):
            scope = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else enclosing
            named = (
                (isinstance(child, ast.Name) and child.id == _ENTRY_POINT)
                or (isinstance(child, ast.Attribute) and child.attr == _ENTRY_POINT)
                or (isinstance(child, ast.alias) and child.name == _ENTRY_POINT)
            )
            if named:
                found.append(enclosing)
            visit(child, scope)

    visit(tree, "<module>")
    return found


def test_the_reference_scan_sees_aliased_and_attribute_references() -> None:
    """Positive control: an aliased import and an attribute call in a write path are both found."""
    source = (
        "from cadrumo.domain.invoices.catalogue import decode_authenticated_invoice_catalogue as decode\n"
        "from cadrumo.domain.invoices import catalogue\n"
        "def mutate(records):\n"
        "    return catalogue.decode_authenticated_invoice_catalogue(records)\n"
    )
    assert _entry_point_references(source) == ["<module>", "mutate"]


def test_only_the_repository_authenticated_read_reaches_the_trusted_entry_point() -> None:
    """No production module but the repository names the entry point, and only where its authenticated reads decode."""
    callers: dict[str, list[str]] = {}
    for path in production_python_files():
        references = _entry_point_references(path.read_text(encoding="utf-8"))
        if references:
            callers[repo_relative(path)] = references

    assert set(callers) == {_REPOSITORY_MODULE}
    assert set(callers[_REPOSITORY_MODULE]) == {"<module>", _REPOSITORY_METHOD}
    assert callers[_REPOSITORY_MODULE].count("<module>") == 1
