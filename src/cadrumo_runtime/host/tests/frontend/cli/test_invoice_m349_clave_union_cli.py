"""A Modelo 349 clave on a third-country counterparty is refused by the invoice add and update verbs.

Runs the live Typer tree against an enrolled exact-profile worker, so the words
the worker records, the fields its rule names and the options the command maps
them to are the ones an operator reads.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import cast

import pytest

from cadrumo.application.invoices.catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
    INVOICE_ADD_VALIDATION_REFUSAL_CODE,
)
from cadrumo.application.invoices.catalogue_update_operation import INVOICE_UPDATE_OPERATION_DEFINITION_ID
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.rule_findings import InvoiceRuleFindingCode, rule_finding_words_key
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

_OPERATIONS = frozenset(
    {
        INVOICE_ADD_OPERATION_DEFINITION_ID,
        INVOICE_UPDATE_OPERATION_DEFINITION_ID,
    }
)

# A synthetic issued invoice for services to a British business, a third-country customer.
_SERVICES_TO_GB = (
    "--kind", "issued",
    "--counterparty-name", "Synthetic Client Ltd",
    "--counterparty-nif", "GB123456789",
    "--invoice-date", date(_YEAR, 3, 10).isoformat(),
    "--operation-date", date(_YEAR, 3, 10).isoformat(),
    "--taxable-base", "1000.00",
    "--iva-rate", "0",
    "--country-code", "GB",
    "--currency", "EUR",
)  # fmt: skip
_RULE_WORDS_KEY = rule_finding_words_key(InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE)


def test_an_add_stating_clave_s_for_a_british_customer_is_refused_naming_why_and_the_options(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """Clave ``S`` reports a prestación intracomunitaria; a British customer cannot receive one."""
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        refused = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB,
            "--invoice-number", "GB-CLAVE-S", "--iva-category", "intra_community_service_supply", "--operation-type", "S",
        )  # fmt: skip
        listed = session.invoke_password("app", "ledger", "invoice", "list")

    assert refused.exit_code == 2, refused.output
    error = require_error_document(refused.output)["error"]
    context = cast(dict[str, object], error["context"])
    assert context["refusal_code"] == INVOICE_ADD_VALIDATION_REFUSAL_CODE
    assert context["fields"] == "operation_type,counterparty_tax_id,counterparty_country"
    assert context["options"] == "--operation-type,--counterparty-nif,--country-code"
    hint = tr(
        "cli.app.ledger.invoice.add_refused_options",
        locale="es",
        options="--operation-type, --counterparty-nif, --country-code",
    )
    assert error["message"] == f"{tr(_RULE_WORDS_KEY, locale='es')} {hint}"
    assert listed.exit_code == 0, listed.output
    assert unwrap_cli_result(listed)["items"] == []


def test_an_update_adding_a_clave_to_a_british_customers_invoice_is_refused_naming_its_options(
    tmp_path: Path, run_cadrumo_cli
) -> None:
    """The correction path admits the record again, so it refuses the same clave, and names its options as add does."""
    with native_invoice_runtime_session(tmp_path, invoke_cli=run_cadrumo_cli, operation_ids=_OPERATIONS) as session:
        added = session.invoke_password(
            "app", "ledger", "invoice", "add", *_SERVICES_TO_GB,
            "--invoice-number", "GB-CLAVE-UPDATE", "--iva-category", "operacion_no_sujeta",
        )  # fmt: skip
        assert added.exit_code == 0, added.output
        invoice_id = str(unwrap_cli_result(added)["invoice_id"])
        refused = session.invoke_password(
            "app", "ledger", "invoice", "update", invoice_id,
            "--iva-category", "intra_community_service_supply", "--operation-type", "S",
        )  # fmt: skip
        shown = session.invoke_password("app", "ledger", "invoice", "list")

    assert refused.exit_code == 2, refused.output
    error = require_error_document(refused.output)["error"]
    context = cast(dict[str, object], error["context"])
    assert error["code"] == "REFUSED_CLI_BOUNDARY"
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE.value
    assert context["fields"] == "operation_type, counterparty_tax_id, counterparty_country"
    # The update states no tax id, which is part of the record's identity; it names the options it has.
    assert context["options"] == "--operation-type,--counterparty-country"
    hint = tr(
        "cli.app.ledger.invoice.add_refused_options", locale="es", options="--operation-type, --counterparty-country"
    )
    assert error["message"] == f"{tr(_RULE_WORDS_KEY, locale='es')} {hint}"
    rows = cast(list[dict[str, object]], unwrap_cli_result(shown)["items"])
    assert [(row["iva_category"], row.get("operation_type")) for row in rows] == [("operacion_no_sujeta", None)]
