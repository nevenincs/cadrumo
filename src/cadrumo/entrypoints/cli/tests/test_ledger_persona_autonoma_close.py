"""Persona testimonial: an autónoma closes their first quarter.

This testimonial follows a freelance software consultant (an autónoma) on
estimación directa simplificada filing IVA on the general regime. This suite
drives the real ``aeat app ledger`` CLI end-to-end through their *first*
quarterly close: import their four bank exports, narrow the review to 1T (Q1)
2025, classify the quarter's business income and expenses against the
ground-truth oracle, then run the readiness gates
(``preflight``/``check``/``status``) and ``export`` the result.

Unlike :mod:`test_ledger_corpus_journeys`, which exercises each verb in
isolation, this is a single linear journey: the assertions track what an operator
would actually observe at each step, and the docstrings/comments capture the
operator-experience findings (the testimonial) inline.

Harness is shared with the corpus-journey suite: an isolated profile backend via
``override_settings`` + ``isolated_profile_storage_root`` +
``open_test_profile_session`` + ``register_minimal_profile``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from click.testing import Result

from ....tests.inventory import FIXTURES_DIR
from ...tests.ledger_corpus_support import load_corpus_oracle_rules, match_corpus_rule
from .cli_fixture_worlds import invoke_joined_cli as invoke_cached_cli
from .ledger_cli import list_ledger_rows_via_cli
from .profile_world_fixtures import recorded_fx_isolated_backend

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]
__all__ = ["recorded_fx_isolated_backend"]

_CORPUS = FIXTURES_DIR / "financial" / "ledger-corpus"
_FILES = (
    "bbva-business-eur.csv",
    "caixabank-personal.csv",
    "revolut-multi.csv",
    "n26-savings.csv",
)


def _invoke(args: Sequence[str]) -> Result:
    return invoke_cached_cli(args)


def _import_corpus() -> None:
    for name in _FILES:
        result = _invoke(["app", "ledger", "import", "--file", str(_CORPUS / name), "--provider", "csv"])
        assert result.exit_code == 0, f"{name}: {result.output}"


def _row_year(row: dict[str, object]) -> int:
    date_val = row.get("date")
    assert isinstance(date_val, str), row
    return int(date_val[:4])


def _is_first_quarter(row: dict[str, object], exercise: int) -> bool:
    """Only the exercise's January-March rows are wanted for the 1T close."""
    date_val = row.get("date")
    date = str(date_val) if date_val is not None else ""
    return any(date.startswith(f"{exercise}-{month:02d}") for month in (1, 2, 3))


def _quarter_classification_lines(q1_rows, rules):
    classify_lines = ["transaction_id,classification,category_id"]
    expected: dict[str, str] = {}
    for row in q1_rows:
        desc = row.get("description")
        tx_id = row.get("transaction_id")
        assert isinstance(desc, str)
        assert isinstance(tx_id, str)
        rule = match_corpus_rule(desc, rules)
        if rule is None:
            continue
        if rule.get("classification") == "MIXED":
            continue
        if rule.get("base_mode") == "gated":
            continue
        category = rule.get("category_id") or ""
        classification_val = rule.get("classification")
        assert isinstance(classification_val, str)
        classify_lines.append(f"{tx_id},{classification_val},{category}")
        expected[tx_id] = classification_val

    assert len(expected) >= 10, f"the quarter should carry a meaningful classify workload, got {len(expected)}"
    return classify_lines, expected


def _assert_bulk_classification_stuck(bulk_result, expected):
    assert bulk_result["applied"] == len(expected), bulk_result

    # Verify the classifications actually stuck (re-list to confirm).
    by_id = {r.get("transaction_id"): r for r in list_ledger_rows_via_cli() if isinstance(r.get("transaction_id"), str)}
    for tx_id, classification in expected.items():
        assert by_id.get(tx_id, {}).get("business_classification") == classification, tx_id


def _classify_mixed_home_office_internet(q1_rows):
    internet = None
    for r in q1_rows:
        desc_val = r.get("description")
        if isinstance(desc_val, str) and "Factura internet fibra oficina" in desc_val:
            internet = r
            break
    if internet is not None:
        tx_id_val = internet.get("transaction_id")
        if isinstance(tx_id_val, str):
            mixed = _invoke(
                [
                    "app",
                    "ledger",
                    "classify",
                    tx_id_val,
                    "--classification",
                    "MIXED",
                    "--business-pct",
                    "0.30",
                    "--category-id",
                    "suministros_home_office_internet",
                ],
            )
            assert mixed.exit_code == 0, mixed.output


def _run_readiness_gates(exercise):
    preflight = _invoke(
        ["--format", "json", "app", "ledger", "preflight", "--period", "1T", "--year", str(exercise)],
    )
    assert preflight.exit_code == 0, preflight.output
    pf = json.loads(preflight.output)["result"]
    # The report carries a checked count, an issue list, and a ready flag.
    assert "issues" in pf and "ready" in pf, pf
    # TESTIMONIAL: with a quarter full of still-unprocessed personal/transfer
    # rows, preflight is expected to surface readiness gaps; the value is the
    # explicit, per-transaction issue list (reason + detail), not a bare bool.

    # `check` audits anomalies across every period the ledger touches.
    check = _invoke(["--format", "json", "app", "ledger", "check", "--every-period"])
    assert check.exit_code == 0, check.output
    chk = json.loads(check.output)["result"]
    assert "issues" in chk, chk

    # `status` is the at-a-glance summary for the quarter.
    status = _invoke(["app", "ledger", "status", "--period", "1T", "--year", str(exercise)])
    assert status.exit_code == 0, status.output


def _export_and_assert_quarter(tmp_path, exercise):
    out_csv = tmp_path / f"autonoma-1t-{exercise}.csv"
    exported = _invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "export",
            "--every-period",
            "--output",
            str(out_csv),
            "--export-format",
            "csv",
        ],
    )
    assert exported.exit_code == 0, exported.output
    assert out_csv.exists() and out_csv.stat().st_size > 0
    export_result = json.loads(exported.output)["result"]
    # The export envelope carries a row count and a sha256 — good for an
    # operator who wants a verifiable hand-off artefact.
    assert export_result.get("row_count", export_result.get("rows", 0)) > 0, export_result


def test_autonoma_closes_the_first_quarter_end_to_end(tmp_path: Path) -> None:
    """The full first quarterly close as an operator would run it."""
    rules = load_corpus_oracle_rules()

    # --- Import every bank export -----------------------------------------
    # One CSV is downloaded from each of four banks, imported in turn.
    # TESTIMONIAL: there is no "import all CSVs in a folder" affordance;
    # the operator must invoke the verb once per file and remember the --provider flag.
    _import_corpus()
    all_rows = list_ledger_rows_via_cli()
    assert len(all_rows) >= 500, f"expected full corpus imported, got {len(all_rows)}"
    # The corpus opens on the exercise whose first quarter the autonoma closes.
    exercise = min(_row_year(row) for row in all_rows)

    # --- Narrow to the quarter --------------------------------------------
    # The documented filter is tried first: review --filter period=1T --filter year=2025.
    by_period = _invoke(["app", "ledger", "review", "--filter", "period=1T", "--filter", f"year={exercise}"])
    assert by_period.exit_code == 0, by_period.output
    # TESTIMONIAL: `review` renders a human table but does not emit a JSON row
    # list the operator can drive programmatically; to actually *act* on the
    # quarter the fallback is `list` + a client-side date filter on the `date` field.
    q1_rows = [r for r in all_rows if _is_first_quarter(r, exercise)]
    assert q1_rows, f"corpus must carry 1T-{exercise} activity for the close"

    # Every freshly-imported row is unprocessed; there is real work to do.
    assert all(r.get("business_classification") == "NOT_YET_PROCESSED" for r in q1_rows)

    # --- Classify the quarter's business income + expenses ----------------
    # A classify CSV is built resolving each Q1 row against the oracle,
    # restricted to non-MIXED, non-gated rows (MIXED needs --business-pct, which
    # --file does not carry; gated/personal rows are left out of scope).
    classify_lines, expected = _quarter_classification_lines(q1_rows, rules)
    classify_csv = tmp_path / "autonoma-1t-classifications.csv"
    classify_csv.write_text("\n".join(classify_lines) + "\n", encoding="utf-8")

    bulk = _invoke(["--format", "json", "app", "ledger", "classify", "--file", str(classify_csv)])
    assert bulk.exit_code == 0, bulk.output
    bulk_result = json.loads(bulk.output)["result"]
    # TESTIMONIAL: bulk classify reports total/applied/skipped/failures — a
    # clear summary. It is also the known-slow path (per-row re-persist), which
    # an operator would feel on a real quarter of dozens of rows.
    _assert_bulk_classification_stuck(bulk_result, expected)
    # --- Classify one MIXED home-office expense the long way ---------------
    # `--file` can't carry the business proportion, so mixed-use rows are
    # classified one at a time with --business-pct, picking the Q1 fibra
    # internet line (oracle business_pct 0.30).
    _classify_mixed_home_office_internet(q1_rows)
    # --- Readiness gates --------------------------------------------------
    # Preflight runs for the quarter to see what's still missing.
    _run_readiness_gates(exercise)
    # --- Export the quarter -----------------------------------------------
    # The whole ledger exports. TESTIMONIAL: `export` has no --period flag,
    # so the operator cannot export *just* the quarter; the export is the
    # entire bucket and its reader must filter downstream.
    _export_and_assert_quarter(tmp_path, exercise)
