"""Real-CLI tests: ledger verb validation-error paths (contract).

Each verb that wraps command construction in a try/except ValidationError
must surface the pydantic field message through ``ledger_validation_bad``
rather than letting the generic boundary swallow it as an opaque
"config repair" hint.  One test per verb; each drives a combination of
flags that trips a model_validator rule and asserts the field name or
message fragment appears in stderr/output.

Verbs covered: add, update, allocate, split, classify.
ledger_list and ledger_view do not construct pydantic models from operator
flags and therefore have no ValidationError path to exercise here.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import set_active_test_profile_facts
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.domain.transactions.gross_validation import (
    GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY,
    GROSS_RECARGO_NOT_RECORDED_LOCALE_KEY,
    GROSS_WITHHOLDING_ABOVE_SUPPORTED_RATE_LOCALE_KEY,
)
from cadrumo.domain.user_profile.values import UserProfileFact

from .ledger_validation_support import (
    PROFILE_LABEL,
    add_eligible_mixed_expense,
    assert_pipeline_managed_state_refusal,
    declare_general_regime_iva_profile,
    flatten_box,
    import_validation_transaction,
    invoke,
)
from .runtime_profile_backend import runtime_seeded_profile_backend_fixture

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _assert_negative_amount_refusal(result: Result) -> None:
    assert result.exit_code != 0, result.output
    combined = result.output or ""
    assert "non-negative magnitude" in combined, combined
    assert "--direction" in combined, combined


#: The world every case here starts from, seeded once and copied per test.
#:
#: Publishing a capsule costs ~2.2s, and this file wanted the identical
#: starting world 22 times: a registered general-regime filer with nothing in
#: its ledger. Seeding once and handing each test a filesystem copy keeps the
#: isolation exactly as it was -- every test still gets its own storage root,
#: and the cases that import or add rows cannot reach each other.
_seeded_bucket_origin, open_bucket_session = runtime_seeded_profile_backend_fixture(
    seed=lambda *, invoke_cli: declare_general_regime_iva_profile(),
    label=PROFILE_LABEL,
    settings_overrides={"cadrumo_output_language": "en"},
    name="open_bucket_session",
    origin_name="_seeded_bucket_origin",
)

__all__ = ["_seeded_bucket_origin", "open_bucket_session"]

# ---------------------------------------------------------------------------
# contract.1  ledger add — business_pct set without MIXED classification
# ---------------------------------------------------------------------------


def test_ledger_add_rejects_business_pct_on_non_mixed_classification(tmp_path: Path) -> None:
    """``ledger add`` must surface the field validator message when
    ``--business-pct`` is supplied alongside a non-MIXED classification.

    The ``ManualLedgerTransactionCommand._validate_business_percentage``
    validator raises "business_pct must be None unless classification is
    MIXED".  ``ledger_validation_bad`` must route this through the CLI
    refusal rather than letting it bubble to the generic boundary."""

    result = invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "50.00",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
            "--classification",
            "BUSINESS",
            "--business-pct",
            "0.75",
        ],
    )

    # CLI boundary converts the ValidationError; exit code must not be 0.
    assert result.exit_code != 0, result.output
    combined = result.output or ""
    assert "business_pct" in combined or "MIXED" in combined, combined


def test_ledger_add_rejects_negative_amount_with_instructive_error(tmp_path: Path) -> None:
    """``ledger add --amount=-49.99`` is refused with an instructive, localised error.

    Flow is carried by ``--direction``, not by the sign of the amount. The CLI
    boundary refuses a negative magnitude and the error names the accepted form
    (a non-negative amount plus ``--direction``), per the
    ``aeat-architecture-boundaries`` instructive-refusal rule — never a bare
    "value invalid".
    """
    result = invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "-49.99",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
        ],
    )
    # Instructive: names the accepted non-negative form and the --direction axis.
    _assert_negative_amount_refusal(result)


def test_ledger_add_gross_mismatch_surfaces_clean_refusal_not_pydantic_repr(
    tmp_path: Path,
) -> None:
    """``ledger add`` with ``taxable_base + iva_amount != amount`` surfaces a
    one-line typed refusal — never the raw ``RawTransaction(...)`` pydantic repr.

    The gross-invariant validator
    (``Transaction._enforce_gross_equals_base_plus_iva_plus_recargo``)
    fires inside ``create_manual_transaction``, *after* the
    ``ManualLedgerTransactionCommand`` construction. Before the fix the leaked
    ``pydantic.ValidationError`` reached the generic CLI boundary, dumping the
    whole ``RawTransaction(...)`` repr (~30 lines). The CLI handler must catch it
    and route the human-readable validator message through ``ledger_validation_bad``.
    """
    result = invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "121.00",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
            "--classification",
            "BUSINESS",
            "--category-id",
            "material_oficina",
            "--taxable-base",
            "100.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "50.00",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    # A payment above its substrate is one a net-paid pair could settle, so the
    # refusal is said from the catalogue and names the fields that would settle it.
    flat = flatten_box(combined)
    said = tr(GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY, locale="en", reconstituted="150.00", expected="121.00")
    assert said in flat, combined
    assert all(token in flat for token in ("category_id", "irpf_category", "ledger.invoice.add", "ledger.link")), (
        combined
    )
    # ... and the raw pydantic model repr is NOT dumped to the operator.
    assert "RawTransaction(" not in combined, combined
    assert "RawProvenance(" not in combined, combined
    assert "mappingproxy(" not in combined, combined


def test_ledger_add_gross_mismatch_above_substrate_hints_recargo_amount(
    tmp_path: Path,
) -> None:
    """A cash movement above the declared base+IVA substrate, with no recargo
    recorded, must name ``recargo_amount`` rather than a bare arithmetic
    mismatch.

    The gross refusal names the one field that would legitimately explain this
    direction of the gap: a supply to or from a comerciante minorista under
    recargo de equivalencia (LIVA art. 161) charges the surcharge on top of the
    cuota, so the cash the operator recorded can legitimately exceed base+IVA alone.
    """
    result = invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "150.00",
            "--direction",
            "OUTGOING",
            "--description",
            "supplier purchase",
            "--classification",
            "BUSINESS",
            "--category-id",
            "material_oficina",
            "--taxable-base",
            "100.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "21.00",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    flat = flatten_box(combined)
    said = tr(GROSS_DOES_NOT_RECONSTITUTE_LOCALE_KEY, locale="en", reconstituted="121.00", expected="150.00")
    assert said in flat, combined
    assert tr(GROSS_RECARGO_NOT_RECORDED_LOCALE_KEY, locale="en", recargo_amount_field="recargo_amount") in flat, (
        combined
    )


def test_ledger_classify_persists_professional_income_net_of_irpf_withholding(
    tmp_path: Path,
) -> None:
    """A net bank receipt can still carry the invoice base and IVA facts.

    Persona repro: professional invoice 2000 + 420 IVA, 300 IRPF withheld,
    bank receipt 2120. The operator first records the bank movement and then
    classifies it with the invoice substrate. The production CLI path must
    persist those facts so Modelo 303 and Renta aggregation can read them.
    """
    added = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2025-07-15",
            "--amount",
            "2120.00",
            "--direction",
            "INCOMING",
            "--description",
            "Factura profesional neta de retencion",
        ],
    )
    assert added.exit_code == 0, added.output
    transaction_id = json.loads(added.output)["result"]["transaction_id"]

    classified = invoke(
        [
            "app",
            "ledger",
            "classify",
            transaction_id,
            "--classification",
            "BUSINESS",
            "--taxable-base",
            "2000.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "420.00",
            "--irpf-category",
            "actividad_economica",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert classified.exit_code == 0, classified.output

    viewed = invoke(["--format", "json", "app", "ledger", "view", transaction_id])
    assert viewed.exit_code == 0, viewed.output
    transaction = json.loads(viewed.output)["result"]["transaction"]

    assert transaction["amount"] == "2120"
    assert transaction["taxable_base"] == "2000"
    assert transaction["iva_amount"] == "420"
    assert transaction["iva_rate"] == "0.21"
    assert transaction["irpf_category"] == "actividad_economica"


def test_ledger_classify_refuses_activity_income_when_base_cash_would_be_iva_sized_withholding(
    tmp_path: Path,
) -> None:
    """A base-only professional cash receipt must not persist as IVA-sized retencion."""
    added = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2025-07-15",
            "--amount",
            "2000.00",
            "--direction",
            "INCOMING",
            "--description",
            "Factura profesional introducida por base",
        ],
    )
    assert added.exit_code == 0, added.output
    transaction_id = json.loads(added.output)["result"]["transaction_id"]

    classified = invoke(
        [
            "app",
            "ledger",
            "classify",
            transaction_id,
            "--classification",
            "BUSINESS",
            "--taxable-base",
            "2000.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "420.00",
            "--irpf-category",
            "actividad_economica",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en", "COLUMNS": "120"},
    )

    assert classified.exit_code != 0
    flat = flatten_box(classified.output)
    gap_said = tr(
        GROSS_WITHHOLDING_ABOVE_SUPPORTED_RATE_LOCALE_KEY,
        locale="en",
        inferred_withholding="420.00",
        maximum_withholding="\x00",
    ).split("\x00")[0]
    assert gap_said in flat, classified.output


def test_ledger_classify_persists_professional_service_paid_net_of_irpf_withholding(
    tmp_path: Path,
) -> None:
    """A professional-service bank payment can keep supplier invoice facts.

    Javier repro: 1000.00 + 210.00 IVA - 150.00 IRPF withholding = 1060.00
    paid. The CLI path must not rewrite cash to 1210.00 and must persist the
    category axes that explain the net payment.
    """
    added = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2025-07-15",
            "--amount",
            "1060.00",
            "--direction",
            "OUTGOING",
            "--description",
            "Factura asesoria fiscal neta de retencion",
        ],
    )
    assert added.exit_code == 0, added.output
    transaction_id = json.loads(added.output)["result"]["transaction_id"]

    classified = invoke(
        [
            "app",
            "ledger",
            "classify",
            transaction_id,
            "--classification",
            "BUSINESS",
            "--category-id",
            "asesoria_fiscal",
            "--taxable-base",
            "1000.00",
            "--iva-rate",
            "0.21",
            "--iva-amount",
            "210.00",
            "--iva-category",
            "domestic_general",
            "--irpf-category",
            "actividad_economica",
            "--actor",
            "Javier",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert classified.exit_code == 0, classified.output

    viewed = invoke(["--format", "json", "app", "ledger", "view", transaction_id])
    assert viewed.exit_code == 0, viewed.output
    transaction = json.loads(viewed.output)["result"]["transaction"]

    assert transaction["amount"] == "1060"
    assert transaction["direction"] == "OUTGOING"
    assert transaction["category_id"] == "asesoria_fiscal"
    assert transaction["taxable_base"] == "1000"
    assert transaction["iva_amount"] == "210"
    assert transaction["iva_rate"] == "0.21"
    assert transaction["iva_category"] == "domestic_general"
    assert transaction["irpf_category"] == "actividad_economica"


def _add_net_rent_payment() -> str:
    """Add the bank payment of a rent invoice net of its withholding and return its transaction id."""
    added = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2025-04-05",
            "--amount",
            "2754.00",
            "--direction",
            "OUTGOING",
            "--description",
            "Alquiler local neto de retencion",
        ],
    )
    assert added.exit_code == 0, added.output
    transaction_id = json.loads(added.output)["result"]["transaction_id"]
    assert isinstance(transaction_id, str), transaction_id
    return transaction_id


def _classify_net_rent_arguments(transaction_id: str, irpf_category: str, *tail: str) -> list[str]:
    """Classify the net rent payment as business rent with the full invoice IVA facts."""
    return [
        "app",
        "ledger",
        "classify",
        transaction_id,
        "--classification",
        "BUSINESS",
        "--category-id",
        "arrendamiento_local",
        "--taxable-base",
        "2700.00",
        "--iva-rate",
        "0.21",
        "--iva-amount",
        "567.00",
        "--iva-category",
        "domestic_general",
        "--irpf-category",
        irpf_category,
        *tail,
    ]


def test_ledger_classify_persists_rent_paid_net_of_withholding(
    tmp_path: Path,
) -> None:
    """A rent bank payment net of withholding can keep full invoice IVA facts.

    Persona repro: commercial rent 2700 + 567 IVA - 513 withholding = 2754 paid.
    The CLI path must persist the full rent invoice substrate so Modelo 303 can
    aggregate the 567 IVA soportado instead of rejecting the row at classify time.
    """
    transaction_id = _add_net_rent_payment()

    classified = invoke(
        _classify_net_rent_arguments(transaction_id, "arrendamiento_local", "--actor", "Javier"),
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert classified.exit_code == 0, classified.output

    viewed = invoke(["--format", "json", "app", "ledger", "view", transaction_id])
    assert viewed.exit_code == 0, viewed.output
    transaction = json.loads(viewed.output)["result"]["transaction"]

    assert transaction["amount"] == "2754"
    assert transaction["direction"] == "OUTGOING"
    assert transaction["category_id"] == "arrendamiento_local"
    assert transaction["taxable_base"] == "2700"
    assert transaction["iva_amount"] == "567"
    assert transaction["iva_rate"] == "0.21"
    assert transaction["iva_category"] == "domestic_general"
    assert transaction["irpf_category"] == "arrendamiento_local"


def test_ledger_classify_rent_net_withholding_refusal_names_accepted_irpf_ids(
    tmp_path: Path,
) -> None:
    """A guessed rent withholding id is refused with discoverable accepted ids."""
    transaction_id = _add_net_rent_payment()

    classified = invoke(
        _classify_net_rent_arguments(transaction_id, "rental_withholding"),
        env={"CADRUMO_OUTPUT_LANGUAGE": "en", "COLUMNS": "160"},
    )

    assert classified.exit_code != 0
    flat = " ".join(classified.output.split())
    assert "Unknown IRPF category 'rental_withholding'" in flat
    assert "arrendamiento_local" in flat
    assert "arrendamiento_vivienda_afecto" in flat


def test_ledger_add_accepts_nonnegative_amount_with_direction(tmp_path: Path) -> None:
    """``ledger add --amount=49.99 --direction OUTGOING`` is accepted."""
    result = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "49.99",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["result"]
    assert payload["transaction"]["amount"] == "49.99"
    assert payload["transaction"]["direction"] == "OUTGOING"


# ---------------------------------------------------------------------------
# contract.2  ledger update — patch with no fields (empty-patch validator)
# ---------------------------------------------------------------------------


def test_ledger_update_rejects_empty_patch(tmp_path: Path) -> None:
    """``ledger update`` called with only the positional id and no mutable options must
    surface the patch validator message "manual ledger patch must carry at
    least one field".

    The ``ManualLedgerTransactionPatch._require_change`` validator fires when
    no option besides the id is supplied.  The CLI must not crash silently."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(
        ["app", "ledger", "update", txn_id],
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    assert "at least one field" in combined or "patch" in combined, combined


def test_ledger_update_rejects_negative_amount_with_instructive_error(tmp_path: Path) -> None:
    """``ledger update --amount=-49.99`` is refused at the CLI magnitude boundary."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(
        [
            "app",
            "ledger",
            "update",
            txn_id,
            "--amount",
            "-49.99",
        ],
    )

    _assert_negative_amount_refusal(result)


def test_ledger_update_refuses_to_blank_the_description(tmp_path: Path) -> None:
    """A required fact can be replaced but not blanked; the worker's rule is what the operator reads."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(["app", "ledger", "update", txn_id, "--description", "   "])

    assert result.exit_code != 0, result.output
    assert "cannot clear description" in flatten_box(result.output or ""), result.output


# ---------------------------------------------------------------------------
# contract.3  ledger allocate — business_pct out of range for MIXED
# ---------------------------------------------------------------------------


def test_ledger_allocate_rejects_out_of_range_business_pct(tmp_path: Path) -> None:
    """``ledger allocate`` with ``--business-pct 1.5`` exceeds the 0..1 bound.

    The CLI boundary refuses the out-of-range share before the backend and
    surfaces the offending value WITH its percent context, so the operator
    is steered to the 0..1 share convention rather than seeing a bare
    'invalid'."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(
        [
            "app",
            "ledger",
            "allocate",
            txn_id,
            "--business-pct",
            "1.5",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    # The offending value and its percent translation both appear.
    assert "1.5" in combined and "150%" in combined, combined
    assert "0.5 for 50" in combined, combined


# ---------------------------------------------------------------------------
# contract.4  ledger split — blank description on a child slice
# ---------------------------------------------------------------------------


def test_ledger_split_rejects_blank_child_description(tmp_path: Path) -> None:
    """``ledger split`` with a blank ``--child-description`` must surface the
    ``SplitChildCommand`` field validator message.

    The ``SplitChildCommand._trim_description`` validator raises
    "description must not be blank".  ``ledger_validation_bad`` wraps it
    via the pydantic ``ValidationError`` caught in the split handler."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(
        [
            "app",
            "ledger",
            "split",
            txn_id,
            "--yes",
            "--child-amount",
            "-25.00",
            "--child-description",
            "   ",  # blank after strip
            "--child-amount",
            "-25.00",
            "--child-description",
            "valid slice",
        ],
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    assert "description must not be blank" in combined, combined
    assert "transaction is invalid" in combined.lower(), combined


# ---------------------------------------------------------------------------
# contract.5  ledger classify — business_pct requires MIXED (pre-pydantic guard)
# ---------------------------------------------------------------------------


def test_ledger_classify_rejects_business_pct_without_mixed_classification(
    tmp_path: Path,
) -> None:
    """``ledger classify`` refuses ``--business-pct`` when classification is
    not MIXED.

    The CLI handler applies an explicit pre-pydantic guard (lines 514-518 of
    ``_ledger.py``) that raises ``_bad(tr(...))`` before constructing the
    patch model.  The refusal must be user-facing prose, not a pydantic
    traceback, and must mention MIXED or business_pct."""

    txn_id = import_validation_transaction(tmp_path)

    result = invoke(
        [
            "app",
            "ledger",
            "classify",
            txn_id,
            "--classification",
            "BUSINESS",
            "--business-pct",
            "0.5",
        ],
    )

    assert result.exit_code != 0, result.output
    combined = result.output or ""
    # The guard surfaces a tr() refusal key; the English text contains
    # either "business_pct" or "MIXED".
    assert "business_pct" in combined or "MIXED" in combined or "mixed" in combined, combined


# ---------------------------------------------------------------------------
# contract  documented mixed-use flow reaches preflight-ready
#
# A MIXED row needs a proportionality reference (``usage_ratio_id``) to pass
# preflight; ``--business-pct`` alone leaves it un-ready with reason
# ``missing_proportionality_reference``. The documented working path is:
#   ledger ratios set <category-id> <ratio>
#   ledger allocate <tx> --business-pct <ratio> --usage-ratio-id <category-id> \
#       --category-id <category-id>
# ``--usage-ratio-id`` lives on ``allocate`` (and ``add``), not on ``classify``,
# and its value is the spending-category id.
# ---------------------------------------------------------------------------


def test_usage_ratio_help_points_to_configured_ratio_commands(tmp_path: Path) -> None:
    """`--usage-ratio-id` help explains the configured-ratio discovery path.

    The help value carries the relationship between the option, configured
    ratios, and eligible categories.  The live discovery verbs own their
    command paths, so the localized option text does not duplicate them.
    """

    for args in (
        ["--language", "en", "app", "ledger", "add", "--help"],
        ["--language", "en", "app", "ledger", "allocate", "--help"],
    ):
        # The language is chosen through the CLI's own flag: an environment
        # value is ignored while an in-process settings override is active,
        # so it depended on what earlier tests in the worker had resolved.
        result = invoke(args, env={"COLUMNS": "260"})

        assert result.exit_code == 0, result.output
        flat = flatten_box(result.output or "")
        assert "--usage-ratio-id" in flat, result.output
        assert "category-id" in flat, result.output
        assert "configured ratios" in flat, result.output
        assert "eligible categories" in flat, result.output
        normalised = flat.casefold()
        assert any(
            phrase.casefold() in normalised
            for phrase in ("Not arbitrary prose", "No es texto libre", "No és text lliure", "Nem tetszőleges szöveg")
        ), result.output

    listed = invoke(
        ["app", "ledger", "ratios", "list"],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert listed.exit_code == 0, listed.output
    assert "count" in listed.output, listed.output

    eligible = invoke(
        ["app", "ledger", "ratios", "eligible"],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert eligible.exit_code == 0, eligible.output
    assert "telefonia_" in eligible.output or "vehiculo_" in eligible.output, eligible.output


def test_business_pct_help_is_mixed_only_across_public_verbs(tmp_path: Path) -> None:
    """`--business-pct` help tells operators to omit it for fully BUSINESS rows."""

    for args in (
        ["app", "ledger", "add", "--help"],
        ["app", "ledger", "classify", "--help"],
        ["app", "ledger", "allocate", "--help"],
    ):
        result = invoke(args, env={"CADRUMO_OUTPUT_LANGUAGE": "en", "COLUMNS": "260"})

        assert result.exit_code == 0, result.output
        flat = flatten_box(result.output or "")
        assert "--business-pct" in flat, result.output
        assert "MIXED" in flat, result.output
        assert "BUSINESS" in flat, result.output
        assert any(
            phrase in flat
            for phrase in ("fully BUSINESS", "totalmente BUSINESS", "totalment BUSINESS", "Teljesen BUSINESS")
        ), result.output


def test_mixed_row_with_business_pct_alone_is_not_preflight_ready(tmp_path: Path) -> None:
    """A MIXED row classified with ``--business-pct`` alone fails preflight.

    Preflight reports ``missing_proportionality_reference`` because the row has
    no ``usage_ratio_id``, in words that ask for a usage proportion. This pins
    the design the doc must describe: a bare percentage is not enough for a
    MIXED row to be ready.
    """
    txn_id = add_eligible_mixed_expense()

    classified = invoke(
        [
            "app",
            "ledger",
            "classify",
            txn_id,
            "--classification",
            "MIXED",
            "--business-pct",
            "0.5",
            "--category-id",
            "telefonia_movil",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert classified.exit_code == 0, classified.output

    preflight = invoke(
        ["app", "ledger", "preflight", "--year", "2026", "--period", "1T"],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert preflight.exit_code == 0, preflight.output
    assert "ready\tfalse" in preflight.output, preflight.output
    assert "missing_proportionality_reference" in preflight.output, preflight.output
    # The issue is told in the person's words, naming no command or flag.
    words = tr("application.ledger.preflight_detail.missing_proportionality_reference", locale=OutputLanguage.EN)
    assert words in preflight.output, preflight.output
    assert "--usage-ratio-id" not in preflight.output, preflight.output


def test_documented_mixed_use_flow_leaves_only_the_invoice_owed(tmp_path: Path) -> None:
    """The documented ratios-set + allocate flow settles a MIXED row's classification.

    Mirrors the corrected ``docs/how-to/classify-transactions.md`` mixed-use
    steps end to end: save a category ratio, then allocate the row naming the
    same category id for both ``--usage-ratio-id`` and ``--category-id``.
    Every ratio-eligible category is a home-office share, so preflight also
    checks the saved ratio against the declared home-office area: half the
    home here, matching the 0.5 the flow saves. The one issue preflight then
    reports is the purchase invoice the expense does not yet hold, since only
    the holder of the factura deducts its IVA (LIVA art. 97.Uno).
    """
    set_active_test_profile_facts(
        (
            UserProfileFact(path="vivienda_office.total_m2", value=Decimal("100")),
            UserProfileFact(path="vivienda_office.office_m2", value=Decimal("50")),
        )
    )
    txn_id = add_eligible_mixed_expense()

    ratios_set = invoke(
        ["app", "ledger", "ratios", "set", "arrendamiento_vivienda_afecto", "0.5"],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert ratios_set.exit_code == 0, ratios_set.output

    allocate = invoke(
        [
            "app",
            "ledger",
            "allocate",
            txn_id,
            "--business-pct",
            "0.5",
            "--usage-ratio-id",
            "arrendamiento_vivienda_afecto",
            "--category-id",
            "arrendamiento_vivienda_afecto",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert allocate.exit_code == 0, allocate.output

    preflight = invoke(
        ["app", "ledger", "preflight", "--year", "2026", "--period", "1T"],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert preflight.exit_code == 0, preflight.output
    assert "issues\t1" in preflight.output, preflight.output
    assert "missing_deduction_invoice" in preflight.output, preflight.output
    assert "ready\tfalse" in preflight.output, preflight.output


# ---------------------------------------------------------------------------
# contract  operator surfaces refuse pipeline-managed classification states
#
# BUSINESS / PERSONAL / MIXED are the only operator-assignable classifications.
# NOT_YET_PROCESSED / PROCESSED_UNCLASSIFIED / SKIPPED_BY_RULE / FAILED_VALIDATION
# are produced by the pipeline (rule apply, LLM, validation) and MUST NOT be
# assignable by hand through ``add`` or ``classify``. The doc states this
# contract ("others are set automatically by the application"); these tests pin it.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("system_state", ["SKIPPED_BY_RULE", "FAILED_VALIDATION", "PROCESSED_UNCLASSIFIED"])
def test_ledger_classify_refuses_pipeline_managed_state(tmp_path: Path, system_state: str) -> None:
    """``ledger classify`` refuses a pipeline-managed state with an instructive error."""
    txn_id = add_eligible_mixed_expense()

    result = invoke(
        ["app", "ledger", "classify", txn_id, "--classification", system_state],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    assert result.exit_code != 0, result.output
    flat = flatten_box(result.output or "")
    assert_pipeline_managed_state_refusal(flat, result.output)


@pytest.mark.parametrize("system_state", ["SKIPPED_BY_RULE", "FAILED_VALIDATION", "PROCESSED_UNCLASSIFIED"])
def test_ledger_add_refuses_pipeline_managed_state(tmp_path: Path, system_state: str) -> None:
    """``ledger add --classification <system state>`` is refused instructively."""
    result = invoke(
        [
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "50.00",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
            "--classification",
            system_state,
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    assert result.exit_code != 0, result.output
    flat = flatten_box(result.output or "")
    assert_pipeline_managed_state_refusal(flat, result.output)
    assert "omit --classification" in flat, result.output


def test_ledger_add_default_classification_is_accepted(tmp_path: Path) -> None:
    """``ledger add`` with no ``--classification`` keeps the NOT_YET_PROCESSED default.

    The pipeline-managed guard must not refuse the import default; only the three
    truly-internal states (PROCESSED_UNCLASSIFIED / SKIPPED_BY_RULE /
    FAILED_VALIDATION) are blocked.
    """
    result = invoke(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            "2026-04-15",
            "--amount",
            "50.00",
            "--direction",
            "OUTGOING",
            "--description",
            "office supplies",
        ],
        env={"CADRUMO_OUTPUT_LANGUAGE": "en"},
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["result"]
    assert payload["transaction"]["business_classification"] == "NOT_YET_PROCESSED", payload
