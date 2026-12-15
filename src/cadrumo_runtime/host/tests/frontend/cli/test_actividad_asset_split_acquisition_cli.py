"""One purchase invoice that bought two elements feeds two elements of the register.

LIS art. 12.3.b reads its 300 euro ceiling per element ("valor unitario"), so each
element bought on one invoice is its own unit. ``aeat app ledger actividad-asset
split-acquisition`` splits the purchase through the ledger's classified split: each
part keeps the purchase's classification and evidence and carries its own taxable
base and IVA. The element that already took the whole purchase moves onto its part,
and the other part is offered as a purchase for the second element.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.tests.governed_rule_breaking_support import rule_breaking_serialiser
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from cadrumo.core.errors.error_codes import ErrorCategory, get_error_exit_code, get_registered_error_code
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .actividad_asset_acquisition_support import cli_result, create_asset, machine_revision
from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_YEAR = filing_year_envelope().horizon
_BOUGHT_ON = date(_YEAR, 3, 10)
_DRILL = ("Taladro", Decimal("200.00"), Decimal("42.00"))
_SANDER = ("Lijadora", Decimal("250.00"), Decimal("52.50"))
_BASE = _DRILL[1] + _SANDER[1]
_IVA = _DRILL[2] + _SANDER[2]


def _two_tool_purchase(documents: Path) -> str:
    document = documents / "factura-herramientas.pdf"
    document.write_bytes(
        text_pdf_bytes(("Herramientas Sinteticas SL", "Factura HER-0007", "Taladro 200,00", "Lijadora 250,00")),
    )
    evidence = cli_result(
        [
            *("app", "ledger", "evidence", "add", str(document)),
            *("--supplier", "Herramientas Sinteticas SL", "--invoice-number", "HER-0007"),
            *("--invoice-date", _BOUGHT_ON.isoformat(), "--taxable-base", str(_BASE)),
            *("--iva-rate", "0.21", "--iva-amount", str(_IVA)),
        ],
    )
    added = cli_result(
        [
            *("app", "ledger", "add", "--date", _BOUGHT_ON.isoformat(), "--amount", str(_BASE + _IVA)),
            *("--direction", "OUTGOING", "--description", "Compra de herramientas", "--classification", "BUSINESS"),
            *("--taxable-base", str(_BASE), "--iva-rate", "0.21", "--iva-amount", str(_IVA)),
            *("--iva-category", "domestic_general", "--deduction-kind", "domestic_current"),
            *("--category-id", "hardware_amortizable", "--purchase-invoice-evidence-id", str(evidence["evidence_id"])),
        ],
    )
    return str(added["transaction"]["transaction_id"])


def _part(name: str, base: Decimal, iva: Decimal) -> dict[str, object]:
    return {
        "amount": {"decimal": str(base + iva)},
        "taxable_base": {"decimal": str(base)},
        "iva_amount": {"decimal": str(iva)},
        "description": name,
    }


def _candidates() -> dict[str, dict[str, object]]:
    payload = cli_result(["app", "ledger", "actividad-asset", "acquisition-candidates"])
    return {str(item["transaction_id"]): item for item in payload["candidates"]}


def test_a_purchase_of_two_elements_feeds_two_elements(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split acquisition") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        purchase = _two_tool_purchase(tmp_path)
        create_asset(machine_revision("taladro", purchase, in_service=_BOUGHT_ON, basis_amount=_BASE), name="Taladro")
        assert purchase not in _candidates()

        split = cli_result(
            [
                *("app", "ledger", "actividad-asset", "split-acquisition", purchase),
                *("--parts-json", json.dumps([_part(*_DRILL), _part(*_SANDER)])),
                *(
                    "--kept-json",
                    json.dumps(
                        {
                            "asset_id": "taladro",
                            "part_index": 0,
                            "basis_amount": {"decimal": str(_DRILL[1])},
                            "non_deductible_iva": {"decimal": "0.00"},
                        },
                    ),
                ),
            ]
        )
        drill_part, sander_part = split["part_transaction_ids"]
        assert split["parent_transaction_id"] == purchase

        (drill,) = cli_result(["app", "ledger", "actividad-asset", "list"])["rows"]
        assert drill["findings"]["stale_acquisition"] == 0, drill
        candidates = _candidates()
        assert drill_part not in candidates
        assert purchase not in candidates
        sander = candidates[sander_part]
        assert sander["taxable_base"] == {"decimal": str(_SANDER[1])}, sander
        assert sander["invoice_evidence_id"] is not None, sander
        # Each part keeps the purchase's deduction kind beside its invoice, the pair the ledger write
        # turns into deduction provenance, so the 303 deducts each part's IVA (LIVA art. 97) instead
        # of dropping it as unclassified.
        purchase_evidence = cli_result(["app", "ledger", "view", purchase])["transaction"][
            "purchase_invoice_evidence_id"
        ]
        for part_id in (drill_part, sander_part):
            part = cli_result(["app", "ledger", "view", part_id])["transaction"]
            assert part["deduction_fact_kind"] == "domestic_current", part
            assert part["purchase_invoice_evidence_id"] == purchase_evidence, part

        create_asset(
            machine_revision("lijadora", sander_part, in_service=_BOUGHT_ON, basis_amount=_SANDER[1]), name="Lijadora"
        )
        rows = cli_result(["app", "ledger", "actividad-asset", "list"])["rows"]
        assert sorted(row["asset_id"] for row in rows) == ["lijadora", "taladro"]
        assert all(row["findings"]["stale_acquisition"] == 0 for row in rows), rows


def test_an_element_left_on_a_split_purchase_moves_onto_the_part_it_keeps(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split acquisition kept later") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        purchase = _two_tool_purchase(tmp_path)
        create_asset(machine_revision("taladro", purchase, in_service=_BOUGHT_ON, basis_amount=_BASE), name="Taladro")
        # The ledger splits first and the drill moves onto its part after: a cost above what its part
        # paid refuses that move, so the split stays and the drill still names the whole purchase.
        refused = invoke_cached_cli(
            [
                *("--format", "json", "app", "ledger", "actividad-asset", "split-acquisition", purchase),
                *("--parts-json", json.dumps([_part(*_DRILL), _part(*_SANDER)])),
                *(
                    "--kept-json",
                    json.dumps(
                        {
                            "asset_id": "taladro",
                            "part_index": 0,
                            "basis_amount": {"decimal": str(_BASE)},
                            "non_deductible_iva": {"decimal": "0.00"},
                        },
                    ),
                ),
            ]
        )
        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        assert json.loads(refused.output)["error"]["context"]["refusal_code"] == (
            "REFUSED_ACTIVIDAD_ASSET_VALIDATION"
        ), refused.output
        (drill,) = cli_result(["app", "ledger", "actividad-asset", "list"])["rows"]
        assert drill["findings"]["stale_acquisition"] == 1, drill
        candidates = _candidates()
        assert purchase not in candidates
        # Each part names the purchase it was split from, so the drill's correction can offer them.
        parts = {
            str(item["description"]): key
            for key, item in candidates.items()
            if item["split_from_transaction_id"] == purchase
        }
        assert sorted(parts) == sorted((_DRILL[0], _SANDER[0])), candidates
        drill_part, sander_part = parts[_DRILL[0]], parts[_SANDER[0]]

        inspected = cli_result(["app", "ledger", "actividad-asset", "inspect", "taladro"])
        # The command serves each revision whole, beside the id a correction supersedes.
        latest = dict(inspected["revisions"][-1])
        superseded = latest.pop("revision_id")
        revision = {
            **latest,
            "revision_number": latest["revision_number"] + 1,
            "supersedes_revision_id": superseded,
            "acquisition": {**latest["acquisition"], "observed_transaction_id": drill_part},
            "basis": {**latest["basis"], "basis_amount": str(_DRILL[1]), "non_deductible_iva": "0.00"},
        }
        cli_result(["app", "ledger", "actividad-asset", "correct", json.dumps(revision)])

        (drill,) = cli_result(["app", "ledger", "actividad-asset", "list"])["rows"]
        assert drill["findings"]["stale_acquisition"] == 0, drill
        candidates = _candidates()
        assert drill_part not in candidates
        assert candidates[sander_part]["split_from_transaction_id"] == purchase
        # A payment no split made names no purchase.
        assert all(
            item["split_from_transaction_id"] is None for key, item in candidates.items() if key != sander_part
        ), candidates


def test_parts_whose_bases_do_not_add_up_split_nothing(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split acquisition refused") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        purchase = _two_tool_purchase(tmp_path)
        # The payment still adds up; only the sander's stated base falls 10 euros short of the invoice.
        short = {**_part(*_SANDER), "taxable_base": {"decimal": str(_SANDER[1] - Decimal("10.00"))}}

        refused = invoke_cached_cli(
            [
                *("--format", "json", "--language", "es", "app", "ledger", "actividad-asset"),
                *("split-acquisition", purchase),
                *("--parts-json", json.dumps([_part(*_DRILL), short])),
            ]
        )
        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        served = tr(
            "ledger.actividad_asset.errors.split_acquisition_bases_do_not_add_up",
            locale="es",
            stated=str(_BASE),
            parts=str(_BASE - Decimal("10.00")),
        )
        assert served in refused.output, refused.output
        assert purchase in _candidates()


def test_a_purchase_the_ledger_write_boundary_refuses_settles_the_shared_refusal_and_splits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split acquisition write refused") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        purchase = _two_tool_purchase(tmp_path)
        viewed = cli_result(["app", "ledger", "view", purchase])["transaction"]
        monkeypatch.setattr(
            TransactionCatalogueRepository,
            "_serialise_transaction",
            rule_breaking_serialiser(TransactionCatalogueRepository._serialise_transaction, {purchase}),
        )

        refused = invoke_cached_cli(
            [
                *("--format", "json", "app", "ledger", "actividad-asset", "split-acquisition", purchase),
                *("--parts-json", json.dumps([_part(*_DRILL), _part(*_SANDER)])),
            ]
        )

        monkeypatch.undo()
        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        error = json.loads(refused.output)["error"]
        assert error["code"] == get_registered_error_code(LedgerWriteRefusedBeforeWriteError).code, refused.output
        assert (error["context"]["terminal_condition"], error["context"]["effect"]) == ("refused", "none"), error
        assert cli_result(["app", "ledger", "view", purchase])["transaction"] == viewed
        assert purchase in _candidates()
