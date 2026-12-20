"""CLI surface tests for ``aeat app ledger link`` and ``aeat app ledger check``."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.application.invoices.catalogue_add_contracts import (
    INVOICE_ADD_OPERATION_DEFINITION_ID,
)
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .cli_runner import invoke_cached_cli
from .isolated_profile_storage_fixtures import (
    active_profile_isolated_backend,
)
from .test_runtime_invoice_add import native_invoice_runtime_session, password_profile_session

_HORIZON = filing_year_envelope().horizon

__all__ = ["active_profile_isolated_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(args)


def test_link_requires_invoice_id() -> None:
    """`link` is invoice-only: --invoice-id is required, so a bare call refuses."""

    result = _invoke(["app", "ledger", "link", "0" * 64])
    assert result.exit_code != 0, result.output


def test_link_rejects_removed_evidence_id_grammar() -> None:
    """The retired `--evidence-id` option must be gone: evidence assignment is
    reserved for `aeat app ledger attach`. Passing it is an unknown-option error."""

    result = _invoke(["app", "ledger", "link", "0" * 64, "--invoice-id", "inv-1", "--evidence-id", "ev-123"])
    assert result.exit_code != 0, result.output
    # Click's own unknown-option message, which the docstring names as the
    # guard. The old disjunction also accepted "--evidence-id", but that is
    # the token the operator TYPED and Click echoes it inside the very error
    # being asserted -- so it could not tell a retired option from one that
    # resolved and failed for some other reason. Click does not localise.
    assert "No such option" in result.output


def test_link_refuses_unknown_transaction_id() -> None:
    """A transaction id absent from the active bucket's catalogue is
    refused before either repository write is attempted."""

    result = _invoke(
        ["app", "ledger", "link", "0" * 64, "--invoice-id", "inv-123"],
    )
    assert result.exit_code != 0, result.output


def test_link_help_advertises_local_only() -> None:
    """Help text must signal `local-only` so the operator cannot mistake
    the verb for an AEAT-contacting call."""

    result = _invoke(["app", "ledger", "link", "--help"])
    assert result.exit_code == 0, result.output
    assert any(token in result.output.lower() for token in ("local-only", "local;", "nunca", "csak helyi")), (
        result.output
    )


def test_link_help_describes_the_canonical_invoice_identity_without_a_command_hint() -> None:
    """``--invoice-id`` help describes its input without redeclaring a command path."""

    result = invoke_cached_cli(["app", "ledger", "link", "--help"], env={"COLUMNS": "240"})

    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "aeat app ledger invoice add" not in flat
    assert "--invoice-id" in flat


def test_check_empty_catalogue_is_ready() -> None:
    """An active bucket with no transactions has no year to check, so a check of every period is ready."""

    result = _invoke(["app", "ledger", "check", "--every-period"])
    assert result.exit_code == 0, result.output
    assert "checked\t0" in result.output
    assert "issues\t0" in result.output
    assert "ready\ttrue" in result.output


def _add_business_expense(*, booked_date: str, idempotency_key: str) -> None:
    result = _invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            booked_date,
            "--amount",
            "121.00",
            "--direction",
            "OUTGOING",
            "--description",
            f"business expense {booked_date}",
            "--classification",
            "BUSINESS",
            "--idempotency-key",
            idempotency_key,
        ],
    )
    assert result.exit_code == 0, result.output


def test_check_accepts_period_year_filter_like_status() -> None:
    """`ledger check --period --year` scopes readiness checks to that period."""

    _add_business_expense(booked_date=f"{_HORIZON}-02-10", idempotency_key="check-q1")
    _add_business_expense(booked_date=f"{_HORIZON}-05-10", idempotency_key="check-q2")

    period = Period.from_year_and_code(_HORIZON, "1T")
    filtered = _invoke(["app", "ledger", "check", "--period", "1T", "--year", str(_HORIZON)])
    filtered_json = _invoke(
        ["--format", "json", "app", "ledger", "check", "--period", "1T", "--year", str(_HORIZON)],
    )

    assert filtered.exit_code == 0, filtered.output
    assert filtered_json.exit_code == 0, filtered_json.output
    assert f"periods\t{period}" in filtered.output
    assert f"1T {_HORIZON}" not in filtered.output
    assert "checked\t1" in filtered.output
    assert "ready\tfalse" in filtered.output
    assert json.loads(filtered_json.output)["result"]["periods"] == [str(period)]

    unfiltered = _invoke(["app", "ledger", "check", "--every-period"])
    assert unfiltered.exit_code == 0, unfiltered.output
    assert "periods\t2026" in unfiltered.output
    assert "checked\t2" in unfiltered.output


def test_check_period_without_year_refuses_like_status() -> None:
    """`ledger check --period 1T` refuses with the same --year guidance."""

    result = _invoke(["app", "ledger", "check", "--period", "1T"])

    assert result.exit_code != 0, result.output
    assert "--year" in result.output


def test_check_naming_no_period_is_refused_rather_than_reading_every_row() -> None:
    """A check must name a period or ask for every period; neither is not read as the whole ledger."""

    result = _invoke(["--format", "json", "app", "ledger", "check"])

    assert result.exit_code != 0, result.output
    assert json.loads(result.output)["error"]["code"] == "REFUSED_LEDGER_SELECTION_NEEDS_PERIOD"


def test_check_naming_a_period_and_every_period_is_refused() -> None:
    """The two selections contradict each other, so neither is chosen silently."""

    result = _invoke(["app", "ledger", "check", "--every-period", "--period", "1T", "--year", str(_HORIZON)])

    assert result.exit_code != 0, result.output


def test_check_of_every_period_reports_each_year_the_ledger_holds() -> None:
    """Every period is checked one filing year at a time, over the years the rows were filed in."""

    _add_business_expense(booked_date=f"{_HORIZON - 1}-02-10", idempotency_key=f"every-{_HORIZON - 1}")
    _add_business_expense(booked_date=f"{_HORIZON}-05-10", idempotency_key=f"every-{_HORIZON}")

    result = _invoke(["--format", "json", "app", "ledger", "check", "--every-period"])

    assert result.exit_code == 0, result.output
    checked = json.loads(result.output)["result"]
    assert checked["periods"] == [str(_HORIZON - 1), str(_HORIZON)]
    assert checked["checked_transaction_count"] == 2


def test_check_help_advertises_local_only() -> None:
    """Help text must signal `local-only`."""

    result = _invoke(["app", "ledger", "check", "--help"])
    assert result.exit_code == 0, result.output
    assert any(token in result.output.lower() for token in ("local-only", "local;", "nunca", "csak helyi")), (
        result.output
    )
    assert "--period" in result.output
    assert "--year" in result.output
    assert "1T" in result.output


def test_check_refuses_foreign_bucket_id_without_unlocked_session() -> None:
    """`--bucket-id` must not bypass the active profile storage session."""

    result = _invoke(
        ["app", "ledger", "check", "--every-period", "--bucket-id", "some-other-bucket"],
    )
    assert result.exit_code != 0, result.output
    # Asserted on the stable reason token, not on the sentence. The refusal is
    # rendered in the operator's language, so matching English prose passed
    # only under an English ambient locale and said nothing about WHY the
    # command refused. ``profile_mismatch`` names this exact cause: the
    # supplied bucket is not the profile the command is admitted to, which is
    # the bypass this verb must refuse before any operation is submitted.
    assert "profile_mismatch" in result.output, result.output


def _line_value(output: str, key: str) -> str:
    """Return the value of one ``key\\tvalue`` line in CLI text output."""
    for line in output.splitlines():
        head, sep, tail = line.partition("\t")
        if sep and head.strip() == key:
            return tail.strip()
    raise AssertionError(f"no {key!r} line in CLI output:\n{output}")


def test_invoice_add_id_is_linkable(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """The documented ``invoice add`` -> ``link --invoice-id`` chain resolves.

    This was once a refusal: two invoice stores existed, ``invoice add`` wrote
    the one WITHOUT ``linked_transaction_ids``, and ``link --invoice-id``
    targeted the other, so the documented chain dead-ended on an instructive
    error. Collapsing the two stores onto the single
    ``Invoice`` aggregate is what makes the chain reachable, and this test is
    the guard against the split reappearing: an id an operator can mint must be
    an id the operator can link.
    """
    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=frozenset({INVOICE_ADD_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        added = session.invoke_password(
            "app", "ledger", "add",
            "--date", f"{_HORIZON}-03-10", "--amount", "121.00",
            "--direction", "OUTGOING", "--description", "Supplier payment B00015016",
            output_format="text",
        )  # fmt: skip
        assert added.exit_code == 0, added.output
        transaction_id = _line_value(added.output, "ID")

        invoice = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", "B00015016",
            "--counterparty-name", "Proveedor SL",
            "--invoice-number", f"{_HORIZON}-0142",
            "--invoice-date", f"{_HORIZON}-03-10",
            "--taxable-base", "100.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            "--country-code", "ES",
            output_format="text",
        )  # fmt: skip
        assert invoice.exit_code == 0, invoice.output
        invoice_add_id = _line_value(invoice.output, "invoice_id")

        linked = session.invoke_password(
            "app", "ledger", "link", transaction_id, "--invoice-id", invoice_add_id, output_format="text"
        )

        assert linked.exit_code == 0, linked.output
        assert "traceback" not in linked.output.lower(), linked.output


def test_check_reports_zero_link_inconsistencies_on_a_consistent_bucket() -> None:
    """A bucket whose invoice links agree reports the channel as empty.

    The link-integrity channel is period-independent, so it appears on the
    no-period audit branch alongside the readiness issues.
    """

    result = _invoke(["--format", "json", "app", "ledger", "check", "--every-period"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["result"]["link_inconsistencies"] == []
    assert payload["result"]["ready"] is True
    # The operator was admitted with the password for this command alone, which it says; nothing else.
    assert [notice["code"] for notice in payload["notices"]] == ["config.login.session_not_persisted"]


def test_check_reports_a_one_sided_invoice_link(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    run_cadrumo_cli: Callable[..., Result],
) -> None:
    """A half-written link is surfaced as a row, a warning notice, and ready=false.

    The link writer commits both catalogues together, so this state is no
    longer reachable through the CLI; it is reproduced here at the repository
    boundary to prove the operator can discover the drift if it ever arises
    (from an interrupted pre-atomic write, or an out-of-band edit).
    """
    from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
    from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from cadrumo.domain.transactions.models import TransactionCatalogue

    with native_invoice_runtime_session(
        tmp_path,
        invoke_cli=run_cadrumo_cli,
        operation_ids=frozenset({INVOICE_ADD_OPERATION_DEFINITION_ID}),
        authority_operation=authority_operation,
    ) as session:
        added = session.invoke_password(
            "app", "ledger", "add",
            "--date", f"{_HORIZON}-03-10", "--amount", "121.00",
            "--direction", "OUTGOING", "--description", "Supplier payment B00015016",
            "--idempotency-key", "check-link-drift",
            output_format="text",
        )  # fmt: skip
        assert added.exit_code == 0, added.output
        transaction_id = _line_value(added.output, "ID")

        created = session.invoke_password(
            "app", "ledger", "invoice", "add",
            "--kind", "received",
            "--counterparty-nif", "B00015016",
            "--counterparty-name", "Proveedor SL",
            "--invoice-number", f"{_HORIZON}-0143",
            "--invoice-date", f"{_HORIZON}-03-10",
            "--country-code", "ES",
            "--taxable-base", "100.00", "--iva-rate", "21", "--iva-category", "domestic_general",
            output_format="text",
        )  # fmt: skip
        assert created.exit_code == 0, created.output
        invoice_id = _line_value(created.output, "invoice_id")

        linked = session.invoke_password(
            "app", "ledger", "link", transaction_id, "--invoice-id", invoice_id, output_format="text"
        )
        assert linked.exit_code == 0, linked.output

        # Drop the transaction side of the link, leaving the invoice citing it.
        bucket_id = str(session.profile_id)
        with password_profile_session(session.profile_id, authority_operation):
            transactions_repo = TransactionCatalogueRepository(bucket_id=bucket_id)
            catalogue = every_transaction(transactions_repo, operation=authority_operation)
            linked_transaction = catalogue.get(transaction_id)
            assert linked_transaction is not None
            unlinked = linked_transaction.model_copy(update={"invoice_id": None})
            transactions_repo.save(
                TransactionCatalogue.from_transactions([unlinked], authority=authority_operation),
                operation=authority_operation,
            )
            invoice = (
                InvoiceCatalogueRepository(bucket_id=bucket_id).load(operation=authority_operation).get(invoice_id)
            )
            assert invoice is not None
            assert invoice.linked_transaction_ids == (transaction_id,)

        result = session.invoke_password("app", "ledger", "check", "--every-period", output_format="json")

        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        rows = payload["result"]["link_inconsistencies"]
        assert rows == [
            {"invoice_id": invoice_id, "transaction_id": transaction_id, "direction": "invoice-only"},
        ]
        assert payload["result"]["ready"] is False
        codes = [notice["code"] for notice in payload["notices"]]
    assert "ledger.check.link_inconsistency" in codes
    notice = next(item for item in payload["notices"] if item["code"] == "ledger.check.link_inconsistency")
    assert notice["severity"] == "warning"
    assert notice["action"] == {
        "action": {
            "action_id": "operator.ledger.link",
            "target_command_key": "ledger.link",
            # The resolved path a consumer invokes the action by. Carried
            # because a second frontend reading this notice needs to know how
            # to run the remedy, not merely that one exists.
            "cli_path": ["app", "ledger", "link"],
        },
        "argument_bindings": [
            {
                "argument_name": "invoice_id",
                "status": "resolved",
                "value": invoice_id,
                "source": "operator_action.verdict_context",
                "source_key": "invoice_id",
                "source_evidence_id": None,
            },
            {
                "argument_name": "transaction_id",
                "status": "resolved",
                "value": transaction_id,
                "source": "operator_action.verdict_context",
                "source_key": "transaction_id",
                "source_evidence_id": None,
            },
        ],
    }
    assert "suggestion" not in notice
    assert notice["context"] == {"link_inconsistency_count": "1"}
