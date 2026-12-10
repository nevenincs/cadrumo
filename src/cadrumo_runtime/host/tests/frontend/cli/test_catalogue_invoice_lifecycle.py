"""CLI regression for the catalogue-invoice ``view`` and ``remove`` verbs.

The reconciliation catalogue gained ``create`` and ``list`` operator verbs but
no single-record read or delete. Without ``view`` an operator cannot confirm
the long content-addressed ``invoice_id`` that ``link --invoice-id`` resolves;
without ``remove`` a mistaken ``create`` is permanent. These tests exercise the
now-working verbs through the live Typer tree, an enrolled exact-profile
worker, and the real encrypted catalogue, and pin the refusals:

* ``view`` resolves a full id and an unambiguous prefix, and refuses an unknown
  id with the localized not-found message;
* ``remove`` requires ``--yes``, deletes an unlinked invoice, and refuses an
  invoice that still carries linked transactions (the bidirectional link must
  never be silently orphaned).
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.application.invoices.catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
    INVOICE_ADD_VALIDATION_REFUSAL_CODE,
)
from cadrumo.application.invoices.catalogue_read_operation import INVOICE_VIEW_OPERATION_DEFINITION_ID
from cadrumo.application.invoices.catalogue_remove_operation import INVOICE_REMOVE_OPERATION_DEFINITION_ID
from cadrumo.application.invoices.catalogue_update_operation import (
    INVOICE_UPDATE_OPERATION_DEFINITION_ID,
    build_invoice_update_definition,
    build_invoice_update_registration,
)
from cadrumo.application.operations.error_detail import operation_error_detail_schema, resolve_operation_error_detail
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRefusalCode,
    OperationResultProjectionRefusalV1,
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.business_premises import SituacionInmueble
from cadrumo.tests.cli_envelope import require_error_document, unwrap_cli_result
from cadrumo.tests.cli_text_output_support import line_value

from .isolated_profile_storage_fixtures import active_profile_isolated_backend
from .native_api_cli_support import NativeApiCliSession
from .test_runtime_invoice_add import (
    catalogue_after_password_login,
    native_invoice_runtime_session,
    password_profile_session,
)

_YEAR = filing_year_envelope().horizon

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]
__all__ = ["active_profile_isolated_backend"]

_RECEIVED_COUNTERPARTY_CIF = "B00010157"
_RUNTIME_OPERATIONS = frozenset(
    {
        INVOICE_ADD_OPERATION_DEFINITION_ID,
        INVOICE_VIEW_OPERATION_DEFINITION_ID,
        INVOICE_REMOVE_OPERATION_DEFINITION_ID,
    }
)


def _create_catalogue_invoice(session: NativeApiCliSession[None], *, invoice_number: str = "2026-0142") -> str:
    result = session.invoke_password(
        "app", "ledger", "invoice", "add",
        "--kind", "received",
        "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
        "--counterparty-name", "Papeleria Sol SL",
        "--invoice-number", invoice_number,
        "--invoice-date", date(_YEAR, 3, 10).isoformat(),
        "--country-code", "ES",
        "--taxable-base", "100.00", "--iva-rate", "21", "--iva-category", "domestic_general",
        output_format="text",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    invoice_id = line_value(result.output, "invoice_id")
    assert len(invoice_id) == 64, invoice_id
    return invoice_id


def _invoke_open_profile(session: NativeApiCliSession[None], *command: str) -> Result:
    """Authenticate each invocation through its protected password frame."""
    return session.invoke_password(*command, output_format="text")


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_figures_stdin_omits_recorded_failure_detail(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, run_cadrumo_cli
) -> None:
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_RUNTIME_OPERATIONS | {INVOICE_UPDATE_OPERATION_DEFINITION_ID},
    ) as session:
        original = _create_catalogue_invoice(session)
        update = ("app", "ledger", "invoice", "update", original[:8])
        command = (*update, "--figures-stdin")
        refused = session.invoke_credential_reference(*command, stdin='{"taxable_base":"110.00","total":"987.65"}')
        assert refused.exit_code != 0, refused.output
        assert "987.65" not in refused.output
        assert "133.10" not in refused.output
        error = require_error_document(refused.output)["error"]
        context = cast(dict[str, object], error["context"])
        assert context["effect"] == "none"
        assert error["code"] == "ERROR_INVOICE_VALIDATION"
        assert context["terminal_condition"] == "failed"
        operation_id = context["operation_id"]
        assert isinstance(operation_id, str) and len(operation_id) == 64

        ordinary = session.invoke_password(*update, "--taxable-base", "110.00", "--total", "987.65")
        assert ordinary.exit_code != 0, ordinary.output
        ordinary_error = require_error_document(ordinary.output)["error"]
        assert ordinary_error["code"] == "REFUSED_CLI_BOUNDARY", ordinary.output
        ordinary_context = cast(dict[str, object], ordinary_error["context"])
        assert ordinary_context["fields"] == "grand_total"
        ordinary_id = ordinary_context["operation_id"]
        assert isinstance(ordinary_id, str) and ordinary_id != operation_id

        journal = OperationJournalRepository(storage_root=tmp_path / "cadrumo-storage")
        protected = asyncio.run(journal.load(operation_id))
        unprotected = asyncio.run(journal.load(ordinary_id))
        assert protected.omit_failure_detail
        assert not unprotected.omit_failure_detail
        assert protected.terminal_receipt is not None
        assert protected.terminal_receipt.error_detail_ref is None
        assert protected.terminal_receipt.failure_error_code == error["code"]
        assert protected.terminal_receipt.diagnostic_ref is not None
        assert unprotected.terminal_receipt is not None and unprotected.terminal_receipt.error_detail_ref is not None

        definition = build_invoice_update_definition(lambda **_kwargs: pytest.fail("unexpected executor"))
        registration = build_invoice_update_registration(definition)
        registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
        with password_profile_session(session.profile_id, authority_operation):
            operands = operation_secure_reference_repository()
            for snapshot in (protected, unprotected):
                detail = asyncio.run(
                    resolve_operation_error_detail(
                        journal,
                        registry,
                        operands,
                        OperationResultProjectionRequestV1(
                            operation_id=snapshot.operation_id,
                            terminal_revision=snapshot.revision,
                            definition_contract_digest=snapshot.definition_contract_digest,
                            result_schema=operation_error_detail_schema(),
                        ),
                    )
                )
                if snapshot.omit_failure_detail:
                    assert isinstance(detail, OperationResultProjectionRefusalV1)
                    assert detail.code is OperationResultProjectionRefusalCode.RESULT_PROJECTION_UNAVAILABLE
                else:
                    assert isinstance(detail, OperationResultProjectionSuccessV1)
                    assert detail.projection.error_code == error["code"]


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_figures_stdin_commits_and_preserves_audit(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, run_cadrumo_cli
) -> None:
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_RUNTIME_OPERATIONS | {INVOICE_UPDATE_OPERATION_DEFINITION_ID},
    ) as session:
        original = _create_catalogue_invoice(session)
        command = ("app", "ledger", "invoice", "update", original[:8], "--figures-stdin")
        updated = session.invoke_credential_reference(
            *command, "--notes", "synthetic correction", stdin='{"taxable_base":"110.00","total":"133.10"}'
        )
        assert updated.exit_code == 0, updated.output
        correction = unwrap_cli_result(updated)
        corrected_id = correction["invoice_id"]
        assert isinstance(corrected_id, str) and corrected_id != original
        assert correction["base_total"] == "110.00"
        assert correction["grand_total"] == "133.10"
        assert correction["notes"] == "synthetic correction"
        event_ids = cast(list[str], correction["bucket_event_ids"])
        assert len(event_ids) == 1

        with password_profile_session(session.profile_id, authority_operation):
            events = BucketEventHistoryRepository().load().events
            event = events[event_ids[0]]
            assert event.object_id == original
            assert event.payload["corrected_invoice_id"] == corrected_id


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_records_a_retention_amount(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``catalogue create`` (#66) persists a declared RIRPF art. 95 retención.

    Neither catalogue-invoice creation path could set ``retention_rate`` /
    ``retention_amount`` before this wiring, so a received invoice's
    withholding could never be recorded through the CLI at all.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Asesoria Profesional SL",
            "--invoice-number", "2026-RETENCION-001",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--retention-rate", "0.15", "--retention-amount", "150.00",
            output_format="text",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        invoice_id = line_value(result.output, "invoice_id")

        stored = catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id)
        assert stored is not None
        assert stored.retention_rate == Decimal("0.15")
        assert stored.retention_amount == Decimal("150.00")


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_refuses_a_retention_rate_without_an_amount(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """A rate alone gets a structured refusal without changing the catalogue."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        before = catalogue_after_password_login(session.profile_id, authority_operation)
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Asesoria Profesional SL",
            "--invoice-number", "2026-RETENCION-002",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--retention-rate", "0.15",
        )  # fmt: skip
        assert result.exit_code == 2, result.output
        error = require_error_document(result.output)["error"]
        context = cast(dict[str, object], error["context"])
        assert error["code"] == "REFUSED_CLI_BOUNDARY"
        assert context["refusal_code"] == INVOICE_ADD_VALIDATION_REFUSAL_CODE
        assert context["terminal_condition"] == "refused"
        assert context["effect"] == "none"
        assert isinstance(context["operation_id"], str) and len(context["operation_id"]) == 64

        after = catalogue_after_password_login(session.profile_id, authority_operation)
        assert after == before


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_view_resolves_full_id_and_prefix(tmp_path: Path, run_cadrumo_cli) -> None:
    """``view`` shows one catalogue invoice by full id and by unambiguous prefix."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        invoice_id = _create_catalogue_invoice(session)

        by_full = session.invoke_password("app", "ledger", "invoice", "view", invoice_id, output_format="text")
        assert by_full.exit_code == 0, by_full.output
        assert line_value(by_full.output, "invoice_id") == invoice_id

        by_prefix = session.invoke_password("app", "ledger", "invoice", "view", invoice_id[:8], output_format="text")
        assert by_prefix.exit_code == 0, by_prefix.output
        assert line_value(by_prefix.output, "invoice_id") == invoice_id


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_view_refuses_unknown_id(tmp_path: Path, run_cadrumo_cli) -> None:
    """An id matching no invoice is refused, naming the id — never a silent miss."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        _create_catalogue_invoice(session)
        result = session.invoke_password("app", "ledger", "invoice", "view", "deadbeefdeadbeef", output_format="text")
        assert result.exit_code != 0, result.output
        assert "deadbeefdeadbeef" in result.output, result.output


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_remove_requires_confirmation(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``remove`` without ``--yes`` is refused and leaves the record intact."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        invoice_id = _create_catalogue_invoice(session)

        result = session.invoke_password("app", "ledger", "invoice", "remove", invoice_id, output_format="text")
        assert result.exit_code != 0, result.output

        # The unconfirmed refusal deleted nothing.
        assert (
            catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id) is not None
        )


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_remove_deletes_unlinked_invoice(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``remove --yes`` deletes an unlinked invoice and the deletion persists."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        invoice_id = _create_catalogue_invoice(session)

        result = session.invoke_password(
            "app", "ledger", "invoice", "remove", invoice_id[:8], "--yes", output_format="text"
        )
        assert result.exit_code == 0, result.output
        assert line_value(result.output, "invoice_id") == invoice_id

        assert catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id) is None


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_remove_refuses_linked_invoice(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``remove`` refuses an invoice still linked to a transaction.

    Deleting it from the catalogue alone would leave the transaction side citing
    a vanished invoice; the verb refuses and the record stays put. The full
    create -> link -> remove chain is exercised through the CLI.
    """
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=_RUNTIME_OPERATIONS,
        authority_operation=authority_operation,
    ) as session:
        add = session.invoke_password(
            "app", "ledger", "add",
            "--date", date(_YEAR, 3, 10).isoformat(), "--amount", "121.00",
            "--direction", "OUTGOING", "--description", f"Supplier {_RECEIVED_COUNTERPARTY_CIF}",
            output_format="text",
        )  # fmt: skip
        assert add.exit_code == 0, add.output
        transaction_id = line_value(add.output, "ID")

        invoice_id = _create_catalogue_invoice(session)
        linked = _invoke_open_profile(session, "app", "ledger", "link", transaction_id, "--invoice-id", invoice_id)
        assert linked.exit_code == 0, linked.output

        removed = session.invoke_password("app", "ledger", "invoice", "remove", invoice_id, "--yes")
        assert removed.exit_code != 0, removed.output
        error = require_error_document(removed.output)["error"]
        assert error["code"] == "ERROR_INVOICE_VALIDATION", error
        # The refusal serves its public detail: the invoice, the movements still citing it, and the unlink door.
        assert error["context"]["invoice_id"] == invoice_id, error
        assert transaction_id in error["context"]["linked_transaction_ids"], error
        assert "app ledger unlink" in error["message"], error
        assert "Traceback" not in removed.output

        # The linked invoice was not deleted and still cites the transaction.
        stored = catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id)
        assert stored is not None
        assert stored.linked_transaction_ids == (transaction_id,), stored.linked_transaction_ids


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_refuses_an_omitted_country_code(tmp_path: Path, run_cadrumo_cli) -> None:
    """``--country-code`` is mandatory, because it routes both informativas.

    Both canonical entry verbs used to default it to ``ES``. The slim verb they
    replace defaults it to nothing and either derives the country from the EU
    IVA-ID prefix or raises, so repointing the operator's bare verbs onto the
    canonical aggregate would have converted a derive-or-raise into a silent
    domestic assumption.

    A silent ``ES`` is not a cosmetic default on this axis. The M347 projection
    filters on the counterparty country being ``ES``, so a foreign invoice
    stamped domestic is pulled INTO M347 and can carry a party over the
    declaration floor, while M349 declares the wrong member state. The
    canonical record has no EU IVA-ID field to derive a country from -- by
    design, since the tax id already IS the NIF-IVA for a non-ES country -- so
    the honest remedy is to require the operator to state it.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Papeleria Sol SL",
            "--invoice-number", "2026-NOCOUNTRY-001",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--taxable-base", "100.00", "--iva-rate", "21",
            output_format="text",
        )  # fmt: skip

    assert result.exit_code != 0, result.output
    # Names the missing option rather than failing generically, so the operator
    # is told what to supply instead of being left to guess.
    assert "--country-code" in result.output


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_still_accepts_an_explicit_domestic_country_code(tmp_path: Path, run_cadrumo_cli) -> None:
    """Positive control for the refusal above.

    A gate that refuses everything passes its own negative test and is worse
    than no gate, so the domestic case an operator previously got by omission
    must still succeed when it is stated explicitly.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Papeleria Sol SL",
            "--invoice-number", "2026-WITHCOUNTRY-001",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "100.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            output_format="text",
        )  # fmt: skip

        assert result.exit_code == 0, result.output
        assert len(line_value(result.output, "invoice_id")) == 64


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_accepts_every_regime_option_and_holds_the_totals_identity(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """All four regime axes are expressible from the CLI, and the identity holds.

    Before these options existed every canonically-written invoice was
    ORDINARIA with no series and no recargo by construction, and a
    rectificativa could not be entered at all -- so an operator could not
    express a regime the aggregate had always modelled.

    The identity asserted here is the invoice-total decomposition rule:
    grand_total equals base plus cuota plus recargo, with the retención
    OUTSIDE it. A recargo is charged on top of the cuota and is collected from
    the customer; a retención is withheld from the payment. Putting the
    retención inside the total would overstate what the customer owes, and
    putting the recargo outside it would understate the invoice.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "B00015016",
            "--counterparty-name", "Minorista Recargo SL",
            "--invoice-number", "2026-REG-001",
            "--invoice-date", date(_YEAR, 5, 4).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21",
            "--invoice-class", "RECTIFICATIVA",
            "--series", "R",
            "--rectifies-invoice-number", "2026-0044",
            "--recargo", "52.00",
            "--iva-category", "domestic_general",
            output_format="text",
        )  # fmt: skip

        assert result.exit_code == 0, result.output
        assert line_value(result.output, "invoice_class") == "RECTIFICATIVA"
        assert line_value(result.output, "series") == "R"
        assert line_value(result.output, "recargo_amount") == "52.00"
        # 1000 base + 210 cuota + 52 recargo, the recargo INSIDE the total.
        assert line_value(result.output, "grand_total") == "1262.00"


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_refuses_an_unknown_invoice_class_naming_the_accepted_set(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """A closed axis must instruct on parse failure, never fail bare.

    The option is typed on the enum so click renders the accepted set rather
    than leaving the operator to guess, which is the CLI boundary's job for
    every closed value set.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "B00015016",
            "--counterparty-name", "Cliente SL",
            "--invoice-number", "2026-REG-002",
            "--invoice-date", date(_YEAR, 5, 4).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--invoice-class", "no-such-class",
            output_format="text",
        )  # fmt: skip

    assert result.exit_code != 0
    assert "RECTIFICATIVA" in result.output


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_records_a_business_premises_lease(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """``invoice add`` stores the lessor's lease facts Modelo 347 relates (RD 1065/2007 art. 34.1.d)."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "B00015057",
            "--counterparty-name", "Inquilino Local SL",
            "--invoice-number", "2026-ALQ-001",
            "--invoice-date", date(_YEAR, 3, 1).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--arrendamiento-local-negocio",
            "--situacion-inmueble", "1",
            "--referencia-catastral", "9872023VH5797S0001WX",
            output_format="text",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        invoice_id = line_value(result.output, "invoice_id")
        stored = catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id)
        assert stored is not None
        lease = stored.business_premises_lease
        assert lease is not None
        assert lease.situacion_inmueble is SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE
        assert lease.referencia_catastral == "9872023VH5797S0001WX"


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_refuses_a_situacion_outside_the_record_design(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """A situación code the 347 design does not define is refused before anything is written."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        before = catalogue_after_password_login(session.profile_id, authority_operation)
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "issued",
            "--counterparty-nif", "B00015057",
            "--counterparty-name", "Inquilino Local SL",
            "--invoice-number", "2026-ALQ-002",
            "--invoice-date", date(_YEAR, 3, 1).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--arrendamiento-local-negocio",
            "--situacion-inmueble", "7",
        )  # fmt: skip
        assert result.exit_code == 2, result.output
        after = catalogue_after_password_login(session.profile_id, authority_operation)
        assert len(after.invoices) == len(before.invoices)


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_records_the_recipient_period_election_from_its_year_and_token(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, run_cadrumo_cli
) -> None:
    """LIVA art. 114.Dos.1.º leaves the recipient a choice, and the CLI can now state it.

    The elected declaración-liquidación is given as a filing year and a bare
    AEAT period token, the one period grammar every other verb speaks, and
    reaches the record as the period it names.
    """
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        catalogue = resolve_invoice_legal_classification_catalogue(effective_date=date(_YEAR, 3, 10))
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Proveedor Rectificativa SL",
            "--invoice-number", "2026-ELECCION-001",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--invoice-class", "RECTIFICATIVA",
            "--series", "R",
            "--rectifies-invoice-number", "2026-0100",
            "--rectification-method", str(catalogue.diferencia_token),
            "--rectification-cause", str(catalogue.otra_modificacion_cause_token),
            "--rectification-direction", str(catalogue.aumento_token),
            "--document-received-on", date(_YEAR, 3, 20).isoformat(),
            "--recipient-increase-year", str(_YEAR),
            "--recipient-increase-period", "2T",
            output_format="text",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        invoice_id = line_value(result.output, "invoice_id")

        stored = catalogue_after_password_login(session.profile_id, authority_operation).invoices.get(invoice_id)
        assert stored is not None
        assert stored.recipient_increase_period == Period.from_year_and_code(_YEAR, "2T")
        assert stored.issuer_minoracion_election is None
        assert stored.art_80_tres_obligations_attested is None


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
def test_catalogue_create_refuses_an_elected_year_with_no_period_token(tmp_path: Path, run_cadrumo_cli) -> None:
    """A year names no declaración-liquidación on its own, so the half-stated pair refuses."""
    with native_invoice_runtime_session(
        tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_RUNTIME_OPERATIONS
    ) as session:
        catalogue = resolve_invoice_legal_classification_catalogue(effective_date=date(_YEAR, 3, 10))
        result = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", _RECEIVED_COUNTERPARTY_CIF,
            "--counterparty-name", "Proveedor Rectificativa SL",
            "--invoice-number", "2026-ELECCION-002",
            "--invoice-date", date(_YEAR, 3, 10).isoformat(),
            "--country-code", "ES",
            "--taxable-base", "1000.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--invoice-class", "RECTIFICATIVA",
            "--series", "R",
            "--rectifies-invoice-number", "2026-0101",
            "--rectification-method", str(catalogue.diferencia_token),
            "--rectification-cause", str(catalogue.otra_modificacion_cause_token),
            "--rectification-direction", str(catalogue.aumento_token),
            "--document-received-on", date(_YEAR, 3, 20).isoformat(),
            "--recipient-increase-year", str(_YEAR),
            output_format="text",
        )  # fmt: skip

        assert result.exit_code != 0, result.output
