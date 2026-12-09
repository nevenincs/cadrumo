"""Real CLI journey for a 2025 1T Modelo 303 whose deduction row lacks its document.

LIVA art. 97.Uno names the document that alone justifies each deduction. Rows
reach the check through the live ``aeat app ledger add`` parser:

* an intra-EU acquisition declared as ``intra_eu_current`` with no supplier
  invoice linked, and a domestic purchase declared as ``domestic_current`` with
  no purchase-invoice record linked. Their document is the invoice (art.
  97.Uno.1.º and 2.º). The cuota is simply not deducted until it is attached, and
  a self-assessed cuota still accrues with the operation, so the declaration is
  complete without the deduction: the check warns, naming each row, and refuses
  nothing on that account;
* an import and a rectification, whose documents (the import's liquidation,
  art. 97.Uno.3.º; the rectifying document, 97.Dos) no ledger write can record,
  so each is refused terminally under its own entry and is never told to attach
  an invoice;
* a REAGP compensation without the farmer's receipt (art. 97.Uno.5.º). The
  receipt is recorded through the purchase-evidence link, so the check refuses
  the row with a finding a person can act on, not a terminal one.

Attaching the supplier's invoice to the intra-EU acquisition lets the quarter
calculate its self-assessed cuota and deduct it in the same return
(LIVA art. 97.Uno.2.º).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from cadrumo.core.bucket_pointer import resolve_active_bucket_id
from cadrumo.core.type_adapters import STR_KEYED_MAPPING_ADAPTER
from cadrumo.entrypoints.cli.tests.ordinary_m303_scenarios import joint_return_options
from cadrumo.tests.cli_envelope import require_error_document, unwrap_envelope_notices, unwrap_schema_envelope

from .cli_runner import invoke_cached_cli
from .modelo_profile_seed import ProfileSeeder, seed_profile
from .test_m303_zero_cuota_and_investment_inputs_cli import (
    add_sale,
    added_transaction_id,
    profile_facts,
    register_purchase_invoice_evidence,
    seed_zero_compensation_wallet_decision,
)

__all__ = ["isolated_cli_backend", "seed_profile"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_OPERATION_DATE = "2025-02-15"
_BASE = Decimal("200.00")
_CUOTA = Decimal("42.00")
_EVIDENCE_CONDITION = "modelo.work.verify.iva_selected_scope_evidence.complete"
_WITHHELD_WARNING_LEGAL_REFS = "ley-37-1992:art-97, rd-1619-2012:art-2"


def _invoke(args: list[str]) -> Result:
    return invoke_cached_cli(["--format", "json", *args])


def _seed_quarter(request: pytest.FixtureRequest) -> None:
    seeded_profile = cast(ProfileSeeder, request.getfixturevalue(seed_profile.__name__))
    seeded_profile(label="operator", facts=profile_facts())
    bucket_id = resolve_active_bucket_id()
    assert bucket_id is not None
    seed_zero_compensation_wallet_decision(bucket_id)
    add_sale()


def _add_intra_eu_acquisition(*evidence_options: str) -> str:
    """An acquisition from a French supplier, self-assessed under reverse charge.

    The movement is the base alone: the supplier invoices no Spanish IVA, the
    buyer accrues and deducts the cuota itself.
    """
    return added_transaction_id(
        _invoke(
            [
                "app", "ledger", "add",
                "--date", _OPERATION_DATE,
                "--amount", str(_BASE),
                "--direction", "OUTGOING",
                "--description", "Compra intracomunitaria",
                "--classification", "BUSINESS",
                "--category-id", "material_oficina",
                "--taxable-base", str(_BASE),
                "--iva-rate", "0.21",
                "--iva-amount", str(_CUOTA),
                "--iva-category", "intra_community_acquisition_reverse_charge",
                "--deduction-kind", "intra_eu_current",
                "--counterparty-country", "FR",
                *evidence_options,
            ],
        )
    )  # fmt: skip


def _add_purchase_without_invoice() -> str:
    """A domestic purchase claiming its deduction with no purchase invoice linked."""
    return added_transaction_id(
        _invoke(
            [
                "app", "ledger", "add",
                "--date", _OPERATION_DATE,
                "--amount", str(_BASE + _CUOTA),
                "--direction", "OUTGOING",
                "--description", "Material de oficina",
                "--classification", "BUSINESS",
                "--category-id", "material_oficina",
                "--taxable-base", str(_BASE),
                "--iva-rate", "0.21",
                "--iva-amount", str(_CUOTA),
                "--iva-category", "domestic_general",
                "--deduction-kind", "domestic_current",
            ],
        )
    )  # fmt: skip


def _calculate_1t() -> tuple[str, str]:
    created = _invoke(["app", "modelo", "work", "create", "--modelo", "303", "--year", "2025", "--period", "1T"])
    assert created.exit_code == 0, created.output
    work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
    assert isinstance(work_unit_id, str)
    calculated = _invoke(["app", "modelo", "work", "calculate", work_unit_id, *joint_return_options()])
    assert calculated.exit_code == 0, calculated.output
    calculation_revision_id = unwrap_schema_envelope(calculated.output)["calculation_revision_id"]
    assert isinstance(calculation_revision_id, str)
    return work_unit_id, calculation_revision_id


def _evidence_findings(output: str) -> dict[str, dict[str, str]]:
    """Return every held-back-row finding by exact subject, with its locale-neutral facts.

    The payload carries each finding's typed recovery verdict and the notice its
    facts, both in report order. Only findings failing the selected-scope
    evidence condition are kept, so an unrelated blocker cannot satisfy the test.
    """
    findings = unwrap_schema_envelope(output)["findings"]
    assert isinstance(findings, list)
    notices = [
        notice
        for notice in unwrap_envelope_notices(output)
        if str(notice["code"]).startswith("modelo.work.verify.finding.")
    ]
    selected: dict[str, dict[str, str]] = {}
    for finding, notice in zip(findings, notices, strict=True):
        action = finding["action"]
        if finding["severity"] != "blocking" or action is None:
            continue
        if action["failed_condition_id"] != _EVIDENCE_CONDITION:
            continue
        outcome = str(action["no_recovery_outcome"])
        context = STR_KEYED_MAPPING_ADAPTER.validate_python(notice["context"])
        facts = {key: str(value) for key, value in context.items()}
        facts["recovery_outcome"] = outcome
        subject = facts.get("transaction_ids", facts.get("source_ref_ids", "unidentified"))
        assert subject not in selected, output
        selected[subject] = facts
    return selected


def _withheld_warning_subjects(output: str) -> list[set[str]]:
    """The rows each invoice-withheld warning names, one set per warning.

    That warning is the advisory citing the invoice requirement (LIVA art. 97,
    RD 1619/2012 art. 2) over named ledger rows; the notice carries its facts.
    """
    findings = unwrap_schema_envelope(output)["findings"]
    assert isinstance(findings, list)
    notices = [
        notice
        for notice in unwrap_envelope_notices(output)
        if str(notice["code"]).startswith("modelo.work.verify.finding.")
    ]
    subjects: list[set[str]] = []
    for finding, notice in zip(findings, notices, strict=True):
        context = STR_KEYED_MAPPING_ADAPTER.validate_python(notice["context"])
        if (
            finding["severity"] != "warning"
            or context.get("legal_refs") != _WITHHELD_WARNING_LEGAL_REFS
            or "source_ref_ids" not in context
        ):
            continue
        subjects.append(set(str(context["source_ref_ids"]).split("|")))
    return subjects


def _verify(calculation_revision_id: str) -> str:
    verified = _invoke(["app", "modelo", "work", "verify", calculation_revision_id])
    assert "INTERNAL_CLI_UNEXPECTED_BOUNDARY" not in verified.output
    return verified.output


def _verify_refused(calculation_revision_id: str) -> tuple[str, dict[str, dict[str, str]]]:
    verified = _invoke(["app", "modelo", "work", "verify", calculation_revision_id])

    assert verified.exit_code == 1, verified.output
    assert "INTERNAL_CLI_UNEXPECTED_BOUNDARY" not in verified.output
    assert unwrap_schema_envelope(verified.output)["granted_verificado_completo"] is False
    return verified.output, _evidence_findings(verified.output)


def _assert_export_refuses(work_unit_id: str, tmp_path: Path) -> None:
    artefact = tmp_path / "m303-2025-1t.txt"
    exported = _invoke(["app", "modelo", "export", work_unit_id, "--output", str(artefact)])

    assert exported.exit_code != 0, exported.output
    assert require_error_document(exported.output)["error"] is not None
    assert not artefact.exists()


def test_an_intra_eu_acquisition_without_its_invoice_is_warned_of_not_refused(request: pytest.FixtureRequest) -> None:
    """Its cuota accrues with the operation; only the deduction waits for the supplier's invoice."""
    _seed_quarter(request)
    acquisition = _add_intra_eu_acquisition()
    _work_unit_id, calculation_revision_id = _calculate_1t()

    output = _verify(calculation_revision_id)

    assert _evidence_findings(output) == {}, output
    assert _withheld_warning_subjects(output) == [{f"transaction:{acquisition}"}], output


def test_the_supplier_invoice_lets_the_intra_eu_acquisition_accrue_and_deduct_its_cuota(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> None:
    """LIVA art. 97.Uno.2.º: the supplier's invoice justifies the deduction of the cuota the same return accrues."""
    _seed_quarter(request)
    evidence_id = register_purchase_invoice_evidence(tmp_path, label="intracomunitaria", base=_BASE, cuota=_CUOTA)
    _add_intra_eu_acquisition("--purchase-invoice-evidence-id", evidence_id)
    created = _invoke(["app", "modelo", "work", "create", "--modelo", "303", "--year", "2025", "--period", "1T"])
    assert created.exit_code == 0, created.output
    work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
    assert isinstance(work_unit_id, str)
    calculated = _invoke(["app", "modelo", "work", "calculate", work_unit_id, *joint_return_options()])
    assert calculated.exit_code == 0, calculated.output
    payload = unwrap_schema_envelope(calculated.output)
    calculation_revision_id = payload["calculation_revision_id"]
    assert isinstance(calculation_revision_id, str)
    values = payload["casilla_values"]
    assert isinstance(values, dict)
    # Devengado by the buyer [10]/[11] and deducted in the same return [36]/[37].
    assert Decimal(str(values["10"])) == _BASE
    assert Decimal(str(values["11"])) == _CUOTA
    assert Decimal(str(values["36"])) == _BASE
    assert Decimal(str(values["37"])) == _CUOTA
    verified = _invoke(["app", "modelo", "work", "verify", calculation_revision_id])
    assert "INTERNAL_CLI_UNEXPECTED_BOUNDARY" not in verified.output
    assert _evidence_findings(verified.output) == {}, verified.output


def test_a_deduction_without_its_invoice_is_warned_of_not_refused(request: pytest.FixtureRequest) -> None:
    """The cuota is simply not deducted, so the check names the row in a warning and refuses nothing for it."""
    _seed_quarter(request)
    purchase = _add_purchase_without_invoice()
    _work_unit_id, calculation_revision_id = _calculate_1t()

    output = _verify(calculation_revision_id)

    assert _evidence_findings(output) == {}, output
    assert _withheld_warning_subjects(output) == [{f"transaction:{purchase}"}], output


def test_both_rows_without_their_invoice_are_named_by_one_warning(request: pytest.FixtureRequest) -> None:
    """Both rows lack the supplier's invoice, so one warning names each of them."""
    _seed_quarter(request)
    acquisition = _add_intra_eu_acquisition()
    purchase = _add_purchase_without_invoice()
    _work_unit_id, calculation_revision_id = _calculate_1t()

    output = _verify(calculation_revision_id)

    assert _evidence_findings(output) == {}, output
    assert _withheld_warning_subjects(output) == [{f"transaction:{acquisition}", f"transaction:{purchase}"}], output


@pytest.mark.parametrize(
    ("category", "kind", "rate", "quota", "gross", "country", "authority"),
    [
        ("import_third_country", "import_current", "0.21", "42.00", "200.00", "US", "customs_declaration"),
        ("domestic_general", "rectification", "0.21", "42.00", "242.00", "ES", "rectification_evidence"),
    ],
)
def test_each_unrecordable_supporting_document_has_its_own_terminal_finding(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    category: str,
    kind: str,
    rate: str,
    quota: str,
    gross: str,
    country: str,
    authority: str,
) -> None:
    """Equal-looking entries remain two distinct blocked documents after real persistence."""
    _seed_quarter(request)
    transactions = tuple(
        added_transaction_id(
            _invoke(
                [
                    "app",
                    "ledger",
                    "add",
                    "--date",
                    _OPERATION_DATE,
                    "--amount",
                    gross,
                    "--direction",
                    "OUTGOING",
                    "--description",
                    f"Supporting entry {index}",
                    "--classification",
                    "BUSINESS",
                    "--category-id",
                    "material_oficina",
                    "--taxable-base",
                    "200.00",
                    "--iva-rate",
                    rate,
                    "--iva-amount",
                    quota,
                    "--iva-category",
                    category,
                    "--deduction-kind",
                    kind,
                    "--counterparty-country",
                    country,
                ]
            )
        )
        for index in (1, 2)
    )
    work_unit_id, revision_id = _calculate_1t()
    output, findings = _verify_refused(revision_id)
    # Never told to attach an invoice: its document is another one.
    assert _withheld_warning_subjects(output) == [], output
    assert set(findings) == set(transactions), findings
    for transaction in transactions:
        facts = findings[transaction]
        assert facts["recovery_outcome"] == "terminal"
        assert facts["transaction_count"] == "1"
        assert facts["transaction_ids"] == transaction
        assert facts["transaction_date"] == _OPERATION_DATE
        assert Decimal(facts["transaction_amount"]) == Decimal(gross)
        assert facts["transaction_currency"] == "EUR"
        assert facts["required_evidence_authority"] == authority
    _assert_export_refuses(work_unit_id, tmp_path)


def test_a_reagp_compensation_without_its_receipt_is_refused_recoverably(request: pytest.FixtureRequest) -> None:
    """The farmer's receipt can be attached to the row, so its absence is not a terminal refusal."""
    _seed_quarter(request)
    compensation = added_transaction_id(
        _invoke(
            [
                "app", "ledger", "add",
                "--date", _OPERATION_DATE,
                "--amount", "224.00",
                "--direction", "OUTGOING",
                "--description", "Compra a explotación agraria",
                "--classification", "BUSINESS",
                "--category-id", "material_oficina",
                "--taxable-base", "200.00",
                "--iva-rate", "0.12",
                "--iva-amount", "24.00",
                "--iva-category", "reagp_compensation",
                "--deduction-kind", "reagp_compensation",
                "--counterparty-country", "ES",
            ]
        )
    )  # fmt: skip
    _work_unit_id, revision_id = _calculate_1t()

    output, findings = _verify_refused(revision_id)

    # Never told to attach an invoice, and refused under the general evidence finding that names the row,
    # not the unrecordable-document finding with no way forward.
    assert _withheld_warning_subjects(output) == [], output
    assert set(findings) == {f"transaction:{compensation}"}, findings
    (facts,) = findings.values()
    assert facts["source_ref_ids"] == f"transaction:{compensation}"
    assert facts["recovery_outcome"] != "terminal"
    assert "required_evidence_authority" not in facts
