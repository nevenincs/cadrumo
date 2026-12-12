"""CLI surface tests for ``aeat app ledger preflight``."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date

import pytest
from click.testing import Result

from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .cli_fixture_worlds import invoke_joined_cli as invoke_cached_cli
from .profile_world_fixtures import (
    active_profile_isolated_backend,
)

__all__ = ["active_profile_isolated_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(args)


def test_preflight_requires_period_flag() -> None:
    """The verb requires --period; missing it surfaces as a Typer usage error."""

    result = _invoke(["app", "ledger", "preflight", "--year", "2026"])
    assert result.exit_code != 0, result.output


def test_preflight_empty_catalogue_is_ready() -> None:
    """An active bucket with no transactions stays ready but warns that zero is an operator assertion."""

    result = _invoke(["app", "ledger", "preflight", "--period", "1T", "--year", "2026"])
    assert result.exit_code == 0, result.output
    assert "checked\t0" in result.output
    assert "issues\t0" in result.output
    assert "ready\ttrue" in result.output
    assert "advisory\tempty_ledger" in result.output
    # The advisory's CODE, not its sentence. The sentence renders in the
    # operator's language, so matching English asserted the ambient locale
    # rather than the advisory. That it carries wording at all is asserted
    # below, so dropping the prose match loses nothing.
    assert "notice	ledger.preflight.empty_period" in result.output
    advisory = next(
        line for line in result.output.splitlines() if line.startswith("notice	ledger.preflight.empty_period	")
    )
    assert advisory.split("	", 2)[2].strip(), "the empty-period advisory carries no wording"


def test_preflight_empty_catalogue_json_notice_marks_warning() -> None:
    """The empty-ledger advisory is part of the JSON envelope, not only text output."""

    result = _invoke(["--format", "json", "app", "ledger", "preflight", "--period", "1T", "--year", "2026"])

    assert result.exit_code == 0, result.output
    envelope = json.loads(result.output)
    assert envelope["status"] == "warning", envelope
    assert envelope["result"]["ready"] is True, envelope
    assert envelope["result"]["checked_transaction_count"] == 0, envelope
    notice = envelope["notices"][0]
    assert notice["severity"] == "warning"
    assert notice["code"] == "ledger.preflight.empty_period"
    assert notice["action"] is None
    assert notice["context"] == {
        "period": "1T",
        "year": "2026",
    }
    assert "suggestion" not in notice


def test_preflight_rejects_malformed_period() -> None:
    """A period that does not match the canonical regex is rejected
    before the application service is reached."""

    result = _invoke(["app", "ledger", "preflight", "--period", "not-a-period", "--year", "2026"])
    assert result.exit_code != 0, result.output


def test_preflight_help_advertises_local_only() -> None:
    """Help text must signal `local-only` so the operator cannot mistake
    the verb for an AEAT-contacting probe."""

    result = _invoke(["app", "ledger", "preflight", "--help"])
    assert result.exit_code == 0, result.output
    assert any(token in result.output.lower() for token in ("local-only", "local;", "nunca", "csak helyi")), (
        result.output
    )


def test_status_period_readiness_issues_include_tax_diagnostic_fields() -> None:
    add = _invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-05-02",
            "--amount",
            "121.00",
            "--direction",
            "OUTGOING",
            "--description",
            "classified but tax facts missing",
            "--classification",
            "BUSINESS",
            "--idempotency-key",
            "status-tax-diagnostics",
        ],
    )
    assert add.exit_code == 0, add.output

    result = _invoke(["app", "ledger", "status", "--period", "05", "--year", "2026"])

    assert result.exit_code == 0, result.output
    # Not-ready is asserted through the ISSUES rather than the summary
    # label, which is localised: a row carrying a readiness issue is by
    # definition not ready, and the label matched only under an English
    # ambient locale while naming no issue at all.
    readiness_issue_lines = [line for line in result.output.splitlines() if line.startswith("readiness_issue	")]
    assert readiness_issue_lines, result.output
    # The enum value as the domain spells it. Accepting a lowercase variant
    # invited a renderer that case-folds a transport token, which is the one
    # thing about this line that must not drift.
    assert "classification=BUSINESS" in result.output
    assert "category_id=-" in result.output
    assert "taxable_base=-" in result.output
    assert "iva_rate=-" in result.output
    assert "iva_amount=-" in result.output
    assert "reason=missing_category" in result.output


def test_status_money_totals_are_labelled_as_business_scope() -> None:
    business = _invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-05-02",
            "--amount",
            "121.00",
            "--direction",
            "OUTGOING",
            "--description",
            "business expense",
            "--classification",
            "BUSINESS",
            "--taxable-base",
            "100.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "21.00",
            "--category-id",
            "material_oficina",
            "--idempotency-key",
            "status-business-scope",
        ],
    )
    assert business.exit_code == 0, business.output
    personal = _invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-05-03",
            "--amount",
            "900.00",
            "--direction",
            "OUTGOING",
            "--description",
            "personal rent",
            "--classification",
            "PERSONAL",
            "--idempotency-key",
            "status-personal-excluded",
        ],
    )
    assert personal.exit_code == 0, personal.output

    result = _invoke(["app", "ledger", "status", "--period", "05", "--year", "2026"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "business_expense_total\t121" in lines
    assert "business_net_total\t-121" in lines
    assert not any(line.startswith("expense_total\t") for line in lines)
    assert not any(line.startswith("net_total\t") for line in lines)
    # A readiness issue line carries a hex digest, so "900" can occur in it by chance;
    # the personal amount must be absent as a value, not as a substring.
    values = {field.split("=", 1)[-1] for line in lines for field in line.split("\t")[1:]}
    assert not values & {"900", "900.00", "-900", "-900.00"}


def test_preflight_json_parses_with_foreign_movements_and_unlinked_invoices() -> None:
    """Preflight's JSON result admits every issue anchor the ledger issues.

    Foreign-currency manual movements are keyed on their own ids; an issued and
    a received catalogue invoice that no movement is linked to have no movement
    to key an invoice-side finding on, so it names the period. Both kinds must
    pass the result's own schema rather than refusing the whole read.
    """
    year = filing_year_envelope().horizon
    for index, (currency, direction) in enumerate((("USD", "OUTGOING"), ("GBP", "INCOMING"))):
        added = _invoke(
            [
                "app", "ledger", "add",
                "--date", date(year, 2, 10 + index).isoformat(),
                "--amount", "250.00",
                "--currency", currency,
                "--direction", direction,
                "--description", f"foreign movement {currency}",
                "--classification", "BUSINESS",
                "--idempotency-key", f"preflight-anchor-{currency}",
            ]
        )  # fmt: skip
        assert added.exit_code == 0, added.output
    # The received invoice's base sits far above the art. 108 escaso-valor
    # threshold and no movement pays it, so its deduction family stays
    # unresolved and the finding has no movement to name.
    for kind, number, base in (("issued", "FS250-E-1", "100.00"), ("received", "FS250-R-1", "5000.00")):
        invoice = _invoke(
            [
                "app", "ledger", "invoice", "add",
                "--kind", kind,
                "--counterparty-name", "Contraparte Sintetica SL",
                "--counterparty-nif", "B00015016",
                "--invoice-number", number,
                "--invoice-date", date(year, 2, 20).isoformat(),
                "--country-code", "ES",
                "--taxable-base", base, "--iva-rate", "21",
                "--iva-category", "domestic_general",
            ]
        )  # fmt: skip
        assert invoice.exit_code == 0, invoice.output

    result = _invoke(["--format", "json", "app", "ledger", "preflight", "--period", "1T", "--year", str(year)])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)["result"]
    anchors = {issue["transaction_id"] for issue in report["issues"]}
    assert "__period__" in anchors, report
    movement_anchors = anchors - {"__period__"}
    assert movement_anchors, report
    assert all(len(anchor) == 64 for anchor in movement_anchors), report
    assert report["ready"] is False

    # ``ledger check`` reports through the same issue payload.
    check = _invoke(["--format", "json", "app", "ledger", "check", "--period", "1T", "--year", str(year)])
    assert check.exit_code == 0, check.output
    checked = json.loads(check.stdout)["result"]
    assert "__period__" in {issue["transaction_id"] for issue in checked["issues"]}, checked


def test_preflight_takes_a_reta_cuota_as_outside_iva_whether_or_not_its_situation_is_stated() -> None:
    """A RETA cuota is ready with or without a stated IVA situation: no base imponible is asked for.

    A RETA cuota is a compulsory levy, not the consideration for a supply
    (LIVA art. 4.Uno), so the registry relates its spending category to
    domestic_not_subject. The category itself settles that no cuota is due;
    asking the person for a situation it already settles would be redundant.
    """
    year = filing_year_envelope().horizon
    for key, situation in (("fs251-reta-outside", ["--iva-category", "operacion_no_sujeta"]), ("fs251-reta-bare", [])):
        added = _invoke(
            [
                "app", "ledger", "add",
                "--date", date(year, 1, 30).isoformat(),
                "--amount", "250.00",
                "--direction", "OUTGOING",
                "--description", f"cuota RETA {key}",
                "--classification", "BUSINESS",
                "--category-id", "cuotas_autonomos_ss",
                *situation,
                "--idempotency-key", key,
            ]
        )  # fmt: skip
        assert added.exit_code == 0, added.output

    result = _invoke(["--format", "json", "app", "ledger", "preflight", "--period", "1T", "--year", str(year)])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)["result"]
    assert report["checked_transaction_count"] == 2, report
    assert report["issues"] == [], report
    assert report["ready"] is True, report


def test_preflight_serves_each_issue_in_the_persons_language_without_field_names() -> None:
    """The issue's reason stays a token; its detail is the catalogue sentence in the chosen language."""
    year = filing_year_envelope().horizon
    added = _invoke(
        [
            "app", "ledger", "add",
            "--date", date(year, 2, 10).isoformat(),
            "--amount", "121.00",
            "--direction", "OUTGOING",
            "--description", "gasto sin categoria",
            "--classification", "BUSINESS",
            "--idempotency-key", "preflight-served-words",
        ]
    )  # fmt: skip
    assert added.exit_code == 0, added.output

    result = _invoke(
        ["--language", "es", "--format", "json", "app", "ledger", "preflight", "--period", "1T", "--year", str(year)]
    )

    assert result.exit_code == 0, result.output
    issues = json.loads(result.stdout)["result"]["issues"]
    by_reason = {issue["reason"]: issue["detail"] for issue in issues}
    assert by_reason["missing_category"] == tr("application.ledger.preflight_detail.missing_category", locale="es")
    assert by_reason["missing_taxable_base"] == tr(
        "application.ledger.preflight_detail.missing_taxable_base", locale="es"
    )
    for detail in by_reason.values():
        assert "category_id" not in detail
        assert "taxable_base" not in detail
        assert "--" not in detail
