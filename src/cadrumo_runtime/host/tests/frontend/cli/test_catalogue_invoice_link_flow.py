"""End-to-end CLI regression for the catalogue-invoice create -> link flow.

The documented ``invoice add`` -> ``link --invoice-id`` chain was once
unreachable: two invoice stores existed, and ``invoice add`` wrote the one
without ``linked_transaction_ids`` while ``link --invoice-id`` resolved the
other. That split is gone -- there is now a single
:class:`~cadrumo.domain.invoices.Invoice` in the
:class:`~cadrumo.domain.invoices.InvoiceCatalogue`, so ``add`` mints a
rich *linkable* invoice: ``aeat app ledger invoice add``.

These tests assert the now-working flow at the CLI boundary:

* ``catalogue create`` -> ``link --invoice-id <rich id>`` succeeds and the link
  is bidirectional (the invoice cites the transaction and the transaction cites
  the invoice), same active bucket; and
* an invoice stamped to a *different* bucket is still refused by the cross-bucket
  link guard (the guard is preserved, not weakened).

The live Typer tree and production repositories run against encrypted profile
storage through the enrolled exact-profile worker fixture.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from click.testing import Result

from cadrumo.adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.storage.envelope.contract import Envelope
from cadrumo.adapters.persistence.storage.secure_object_namespaces import INVOICE_CATALOGUE_NAMESPACE
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.invoices.catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
)
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.ledger.link_operation import LEDGER_LINK_OPERATION_DEFINITION_ID
from cadrumo.core.aggregation import IntracomOperationType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_boundary import authority_context
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.tests.cli_text_output_support import line_value

from .native_api_cli_support import NativeApiCliSession
from .test_runtime_invoice_add import (
    catalogue_after_password_login,
    native_invoice_runtime_session,
    password_profile_session,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_RUNTIME_OPERATIONS = frozenset({INVOICE_ADD_OPERATION_DEFINITION_ID})
_LINK_RUNTIME_OPERATIONS = _RUNTIME_OPERATIONS | {LEDGER_LINK_OPERATION_DEFINITION_ID}

# A valid Spanish CIF for the received-invoice counterparty; the rich Invoice
# aggregate validates the tax-id control digit, so an arbitrary token would be
# refused at construction.
_RECEIVED_COUNTERPARTY_CIF = "B00010157"
# The movement and the received invoice it pays share one day of a supported exercise.
_PAID_ON = date(filing_year_envelope().horizon, 3, 10)
_INTRA_COMMUNITY_ISSUED_ON = date(_PAID_ON.year, 2, 10)


def _invoke_open_profile(session: NativeApiCliSession[None], *command: str) -> Result:
    """Authenticate each invocation through its protected password frame."""
    return session.invoke_password(*command, output_format="text")


def _add_outgoing_transaction(session: NativeApiCliSession[None]) -> str:
    result = session.invoke_password(
        "app", "ledger", "add",
        "--date", _PAID_ON.isoformat(), "--amount", "121.00",
        "--direction", "OUTGOING", "--description", f"Supplier {_RECEIVED_COUNTERPARTY_CIF}",
        output_format="text",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    return line_value(result.output, "ID")


def _create_catalogue_invoice(session: NativeApiCliSession[None]) -> str:
    result = session.invoke_password(
        "app", "ledger", "invoice", "add",
        "--kind", "received",
        "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
        "--counterparty-name", "Papeleria Sol SL",
        "--invoice-number", f"{_PAID_ON.year}-0142",
        "--invoice-date", _PAID_ON.isoformat(),
        "--country-code", "ES",
        "--taxable-base", "100.00", "--iva-rate", "21", "--iva-category", "domestic_general",
        output_format="text",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    invoice_id = line_value(result.output, "invoice_id")
    # The rich invoice id is the content-addressed hex-64 hash that
    # ``link --invoice-id`` resolves, NOT the short slim ``invoice add`` id.
    assert len(invoice_id) == 64, invoice_id
    return invoice_id


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_then_link_succeeds_bidirectionally(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """The documented create -> link chain works end to end through the CLI.

    Before this verb existed there was no operator path to mint a linkable
    invoice, so ``link --invoice-id`` was dead for operators. The catalogue
    ``create`` verb closes that gap.
    """
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_LINK_RUNTIME_OPERATIONS,
        profile_value_operation_ids=frozenset({LEDGER_LINK_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        transaction_id = _add_outgoing_transaction(session)
        invoice_id = _create_catalogue_invoice(session)

        linked = _invoke_open_profile(session, "app", "ledger", "link", transaction_id, "--invoice-id", invoice_id)
        assert linked.exit_code == 0, linked.output
        assert line_value(linked.output, "invoice_id") == invoice_id

        check = session.invoke_password("app", "ledger", "check", "--every-period", output_format="text")
        assert check.exit_code == 0, check.output
        # ``check`` reports one-sided invoice/transaction links as issues; a clean
        # bidirectional link must not surface a link inconsistency for this id.
        assert "invoice-only" not in check.output, check.output
        assert "transaction-only" not in check.output, check.output

        # The link is persisted and bidirectional: the rich invoice now cites the
        # transaction, and the transaction cites the invoice (no one-sided link).
        stored = _stored_invoice(session.profile_id, authority_operation, invoice_id)
        assert stored is not None, "catalogue invoice missing after link"
        assert stored.linked_transaction_ids == (transaction_id,), stored.linked_transaction_ids


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_link_refuses_cross_bucket_catalogue_invoice(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """An invoice stamped to a foreign bucket is refused by the link guard.

    The catalogue ``create`` verb stamps the active bucket, but the cross-bucket
    guard in ``link`` must still refuse an invoice whose ``bucket_id`` names a
    different profile. Here a rich invoice carrying a foreign bucket id is
    planted directly, then ``link`` is attempted; the guard must refuse it rather
    than persist a cross-bucket link.

    The row is planted (and read back) through the secure-object substrate's
    own writer, not through :class:`InvoiceCatalogueRepository`:
    ``InvoiceCatalogueRepository`` binds to one bucket's store and refuses a
    catalogue naming a foreign bucket on both save and load (see
    ``test_invoices_bucket_binding.py``), so it cannot be used to construct
    this scenario. The planted row is still genuinely valid at every layer
    beneath that guard, which is what the ``link`` verb's own cross-bucket
    guard -- a different, still-live check -- has to catch.
    """
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_LINK_RUNTIME_OPERATIONS,
        profile_value_operation_ids=frozenset({LEDGER_LINK_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        transaction_id = _add_outgoing_transaction(session)

        with bundled_indexed_authority().operation():
            foreign_invoice = build_catalogue_invoice(
                bucket_id="some-other-bucket",
                kind=InvoiceKind.RECEIVED,
                counterparty_name="Foreign SL",
                counterparty_tax_id=_RECEIVED_COUNTERPARTY_CIF,
                counterparty_country="ES",
                invoice_number=f"{_PAID_ON.year}-9999",
                issued_at=_PAID_ON,
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("21"),
                currency="EUR",
                rate_provider=recorded_ecb_rate_provider(),
                operation=authority_operation,
            )
        with password_profile_session(session.profile_id, authority_operation):
            _write_raw_catalogue(build_invoice_catalogue([foreign_invoice]))

        linked = session.invoke_password(
            "app",
            "ledger",
            "link",
            transaction_id,
            "--invoice-id",
            foreign_invoice.invoice_id,
            output_format="text",
        )
        assert linked.exit_code != 0, linked.output
        # The guard refused before writing: the invoice must not cite the transaction.
        with password_profile_session(session.profile_id, authority_operation):
            reloaded = _load_raw_catalogue(authority=authority_operation).get(foreign_invoice.invoice_id)
        assert reloaded is not None
        assert reloaded.linked_transaction_ids == (), reloaded.linked_transaction_ids


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_link_accepts_the_invoice_prefix_that_match_prints(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``invoice match`` prints twelve-character ids; ``link`` resolves them to the one invoice."""
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_LINK_RUNTIME_OPERATIONS,
        profile_value_operation_ids=frozenset({LEDGER_LINK_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        transaction_id = _add_outgoing_transaction(session)
        invoice_id = _create_catalogue_invoice(session)

        linked = _invoke_open_profile(
            session, "app", "ledger", "link", transaction_id[:12], "--invoice-id", invoice_id[:12]
        )

        assert linked.exit_code == 0, linked.output
        assert line_value(linked.output, "invoice_id") == invoice_id
        stored = _stored_invoice(session.profile_id, authority_operation, invoice_id)
        assert stored is not None, "catalogue invoice missing after link"
        assert stored.linked_transaction_ids == (transaction_id,), stored.linked_transaction_ids


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_link_refuses_an_ambiguous_invoice_prefix_naming_the_candidates(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """A prefix that two invoices carry links nothing and lists both full ids."""
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_LINK_RUNTIME_OPERATIONS,
        profile_value_operation_ids=frozenset({LEDGER_LINK_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        transaction_id = _add_outgoing_transaction(session)
        with bundled_indexed_authority().operation():
            planted = [
                build_catalogue_invoice(
                    bucket_id=str(session.profile_id),
                    kind=InvoiceKind.RECEIVED,
                    counterparty_name="Papeleria Sol SL",
                    counterparty_tax_id=_RECEIVED_COUNTERPARTY_CIF,
                    counterparty_country="ES",
                    invoice_number=f"{_PAID_ON.year}-{number:04d}",
                    issued_at=_PAID_ON,
                    taxable_base=Decimal("100.00"),
                    iva_rate=Decimal("21"),
                    currency="EUR",
                    rate_provider=recorded_ecb_rate_provider(),
                    operation=authority_operation,
                )
                for number in range(1, 18)
            ]
        # Seventeen content-addressed hex ids cannot all begin with a different digit.
        by_first_digit: dict[str, list[str]] = {}
        for invoice in planted:
            by_first_digit.setdefault(invoice.invoice_id[0], []).append(invoice.invoice_id)
        prefix, candidates = next((digit, ids) for digit, ids in by_first_digit.items() if len(ids) > 1)
        with password_profile_session(session.profile_id, authority_operation):
            InvoiceCatalogueRepository(bucket_id=str(session.profile_id)).save(
                build_invoice_catalogue(planted), operation=authority_operation
            )

        linked = session.invoke_password(
            "app", "ledger", "link", transaction_id, "--invoice-id", prefix, output_format="text"
        )

        assert linked.exit_code != 0, linked.output
        assert all(candidate in linked.output for candidate in candidates), linked.output
        reloaded = catalogue_after_password_login(session.profile_id, authority_operation)
        assert len(reloaded.invoices) == len(planted)
        assert all(row.linked_transaction_ids == () for row in reloaded.invoices.values())


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
@pytest.mark.parametrize("blank", ["", "   "])
def test_link_refuses_a_blank_invoice_id_as_usage_naming_the_option(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli, blank: str
) -> None:
    """An empty or blank ``--invoice-id`` is a usage refusal, not a crash, and links nothing."""
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_LINK_RUNTIME_OPERATIONS,
        profile_value_operation_ids=frozenset({LEDGER_LINK_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        transaction_id = _add_outgoing_transaction(session)
        invoice_id = _create_catalogue_invoice(session)

        refused = _invoke_open_profile(session, "app", "ledger", "link", transaction_id, "--invoice-id", blank)

        assert refused.exit_code == 2, refused.output
        assert "'--invoice-id'" in refused.output, refused.output
        stored = _stored_invoice(session.profile_id, authority_operation, invoice_id)
        assert stored is not None
        assert stored.linked_transaction_ids == ()


def _stored_invoice(profile_id: UUID, authority_operation: PinnedAuthorityOperation, invoice_id: str) -> Invoice | None:
    return catalogue_after_password_login(profile_id, authority_operation).invoices.get(invoice_id)


def _write_raw_catalogue(catalogue: InvoiceCatalogue) -> None:
    """Persist ``catalogue`` straight through the secure-object substrate.

    Bypasses ``InvoiceCatalogueRepository``'s bucket-attribution guard so a
    foreign-bucket row can be planted for a guard-refusal test.
    """
    envelope = Envelope[InvoiceCatalogue](
        schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
        written_at=datetime(1980, 1, 1, 12, 0, tzinfo=UTC),
        classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        payload=catalogue,
    )
    SecureObjectRepository().save(
        namespace=INVOICE_CATALOGUE_NAMESPACE.namespace,
        object_key=INVOICE_CATALOGUE_NAMESPACE.require_default_object_key(),
        classification=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        schema_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode("utf-8"),
    )


def _load_raw_catalogue(*, authority: PinnedAuthorityOperation) -> InvoiceCatalogue:
    """Load the persisted catalogue straight through the secure-object substrate.

    Bypasses ``InvoiceCatalogueRepository``'s bucket-attribution guard so a
    catalogue holding a foreign-bucket row can still be read back to confirm
    it was left unmodified.
    """
    record = SecureObjectRepository().load(
        INVOICE_CATALOGUE_NAMESPACE.namespace,
        INVOICE_CATALOGUE_NAMESPACE.require_default_object_key(),
        expected_class=INVOICE_CATALOGUE_NAMESPACE.sensitivity,
        max_supported_version=INVOICE_CATALOGUE_NAMESPACE.schema_version,
    )
    assert record is not None, "expected the foreign catalogue row to be present"
    envelope = Envelope[InvoiceCatalogue].model_validate_json(
        record.payload.decode("utf-8"), context=authority_context(authority)
    )
    return envelope.payload


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_stamps_intra_community_category(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``--operation-type E`` stamps the iva_category the M349 calculation reads.

    Without it the catalogue invoice defaults to a domestic operation and never
    reaches Modelo 349. The supported goods/triangular codes (E/A/T) map onto an
    intra-community category; this is the CLI counterpart of the resolver test
    that proves the category drives the M349 aggregate.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "DE345678901",
            "--counterparty-name", "Kunde GmbH",
            "--invoice-number", f"EU-{_INTRA_COMMUNITY_ISSUED_ON.year}-001",
            "--invoice-date", _INTRA_COMMUNITY_ISSUED_ON.isoformat(),
            "--taxable-base", "2000.00", "--iva-rate", "0",
            "--country-code", "DE", "--operation-type", "E",
            output_format="text",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        invoice_id = line_value(result.output, "invoice_id")

        stored = _stored_invoice(session.profile_id, authority_operation, invoice_id)
        assert stored is not None, "catalogue invoice missing after create"
        assert stored.iva_category == IvaCategory("intra_community_supply")
        assert stored.operation_type is IntracomOperationType.E


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_stamps_service_operation_type(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """A service clave now stamps a service category, where it once stamped none.

    This test previously asserted ``iva_category is None`` -- pinning the gap
    rather than the behaviour. The enum had no member for an intra-community
    SERVICE, so ``--operation-type S`` produced a record with a clave and no
    IVA treatment at all, which left it ungrounded to every consumer that reads
    the category.

    The category is the service one, not the goods one: a B2B service is NO
    SUJETA in Spain because LIVA art. 69.Uno.1.º locates it where the recipient
    is established, whereas an entrega de bienes is EXEMPT under art. 25.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "DE345678901",
            "--counterparty-name", "Kunde GmbH",
            "--invoice-number", f"EU-{_INTRA_COMMUNITY_ISSUED_ON.year}-002",
            "--invoice-date", _INTRA_COMMUNITY_ISSUED_ON.isoformat(),
            "--taxable-base", "2000.00", "--iva-rate", "0",
            "--country-code", "DE", "--operation-type", "S",
            output_format="text",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        invoice_id = line_value(result.output, "invoice_id")

        stored = _stored_invoice(session.profile_id, authority_operation, invoice_id)
        assert stored is not None, "catalogue invoice missing after create"
        assert stored.operation_type is IntracomOperationType.S
        assert stored.iva_category == IvaCategory("intra_community_service_supply")
