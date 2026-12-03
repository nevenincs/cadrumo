"""Seed the ledger payment an activity-asset acceptance journey registers its machine against."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

from cadrumo.tests.pdf_fixtures import text_pdf_bytes
from dev.acceptance.assets.seeded_acquisition import SeededAcquisition
from dev.acceptance.income_tax.cli_journey import JourneyError, command_result
from dev.acceptance.installed_cli import InstalledCli

_IVA_RATE = Decimal("0.21")


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def seed_machine_acquisition(
    cli: InstalledCli, *, basis: str, booked: str, label: str, invoice_directory: Path
) -> SeededAcquisition:
    """Record the payment for a machine with its purchase invoice, through the registered routes.

    The register refuses an acquisition the ledger does not bear out, or one whose invoice
    is not the one the payment holds. So the payment is recorded first, in the category the
    register owns; a synthetic invoice PDF is registered with ``ledger evidence add`` and
    attached with ``ledger attach``; and the fingerprint is the one the register's own
    ``acquisition-candidates`` read serves for the payment.

    Args:
        cli: Installed command runner bound to the journey's profile.
        basis: Price of the machine before IVA, in euros.
        booked: ISO date the payment was made.
        label: Stable name that keeps the idempotency key unique to the journey.
        invoice_directory: Existing directory the synthetic invoice PDF is written to.

    Returns:
        The payment, its attached evidence and the stored digest of that evidence.
    """
    price = Decimal(basis)
    iva = (price * _IVA_RATE).quantize(Decimal("0.01"))
    invoice = invoice_directory / f"{label}-purchase-invoice.pdf"
    invoice.write_bytes(text_pdf_bytes((f"Synthetic {label} purchase invoice", f"Base {_money(price)} EUR")))
    evidence_id = str(
        command_result(
            cli.run(
                (
                    *("app", "ledger", "evidence", "add", str(invoice), "--supplier", "Synthetic machinery SL"),
                    *("--taxable-base", _money(price), "--iva-rate", "21", "--iva-amount", _money(iva)),
                    *("--idempotency-key", f"acquisition-invoice-{label}"),
                )
            )
        )["evidence_id"]
    )
    added = command_result(
        cli.run(
            (
                "app",
                "ledger",
                "add",
                "--date",
                booked,
                "--amount",
                _money(price + iva),
                "--direction",
                "OUTGOING",
                "--description",
                f"Synthetic {label} acquisition",
                "--classification",
                "BUSINESS",
                "--category-id",
                "hardware_amortizable",
                "--taxable-base",
                _money(price),
                "--iva-rate",
                str(_IVA_RATE),
                "--iva-amount",
                _money(iva),
                "--idempotency-key",
                f"acquisition-{label}",
            )
        )
    )
    transaction_id = str(added["transaction_id"])
    command_result(cli.run(("app", "ledger", "attach", transaction_id, "--purchase-invoice-evidence-id", evidence_id)))
    return offered_acquisition(cli, transaction_id)


def offered_acquisition(cli: InstalledCli, transaction_id: str) -> SeededAcquisition:
    """Read the payment back as the register offers it, refusing one offered without its invoice."""
    listed = command_result(cli.run(("app", "ledger", "actividad-asset", "acquisition-candidates")))
    candidates = cast("list[dict[str, object]]", listed.get("candidates") or [])
    offered = next((item for item in candidates if item.get("transaction_id") == transaction_id), None)
    if offered is None:
        raise JourneyError(f"the register does not offer payment {transaction_id[:12]} as an acquisition")
    evidence_id, fingerprint = offered.get("invoice_evidence_id"), offered.get("evidence_fingerprint")
    if not isinstance(evidence_id, str) or not isinstance(fingerprint, str):
        raise JourneyError(f"the register offers payment {transaction_id[:12]} without its purchase invoice")
    return SeededAcquisition(transaction_id=transaction_id, evidence_id=evidence_id, evidence_fingerprint=fingerprint)
