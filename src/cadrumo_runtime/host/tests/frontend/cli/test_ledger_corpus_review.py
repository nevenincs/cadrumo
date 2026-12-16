from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from click.testing import Result

from cadrumo.adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.ledger.actions_import import (
    persist_prepared_ledger_source_import,
    prepare_ledger_source_import,
)
from cadrumo.application.ledger.models import LedgerSourceImportCommand
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation, resolve_login_target
from cadrumo.core.config import override_settings
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_import_ports, compose_ledger_read_ports
from cadrumo.tests.inventory import FIXTURES_DIR

from ...native_commands.runtime_profile_cli_fixture import NativeCliProfileFixture, native_cli_profile_scope
from ...native_profile_facts import native_general_iva_facts
from .cli_runner import invoke_cached_cli

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
]

_CORPUS = FIXTURES_DIR / "financial" / "ledger-corpus"
_CORPUS_FILES = (
    "bbva-business-eur.csv",
    "caixabank-personal.csv",
    "revolut-multi.csv",
    "n26-savings.csv",
)
_PROFILE_FACTS = {
    **native_general_iva_facts(),
    "identity.name": "Ledger",
    "identity.surnames": "Corpus Reviewer",
    "activities.description": "design",
    "censo.activity_start_date": "2025-01-01",
}


@pytest.fixture(scope="module")
def _corpus_profile(tmp_path_factory: pytest.TempPathFactory) -> Iterator[NativeCliProfileFixture]:
    """Seed recorded-rate imports, then review the encrypted profile through its real CLI worker."""
    with native_cli_profile_scope(tmp_path_factory.mktemp("ledger-corpus-review")) as profile:
        profile.register(label="native-ledger-corpus-review", facts=_PROFILE_FACTS)
        assert profile.label is not None
        try:
            with bundled_indexed_authority().operation() as operation:
                authenticate_profile_for_invocation(
                    name=profile.label,
                    passphrase_callback=lambda: profile.passphrase,
                    profile_decode_context=operation.profile_decode_context(),
                )
                bucket_id = resolve_login_target(profile.label).bucket_id
                repositories = compose_ledger_read_ports(bucket_id=bucket_id, operation=operation)
                normalizer = CurrencyNormalizationService(rate_provider=recorded_ecb_rate_provider())
                for name in _CORPUS_FILES:
                    prepared = prepare_ledger_source_import(
                        LedgerSourceImportCommand(bucket_id=bucket_id, path=_CORPUS / name, provider="csv"),
                        ports=compose_ledger_import_ports(),
                        operation=operation,
                    )
                    result = persist_prepared_ledger_source_import(
                        prepared,
                        transaction_repository=repositories.transaction_repository,
                        bucket_event_repository=repositories.bucket_event_repository,
                        currency_normalizer=normalizer,
                        operation=operation,
                    )
                    assert result.imported > 0, name
        finally:
            close_active_bucket_session()
        yield profile


def _invoke(profile: NativeCliProfileFixture, args: list[str]) -> Result:
    """Invoke one command against the registered profile with human custody."""
    assert profile.label is not None
    close_active_bucket_session()
    with override_settings(cadrumo_cli_reveal_identifiers=True):
        result = invoke_cached_cli(
            ["--profile", profile.label, "--profile-secrets-stdin", *args],
            input=json.dumps({"profile_passphrase": profile.passphrase}),
        )
    assert profile.passphrase not in result.output
    return result


def _list_payload(profile: NativeCliProfileFixture, *args: str) -> dict[str, Any]:
    listed = _invoke(profile, ["--format", "json", "app", "ledger", "list", *args])
    assert listed.exit_code == 0, listed.output
    payload = json.loads(listed.output)
    return payload.get("result", payload)


def _list_rows(profile: NativeCliProfileFixture) -> list[dict[str, Any]]:
    return _list_payload(profile, "--all")["items"]


def _find(rows: list[dict[str, Any]], needle: str) -> dict[str, Any]:
    return next(row for row in rows if needle in row["description"])


def _first_exercise(profile: NativeCliProfileFixture) -> str:
    """Return the filing year of the corpus's earliest row; a review reads one period's rows."""
    return min(str(row["date"]) for row in _list_rows(profile))[:4]


def _set_group(profile: NativeCliProfileFixture, transaction_id: str, label: str) -> None:
    result = _invoke(profile, ["app", "ledger", "update", transaction_id, "--group", label])
    assert result.exit_code == 0, result.output


def test_review_renders_corpus(_corpus_profile: NativeCliProfileFixture) -> None:
    exercise = _first_exercise(_corpus_profile)
    result = _invoke(
        _corpus_profile, ["app", "ledger", "review", "--filter", "period=0A", "--filter", f"year={exercise}"]
    )
    assert result.exit_code == 0, result.output


def test_operator_can_filter_income_vs_expense(_corpus_profile: NativeCliProfileFixture) -> None:
    rows = _list_rows(_corpus_profile)
    incoming = [row for row in rows if row.get("direction") == "INCOMING"]
    outgoing = [row for row in rows if row.get("direction") == "OUTGOING"]
    assert incoming and outgoing, (len(incoming), len(outgoing))
    assert all(row.get("business_classification") == "NOT_YET_PROCESSED" for row in rows)
    transfer_candidates = [
        row
        for row in rows
        if any(token in row["description"] for token in ("Transferencia", "Traspaso", "Top-Up", "Exchange"))
    ]
    assert transfer_candidates, "corpus must carry transfer candidates to reclassify"


def test_status_reports_active_ledger(_corpus_profile: NativeCliProfileFixture) -> None:
    result = _invoke(_corpus_profile, ["app", "ledger", "status"])
    assert result.exit_code == 0, result.output


def test_review_filter_by_period_and_status(_corpus_profile: NativeCliProfileFixture) -> None:
    by_period = _invoke(
        _corpus_profile,
        ["app", "ledger", "review", "--filter", "period=1T", "--filter", "year=2025"],
    )
    assert by_period.exit_code == 0, by_period.output
    exercise = _first_exercise(_corpus_profile)
    by_status = _invoke(
        _corpus_profile,
        [
            "app",
            "ledger",
            "review",
            "--filter",
            "status=pending",
            "--filter",
            "period=0A",
            "--filter",
            f"year={exercise}",
        ],
    )
    assert by_status.exit_code == 0, by_status.output


def test_preflight_and_check_surface_missing_facts(_corpus_profile: NativeCliProfileFixture) -> None:
    preflight = _invoke(_corpus_profile, ["app", "ledger", "preflight", "--period", "1T", "--year", "2025"])
    assert preflight.exit_code == 0, preflight.output
    check = _invoke(_corpus_profile, ["app", "ledger", "check", "--every-period"])
    assert check.exit_code == 0, check.output


def test_list_pages_join_into_the_whole_listing(_corpus_profile: NativeCliProfileFixture) -> None:
    full = _list_payload(_corpus_profile, "--all")
    total = full["total"]
    assert total > 25, "the fixture should carry enough rows to page"
    assert full["next_cursor"] is None
    assert len(full["items"]) == total

    default = _list_payload(_corpus_profile)
    assert default["total"] == total
    assert default["items"] == full["items"][:50]
    assert (default["next_cursor"] is None) == (total <= 50)

    page = _list_payload(_corpus_profile, "--limit", "10")
    assert page["total"] == total
    assert page["items"] == full["items"][:10]

    nxt = _list_payload(_corpus_profile, "--limit", "10", "--cursor", page["next_cursor"])
    assert nxt["items"] == full["items"][10:20]

    seen: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        win = _list_payload(_corpus_profile, "--limit", "25", *(() if cursor is None else ("--cursor", cursor)))
        seen.extend(win["items"])
        following = win["next_cursor"]
        if following is None:
            break
        assert isinstance(following, str)
        cursor = following
        assert len(win["items"]) == 25
    assert seen == full["items"]


def test_a_page_with_rows_after_it_names_its_cursor(_corpus_profile: NativeCliProfileFixture) -> None:
    cursor = _list_payload(_corpus_profile, "--limit", "5")["next_cursor"]
    listed = _invoke(_corpus_profile, ["app", "ledger", "list", "--limit", "5"])
    assert listed.exit_code == 0, listed.output
    assert f"--cursor {cursor}" in listed.output


def test_group_label_assign_filter_and_grouped_display(_corpus_profile: NativeCliProfileFixture) -> None:
    rows = _list_rows(_corpus_profile)
    a = _find(rows, "Material oficina Papeleria Gomez")
    b = _find(rows, "Comida de trabajo Restaurante El Olivo")
    _set_group(_corpus_profile, a["transaction_id"], "Proyecto Acme")
    _set_group(_corpus_profile, b["transaction_id"], "Proyecto Acme")

    filtered = _list_payload(_corpus_profile, "--group", "Proyecto Acme")
    ids = {row["transaction_id"] for row in filtered["items"]}
    assert ids == {a["transaction_id"], b["transaction_id"]}
    assert all(row["group_label"] == "Proyecto Acme" for row in filtered["items"])

    labels = {row["group_label"] for row in _list_rows(_corpus_profile)}
    assert "Proyecto Acme" in labels and None in labels

    # A grouped listing reads a period's rows: the exercise both grouped rows were filed in.
    exercise = str(a["date"])[:4]
    assert str(b["date"])[:4] == exercise
    grouped = _invoke(
        _corpus_profile,
        ["app", "ledger", "list", "--by-group", "--filter", "period=0A", "--filter", f"year={exercise}"],
    )
    assert grouped.exit_code == 0, grouped.output
    assert "# Proyecto Acme" in grouped.output


def test_unrelated_update_preserves_group_label(_corpus_profile: NativeCliProfileFixture) -> None:
    rows = _list_rows(_corpus_profile)
    row = _find(rows, "Material oficina Papeleria Gomez")
    _set_group(_corpus_profile, row["transaction_id"], "Q1 viajes")

    res = _invoke(
        _corpus_profile,
        ["app", "ledger", "update", row["transaction_id"], "--notes", "revisado"],
    )
    assert res.exit_code == 0, res.output
    after = {listed["transaction_id"]: listed for listed in _list_rows(_corpus_profile)}[row["transaction_id"]]
    assert after["group_label"] == "Q1 viajes"

    cleared = _invoke(_corpus_profile, ["app", "ledger", "update", row["transaction_id"], "--group", ""])
    assert cleared.exit_code == 0, cleared.output
    final = {listed["transaction_id"]: listed for listed in _list_rows(_corpus_profile)}[row["transaction_id"]]
    assert final["group_label"] is None
