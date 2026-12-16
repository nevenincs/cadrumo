"""A received invoice is kept with the figures it prints, and a record kept otherwise is corrected.

The invoice states its cuota (RD 1619/2012 art. 6.1.j), so the catalogue keeps
the printed cuota and total where the cuota lies within a cent of base x rate,
and an invoice recorded with the recomputed figure is corrected to the printed
one. The values are synthetic: a base of 11.12 at 21 per cent prints 2.33 where
the rounded product is 2.34, and the bank movement paying it is 13.45.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .cli_fixture_worlds import RegisteredCliProfile
from .ordinary_m303_scenarios import joint_return_options
from .source_mesh_calculate_support import (
    PROFILE_LABEL,
    cli,
    create_303_work_unit,
    operator_profile,
    seed_zero_iva_wallet_decision,
)
from .source_mesh_calculate_transactions import ledger_transaction

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_SUPPLIER_CIF = "B00010157"


def _payload(result: Result) -> dict[str, object]:
    assert result.exit_code == 0, result.output
    payload = unwrap_schema_envelope(result.output)
    assert isinstance(payload, dict)
    return dict[str, object](payload)


def _seed_payment(profile: RegisteredCliProfile, operation: PinnedAuthorityOperation) -> Transaction:
    """The bank movement that pays the invoice: 13.45, its 2.33 of cuota deducted on the invoice's evidence."""
    payment = ledger_transaction(
        "stationery-payment",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("13.45"),
        taxable_base=Decimal("11.12"),
        iva_amount=Decimal("2.33"),
        deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
    )
    bucket_id = authenticate_profile_for_invocation(
        name=PROFILE_LABEL,
        passphrase_callback=lambda: profile.passphrase,
        profile_decode_context=operation.profile_decode_context(),
    ).bucket_id
    TransactionCatalogueRepository(bucket_id=bucket_id).save(
        TransactionCatalogue.from_transactions((payment,), authority=operation), operation=operation
    )
    seed_zero_iva_wallet_decision()
    return payment


def _invoice_add(profile: RegisteredCliProfile, payment: Transaction, number: str, *stated: str) -> Result:
    return cli(
        profile,
        "--format", "json",
        "app", "ledger", "invoice", "add",
        "--kind", "received",
        "--counterparty-nif", _SUPPLIER_CIF,
        "--counterparty-name", "Papeleria Sol SL",
        "--invoice-number", number,
        "--invoice-date", payment.raw.booked_date.isoformat(),
        "--country-code", "ES",
        "--taxable-base", "11.12", "--iva-rate", "21", "--iva-category", "domestic_general",
        *stated,
    )  # fmt: skip


def _figures(payload: dict[str, object]) -> tuple[object, object, object]:
    return payload["base_total"], payload["iva_total"], payload["grand_total"]


def test_invoice_add_keeps_the_printed_cuota_and_refuses_one_beyond_a_cent_by_its_option(
    operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    with operator_profile(tmp_path) as profile:
        payment = _seed_payment(profile, operation)

        printed = _payload(_invoice_add(profile, payment, "SYN-0001", "--iva-amount", "2.33", "--total", "13.45"))
        assert _figures(printed) == ("11.12", "2.33", "13.45")

        beyond = _invoice_add(profile, payment, "SYN-0002", "--iva-amount", "2.30")
        assert beyond.exit_code != 0, beyond.output
        assert "--iva-amount" in beyond.output, beyond.output

        unbalanced = _invoice_add(profile, payment, "SYN-0003", "--iva-amount", "2.33", "--total", "13.46")
        assert unbalanced.exit_code != 0, unbalanced.output
        assert "--total" in unbalanced.output, unbalanced.output
        assert "13,45" in unbalanced.output or "13.45" in unbalanced.output, unbalanced.output


def test_a_linked_invoice_recorded_with_the_recomputed_cuota_is_corrected_and_the_quarter_calculates(
    operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    with operator_profile(tmp_path) as profile:
        payment = _seed_payment(profile, operation)
        transaction_id = payment.transaction_id
        recorded = _payload(_invoice_add(profile, payment, "SYN-0007"))
        assert _figures(recorded) == ("11.12", "2.34", "13.46")
        invoice_id = str(recorded["invoice_id"])
        linked = cli(profile, "app", "ledger", "link", transaction_id, "--invoice-id", invoice_id)
        assert linked.exit_code == 0, linked.output

        # Removing a linked invoice is refused by name: the movement that links
        # it and the door that releases the link.
        removed = cli(profile, "app", "ledger", "invoice", "remove", invoice_id, "--yes")
        assert removed.exit_code != 0, removed.output
        assert transaction_id in removed.output, removed.output
        assert "aeat app ledger unlink" in removed.output, removed.output

        # Correcting the printed figures re-identifies the invoice, so the link
        # is released first and made again to the corrected record.
        unlinked = cli(profile, "app", "ledger", "unlink", transaction_id, invoice_id)
        assert unlinked.exit_code == 0, unlinked.output
        corrected = _payload(
            cli(
                profile,
                "--format",
                "json",
                "app",
                "ledger",
                "invoice",
                "update",
                invoice_id,
                "--iva-amount",
                "2.33",
                "--total",
                "13.45",
            )
        )
        assert _figures(corrected) == ("11.12", "2.33", "13.45")
        corrected_id = str(corrected["invoice_id"])
        assert corrected_id != invoice_id
        relinked = cli(profile, "app", "ledger", "link", transaction_id, "--invoice-id", corrected_id)
        assert relinked.exit_code == 0, relinked.output

        # The linked pair agrees, and the quarter calculates from it.
        check = cli(profile, "app", "ledger", "check", "--every-period")
        assert check.exit_code == 0, check.output
        work_unit = create_303_work_unit(profile)
        calculated = cli(
            profile,
            "--format", "json",
            "app", "modelo", "work", "calculate", work_unit["work_unit_id"], *joint_return_options(),
        )  # fmt: skip
        assert "calculation_revision_id" in _payload(calculated)
