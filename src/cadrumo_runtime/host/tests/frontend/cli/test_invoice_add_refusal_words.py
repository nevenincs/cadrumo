"""The invoice add and preview verbs through the CLI boundary: a refusal says which rule, field and option.

Runs the live Typer tree against an enrolled exact-profile worker, so the words
the worker records for a refused invoice, the fields its rule names and the
option the command maps them to are the ones an operator reads.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from cadrumo.application.invoices.catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
    INVOICE_ADD_VALIDATION_REFUSAL_CODE,
)
from cadrumo.application.invoices.figures_preview_contracts import (
    INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID,
    InvoiceFiguresPreviewResult,
)
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.cli_envelope import require_error_document, unwrap_cli_result

from .isolated_profile_storage_fixtures import active_profile_isolated_backend
from .test_runtime_invoice_add import native_invoice_runtime_session

_YEAR = filing_year_envelope().horizon

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]
__all__ = ["active_profile_isolated_backend"]

_OPERATIONS = frozenset({INVOICE_ADD_OPERATION_DEFINITION_ID, INVOICE_FIGURES_PREVIEW_OPERATION_DEFINITION_ID})

# A synthetic issued invoice for services to a customer in the United Kingdom, a third country.
_SERVICES_TO_GB = (
    "--kind", "issued",
    "--counterparty-name", "Synthetic Client Ltd",
    "--invoice-date", date(_YEAR, 3, 10).isoformat(),
    "--operation-date", date(_YEAR, 3, 10).isoformat(),
    "--taxable-base", "1000.00",
    "--country-code", "GB",
    "--currency", "EUR",
)  # fmt: skip
_GB_TAX_ID = "GB123456789"


def test_a_refused_add_says_which_rule_and_field_refused_it_and_the_option_that_states_it(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """No IVA category places a 0 % invoice in a territory or regime, so the add asks for ``--iva-category``."""
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        refused = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB, "--invoice-number", "GB-REFUSED-1", "--iva-rate", "0"
        )
        worded = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB, "--invoice-number", "GB-REFUSED-2", "--iva-rate", "0",
            output_format="text",
        )  # fmt: skip

    assert refused.exit_code == 2, refused.output
    error = require_error_document(refused.output)["error"]
    context = cast(dict[str, object], error["context"])
    assert error["code"] == "REFUSED_CLI_BOUNDARY"
    assert context["refusal_code"] == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert (context["validation_code"], context["fields"], context["options"]) == (
        "invalid_invoice",
        "iva_category",
        "--iva-category",
    )
    rule_words = tr("application.invoices.add.errors.iva_category_required", locale="es")
    hint = tr("cli.app.ledger.invoice.add_refused_options", locale="es", options="--iva-category")
    assert error["message"] == f"{rule_words} {hint}"
    assert error["message"] != tr("errors.refused.refused_cli_validation_boundary", locale="es")

    assert worded.exit_code == 2, worded.output
    assert f"{rule_words} {hint}" in worded.output


def test_services_to_a_third_country_business_are_stored_as_not_subject(tmp_path: Path, run_cadrumo_cli) -> None:
    """Services to a business established outside the EU are located there (Ley 37/1992 art. 69.Uno.1º).

    The registry's IVA classification (rule R22, outbound B2B services) places
    them in ``operacion_no_sujeta``; stated with the customer's tax id, the add
    stores the invoice with no Spanish IVA.
    """
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        added = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB,
            "--invoice-number", "GB-SERVICES-1", "--iva-rate", "0",
            "--iva-category", "operacion_no_sujeta", "--counterparty-nif", _GB_TAX_ID,
        )  # fmt: skip

    assert added.exit_code == 0, added.output
    invoice = unwrap_cli_result(added)
    assert (invoice["kind"], invoice["counterparty_country"], invoice["iva_category"]) == (
        "issued",
        "GB",
        "operacion_no_sujeta",
    )
    assert (invoice["base_total"], invoice["iva_total"], invoice["grand_total"]) == ("1000.00", "0.00", "1000.00")


def test_a_base_without_a_rate_is_refused_unless_its_category_bears_no_cuota(tmp_path: Path, run_cadrumo_cli) -> None:
    """A missing rate never makes a taxed invoice exempt; a not-subject category needs none."""
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        refused = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB[:-4],
            "--country-code", "ES", "--currency", "EUR", "--invoice-number", "ES-NO-RATE-1",
            "--iva-category", "domestic_general", "--counterparty-nif", "B00010157",
        )  # fmt: skip
        not_subject = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB,
            "--invoice-number", "GB-NO-RATE-1",
            "--iva-category", "operacion_no_sujeta", "--counterparty-nif", _GB_TAX_ID,
        )  # fmt: skip

    assert refused.exit_code == 2, refused.output
    error = require_error_document(refused.output)["error"]
    context = cast(dict[str, object], error["context"])
    assert (context["validation_code"], context["fields"], context["options"]) == (
        "invalid_invoice",
        "iva_rate",
        "--iva-rate",
    )
    rule_words = tr("application.invoices.add.errors.iva_rate_required", locale="es")
    hint = tr("cli.app.ledger.invoice.add_refused_options", locale="es", options="--iva-rate")
    assert error["message"] == f"{rule_words} {hint}"
    assert not_subject.exit_code == 0, not_subject.output
    stored = unwrap_cli_result(not_subject)
    assert stored["iva_category"] == "operacion_no_sujeta"
    assert (Decimal(stored["iva_total"]), Decimal(stored["grand_total"])) == (Decimal("0"), Decimal("1000.00"))


def test_a_clave_on_a_third_country_service_names_the_member_state_it_lacks(tmp_path: Path, run_cadrumo_cli) -> None:
    """Clave S on a service to a GB business: the 349 reports operations with another Member State only.

    The United Kingdom is no Member State, and the service is located there (Ley 37/1992 art. 69.Uno.1º), so
    the operation is neither interior nor one the 349 reports (RIVA art. 79): the refusal names the missing
    Member State, not an interior operation.
    """
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        refused = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB,
            "--invoice-number", "GB-CLAVE-S-1", "--iva-rate", "0",
            "--iva-category", "operacion_no_sujeta", "--counterparty-nif", _GB_TAX_ID, "--operation-type", "S",
        )  # fmt: skip

    assert refused.exit_code == 2, refused.output
    message = str(require_error_document(refused.output)["error"]["message"])
    rule = tr("application.invoices.figures_preview.rule_finding.m349_clave_without_another_member_state", locale="es")
    assert message.startswith(rule), message
    assert "interior" not in message


def test_a_clave_against_another_category_names_the_clave_in_served_words(tmp_path: Path, run_cadrumo_cli) -> None:
    """Clave S declares an intra-community service; a French business's service stated as not subject disagrees.

    Neither is an interior operation: the refusal names the clave whose category the stated one contradicts.
    """
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        refused = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB[:-4],
            "--country-code", "FR", "--currency", "EUR",
            "--invoice-number", "FR-CLAVE-S-1", "--iva-rate", "0",
            "--iva-category", "operacion_no_sujeta", "--counterparty-nif", "FR40303265045", "--operation-type", "S",
        )  # fmt: skip

    assert refused.exit_code == 2, refused.output
    message = str(require_error_document(refused.output)["error"]["message"])
    rule = tr("application.invoices.figures_preview.rule_finding.m349_clave_category_mismatch", locale="es", clave="S")
    assert message.startswith(rule), message
    assert "%{" not in message and "interior" not in message


def test_a_received_invoice_number_in_lower_case_reads_back_as_the_invoice_it_stored(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """The record keeps the number upper-cased; the command recognises it, so a stored invoice never reads as refused."""
    received = (
        "app", "ledger", "invoice", "add",
        "--kind", "received",
        "--counterparty-name", "Synthetic Supplier Ltd",
        "--counterparty-nif", "IE1234567T",
        "--country-code", "IE",
        "--invoice-number", "ie-2026-001",
        "--invoice-date", date(_YEAR, 3, 10).isoformat(),
        "--currency", "EUR",
        "--taxable-base", "100.00", "--iva-rate", "21",
        "--iva-category", "domestic_general",
    )  # fmt: skip
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        added = session.invoke_password(*received)
        repeated = session.invoke_password(*received)

    assert added.exit_code == 0, added.output
    invoice = unwrap_cli_result(added)
    assert (invoice["kind"], invoice["invoice_number"], invoice["grand_total"]) == ("received", "IE-2026-001", "121.00")
    assert repeated.exit_code == 2, repeated.output
    context = cast(dict[str, object], require_error_document(repeated.output)["error"]["context"])
    assert (context["validation_code"], context["invoice_id"]) == ("duplicate_invoice", invoice["invoice_id"])


def test_the_preview_answer_through_the_command_line_is_the_preview_operations_own_record(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """The JSON result parses as the canonical preview record, every field included."""
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        previewed = session.invoke_password(
            "app", "ledger", "invoice", "preview", *_SERVICES_TO_GB,
            "--invoice-number", "GB-PREVIEW-1", "--iva-category", "operacion_no_sujeta",
        )  # fmt: skip
        profile_id = session.profile_id

    assert previewed.exit_code == 0, previewed.output
    result = unwrap_cli_result(previewed)
    # The test runner masks the profile id in captured output; restore it to parse the record strictly.
    answer = InvoiceFiguresPreviewResult.model_validate_json(json.dumps({**result, "profile_id": str(profile_id)}))
    # A not-subject category bears no cuota, so the base alone is the one exempt line add keeps: the
    # draft is whole, and only the missing tax id refuses it.
    assert answer.verdict == "would_refuse"
    assert "iva_category" in answer.required_fields
    assert answer.missing_fields == ()
    assert answer.totals.base is not None and answer.totals.base.decimal == "1000.00"
    assert [finding.code.value for finding in answer.rule_findings] == ["counterparty_tax_id_required"]
