"""Installed CLI acceptance for one canonical two-rate issued IVA invoice."""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, cast

from cadrumo.domain.calculations.registry.authority_store import AUTHORITY_DESCRIPTOR_FILENAME
from cadrumo.tests.pdf_fixtures import text_pdf_bytes
from dev.acceptance.installed_cli import InstalledCli, InstalledCliError, authority_generation, profile_create_args

from .cli_journey import (
    IvaCliJourneyError,
    SanitizedCommandReceipt,
    checkout_source_identity,
    command_receipt,
    installed_package_identity,
    required_id,
    required_text,
    result,
    row_ids,
    run,
    sha256_path,
)
from .filing_year import IvaJourneyYear, require_journey_year

_PERIOD: Final = "1T"
_GENERAL_BASE: Final = Decimal("100.00")
_GENERAL_IVA: Final = Decimal("21.00")
_REDUCED_BASE: Final = Decimal("50.00")
_REDUCED_IVA: Final = Decimal("5.00")
_PURCHASE_IVA: Final = Decimal("10.50")
_EXPECTED_RESULT: Final = _GENERAL_IVA + _REDUCED_IVA - _PURCHASE_IVA
_PRIVATE_ARTIFACT_PLACEHOLDER: Final = "<synthetic-purchase-artifact>"
_RATE_OBSERVATIONS: Final = (
    ("iva.repercutido.general", _GENERAL_IVA),
    ("iva.repercutido.reducido", _REDUCED_IVA),
    ("iva.soportado.interiores", _PURCHASE_IVA),
)


def _require_issued_invoice_readback(
    issued: Mapping[str, object], issued_transaction_ids: tuple[str, str]
) -> tuple[tuple[str, str], tuple[str, str]]:
    """Require issued invoice readback."""
    raw_lines = issued.get("lines")
    if not isinstance(raw_lines, list) or len(raw_lines) != 2:
        raise IvaCliJourneyError("fresh-process issued invoice readback lost its two canonical lines")
    lines = cast(list[object], raw_lines)
    rates = tuple(
        str(line.get("iva_rate"))
        for line in lines
        if isinstance(line, Mapping) and isinstance(line.get("iva_rate"), str)
    )
    if rates != ("RATE_21", "RATE_10"):
        raise IvaCliJourneyError("fresh-process issued invoice readback lost its canonical rate order")
    links_raw = issued.get("linked_transaction_ids")
    if not isinstance(links_raw, list) or set(links_raw) != set(issued_transaction_ids):
        raise IvaCliJourneyError("fresh-process issued invoice readback lost its two public transaction links")
    return cast(tuple[str, str], rates), cast(tuple[str, str], tuple(links_raw))


@dataclass(frozen=True, slots=True)
class RateObservation:
    """One public Modelo 303 casilla observation tied to its IVA-rate input."""

    casilla_id: str
    value: str
    legal_ref_count: int
    source_ref_count: int


@dataclass(frozen=True, slots=True)
class IvaMultirateCliJourneyReceipt:
    """Sanitized evidence for the persisted, calculated two-rate IVA case."""

    schema_version: str
    acceptance_ids: tuple[str, ...]
    filing_year: int
    executable: str
    executable_sha256: str
    source_identity: str
    package_identity: str
    authority_generation: str
    authority_descriptor_sha256: str
    storage_root: str
    purchase_artifact: str
    transaction_ids: tuple[str, str, str]
    issued_invoice_id: str
    purchase_invoice_id: str
    issued_invoice_line_rates: tuple[str, str]
    issued_invoice_linked_transaction_ids: tuple[str, str]
    evidence_id: str
    work_unit_id: str
    calculation_revision_id: str
    iva_resultado: str
    rate_observations: tuple[RateObservation, RateObservation, RateObservation]
    verification_report_id: str
    verification_status: str
    verification_granted: bool
    export_status: str
    commands: tuple[SanitizedCommandReceipt, ...]

    def to_dict(self) -> dict[str, object]:
        """Return identity and public-command evidence without private bytes."""
        return cast(dict[str, object], asdict(self))


def run_iva_multirate_cli_journey(
    *,
    executable: Path,
    authority_root: Path,
    storage_root: Path,
    artifact_root: Path,
    year: int,
    runtime_scope: AbstractContextManager[object] | None = None,
) -> IvaMultirateCliJourneyReceipt:
    """Run a fresh ``year``/1T M303 case with 21% and 10% issued lines.

    Raises:
        IvaFilingYearUnsupportedError: Before any side effect, when the published
            authority has no Modelo 303 1T revision authored for ``year``.
    """
    journey_year = require_journey_year(authority_root=authority_root, year=year, coordinates=(("303", _PERIOD),))
    if storage_root.exists() and any(storage_root.iterdir()):
        raise IvaCliJourneyError(f"storage root must be fresh and empty: {storage_root}")
    storage_root.mkdir(parents=True, exist_ok=True)
    with runtime_scope if runtime_scope is not None else nullcontext():
        artifact_root.mkdir(parents=True, exist_ok=True)
        artifact = artifact_root / "synthetic-multirate-purchase.pdf"
        artifact.write_bytes(text_pdf_bytes(("synthetic acceptance purchase evidence",)))

        cli = InstalledCli(
            executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=secrets.token_urlsafe(32),
        )
        receipts: list[SanitizedCommandReceipt] = []
        create_profile(cli=cli, receipts=receipts, artifact=artifact, journey_year=journey_year)

        evidence_id = add_purchase_evidence(cli=cli, receipts=receipts, artifact=artifact)
        general_transaction_id, reduced_transaction_id, issued_invoice_id = _capture_multirate_sales(
            cli, receipts, artifact, journey_year, year
        )

        purchase_transaction_id = add_purchase_transaction(
            cli=cli,
            receipts=receipts,
            artifact=artifact,
            evidence_id=evidence_id,
            journey_year=journey_year,
        )
        purchase_invoice_id = add_purchase_invoice(
            cli=cli, receipts=receipts, artifact=artifact, journey_year=journey_year
        )
        run(
            cli,
            receipts,
            artifact,
            ("app", "ledger", "link", purchase_transaction_id, "--invoice-id", purchase_invoice_id),
            result_keys=(),
        )

        transaction_ids = (general_transaction_id, reduced_transaction_id, purchase_transaction_id)
        reopened = InstalledCli(
            cli.executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=cli.passphrase,
        )
        issued_invoice_lines, issued_links = _assert_reopened_persistence(
            cli=reopened,
            receipts=receipts,
            artifact=artifact,
            transaction_ids=transaction_ids,
            invoice_ids=(issued_invoice_id, purchase_invoice_id),
            issued_invoice_id=issued_invoice_id,
            issued_transaction_ids=(general_transaction_id, reduced_transaction_id),
            evidence_id=evidence_id,
        )

        work_unit_id, calculation_revision_id, iva_resultado, rate_observations = _calculate_multirate_quarter(
            reopened, receipts, artifact, journey_year, year
        )

        verification_cli = InstalledCli(
            cli.executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=cli.passphrase,
        )
        verification = result(
            run(
                verification_cli,
                receipts,
                artifact,
                ("app", "modelo", "work", "verify", calculation_revision_id),
                result_keys=("verification_report_id", "calculation_revision_id"),
            )
        )
        verification_report_id = required_id(verification, "verification_report_id")
        verification_status = required_text(verification, "completeness_status")
        if verification.get("calculation_revision_id") != calculation_revision_id:
            raise IvaCliJourneyError("Modelo 303 verify returned a different calculation revision")
        if verification.get("granted_verificado_completo") is not True:
            raise IvaCliJourneyError(
                "Modelo 303 verify did not grant complete verification: "
                f"status={verification_status}; findings={verification.get('finding_count')}"
            )

        descriptor = authority_root.resolve(strict=True) / AUTHORITY_DESCRIPTOR_FILENAME
        return IvaMultirateCliJourneyReceipt(
            schema_version="iva-01-installed-cli-multirate-journey-v2",
            acceptance_ids=(f"IVA-CLI-MULTIRATE-{year}-1T",),
            filing_year=year,
            executable=str(cli.executable),
            executable_sha256=sha256_path(cli.executable),
            source_identity=checkout_source_identity(),
            package_identity=installed_package_identity(),
            authority_generation=authority_generation(authority_root),
            authority_descriptor_sha256=sha256_path(descriptor),
            storage_root=str(storage_root.resolve()),
            purchase_artifact=_PRIVATE_ARTIFACT_PLACEHOLDER,
            transaction_ids=transaction_ids,
            issued_invoice_id=issued_invoice_id,
            purchase_invoice_id=purchase_invoice_id,
            issued_invoice_line_rates=issued_invoice_lines,
            issued_invoice_linked_transaction_ids=issued_links,
            evidence_id=evidence_id,
            work_unit_id=work_unit_id,
            calculation_revision_id=calculation_revision_id,
            iva_resultado=f"{iva_resultado:.2f}",
            rate_observations=rate_observations,
            verification_report_id=verification_report_id,
            verification_status=verification_status,
            verification_granted=True,
            export_status="not_attempted_product_software_identity_pending",
            commands=tuple(receipts),
        )


def _capture_multirate_sales(
    cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, journey_year: IvaJourneyYear, year: int
) -> tuple[str, str, str]:
    """Execute this acceptance phase in order through its existing command boundary."""
    general_transaction_id = add_transaction(
        cli=cli,
        receipts=receipts,
        artifact=artifact,
        journey_year=journey_year,
        amount="121.00",
        description="Synthetic multirate IVA sale at 21 percent",
        taxable_base=_GENERAL_BASE,
        iva_rate="0.21",
        iva_amount=_GENERAL_IVA,
        iva_category="domestic_general",
        idempotency_key=f"iva-acceptance-multirate-general-{year}-1t",
    )
    reduced_transaction_id = add_transaction(
        cli=cli,
        receipts=receipts,
        artifact=artifact,
        journey_year=journey_year,
        amount="55.00",
        description="Synthetic multirate IVA sale at 10 percent",
        taxable_base=_REDUCED_BASE,
        iva_rate="0.10",
        iva_amount=_REDUCED_IVA,
        iva_category="domestic_reduced",
        idempotency_key=f"iva-acceptance-multirate-reduced-{year}-1t",
    )
    issued_invoice_id = _add_issued_invoice(
        cli=cli,
        receipts=receipts,
        artifact=artifact,
        journey_year=journey_year,
    )
    for transaction_id in (general_transaction_id, reduced_transaction_id):
        run(
            cli,
            receipts,
            artifact,
            ("app", "ledger", "link", transaction_id, "--invoice-id", issued_invoice_id),
            result_keys=(),
        )

    return general_transaction_id, reduced_transaction_id, issued_invoice_id


def _calculate_multirate_quarter(
    reopened: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    journey_year: IvaJourneyYear,
    year: int,
) -> tuple[str, str, Decimal, tuple[RateObservation, RateObservation, RateObservation]]:
    """Execute this acceptance phase in order through its existing command boundary."""
    run(
        reopened,
        receipts,
        artifact,
        (
            "app",
            "modelo",
            "iva-wallet",
            "seed",
            "--filing-year",
            str(year),
            "--period",
            _PERIOD,
            "--amount",
            "0.00",
            "--confirm",
        ),
        result_keys=(),
    )
    created = result(
        run(
            reopened,
            receipts,
            artifact,
            ("app", "modelo", "work", "create", "--modelo", "303", "--year", str(year), "--period", _PERIOD),
            result_keys=("work_unit_id",),
        )
    )
    work_unit_id = required_id(created, "work_unit_id")
    calculated = result(
        run(
            reopened,
            receipts,
            artifact,
            (
                "app",
                "modelo",
                "work",
                "calculate",
                work_unit_id,
                "--no-joint-return-elected",
            ),
            result_keys=("calculation_revision_id",),
        )
    )
    if calculated.get("saved") is not True:
        raise IvaCliJourneyError("Modelo 303 calculate did not confirm a saved revision")
    calculation_revision_id = required_id(calculated, "calculation_revision_id")
    iva_resultado = _decimal_field(calculated, "iva.resultado")
    if iva_resultado != _EXPECTED_RESULT:
        raise IvaCliJourneyError(
            f"independent multi-rate IVA oracle mismatch: expected {_EXPECTED_RESULT:.2f}, got {iva_resultado:.2f}"
        )
    rate_observations = _rate_observations(calculated=calculated)

    return work_unit_id, calculation_revision_id, iva_resultado, rate_observations


def create_profile(
    *, cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, journey_year: IvaJourneyYear
) -> None:
    """Create the journey profile through the CLI and record its two command receipts."""
    profile_start = len(cli.commands)
    try:
        cli.create_profile(year=journey_year.year)
    except InstalledCliError as exc:
        raise IvaCliJourneyError("config profile create refused") from exc
    commands = cli.commands[profile_start:]
    if len(commands) != 2:
        raise IvaCliJourneyError("profile setup did not produce its two public command receipts")
    receipts.extend(
        (
            command_receipt(
                args=profile_create_args(journey_year.year), evidence=commands[0], artifact=artifact, result_ids=()
            ),
            command_receipt(
                args=("config", "profile", "complete-setup"), evidence=commands[1], artifact=artifact, result_ids=()
            ),
        )
    )


def add_purchase_evidence(*, cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path) -> str:
    """Add purchase evidence through the CLI and return its evidence id."""
    evidence = result(
        run(
            cli,
            receipts,
            artifact,
            ("app", "ledger", "evidence", "add", str(artifact), "--supplier", "Synthetic supplier SL"),
            result_keys=("evidence_id",),
        )
    )
    return required_id(evidence, "evidence_id")


def add_transaction(
    *,
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    journey_year: IvaJourneyYear,
    amount: str,
    description: str,
    taxable_base: Decimal,
    iva_rate: str,
    iva_amount: Decimal,
    iva_category: str,
    idempotency_key: str,
) -> str:
    """Add a ledger transaction with its IVA fields through the CLI and return its id."""
    transaction = result(
        run(
            cli,
            receipts,
            artifact,
            (
                "app",
                "ledger",
                "add",
                "--date",
                journey_year.iso_date(2, 15),
                "--amount",
                amount,
                "--direction",
                "INCOMING",
                "--description",
                description,
                "--classification",
                "BUSINESS",
                "--taxable-base",
                f"{taxable_base:.2f}",
                "--iva-rate",
                iva_rate,
                "--iva-amount",
                f"{iva_amount:.2f}",
                "--iva-category",
                iva_category,
                "--source-jurisdiction",
                "ES",
                "--idempotency-key",
                idempotency_key,
            ),
            result_keys=("transaction_id",),
        )
    )
    return required_id(transaction, "transaction_id")


def _add_issued_invoice(
    *, cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, journey_year: IvaJourneyYear
) -> str:
    first_line = _invoice_line(
        description="Synthetic issued service at 21 percent",
        subtotal=_GENERAL_BASE,
        iva_rate="RATE_21",
        iva_amount=_GENERAL_IVA,
    )
    second_line = _invoice_line(
        description="Synthetic issued service at 10 percent",
        subtotal=_REDUCED_BASE,
        iva_rate="RATE_10",
        iva_amount=_REDUCED_IVA,
    )
    invoice = result(
        run(
            cli,
            receipts,
            artifact,
            (
                "app",
                "ledger",
                "invoice",
                "add",
                "--kind",
                "issued",
                "--counterparty-name",
                "Synthetic multirate client SL",
                "--counterparty-nif",
                "B00000281",
                "--invoice-number",
                f"IVA-ISS-MULTIRATE-{journey_year.year}-1T",
                "--invoice-date",
                journey_year.iso_date(2, 15),
                "--country-code",
                "ES",
                "--iva-category",
                "domestic_general",
                "--line",
                first_line,
                "--line",
                second_line,
            ),
            result_keys=("invoice_id",),
        )
    )
    return required_id(invoice, "invoice_id")


def add_purchase_transaction(
    *,
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    evidence_id: str,
    journey_year: IvaJourneyYear,
) -> str:
    """Add the purchase transaction linked to evidence through the CLI and return its id."""
    transaction = result(
        run(
            cli,
            receipts,
            artifact,
            (
                "app",
                "ledger",
                "add",
                "--date",
                journey_year.iso_date(2, 18),
                "--amount",
                "60.50",
                "--direction",
                "OUTGOING",
                "--description",
                "Synthetic ordinary IVA purchase",
                "--classification",
                "BUSINESS",
                "--category-id",
                "material_oficina",
                "--taxable-base",
                "50.00",
                "--iva-rate",
                "0.21",
                "--iva-amount",
                "10.50",
                "--iva-category",
                "domestic_general",
                "--purchase-invoice-evidence-id",
                evidence_id,
                "--source-jurisdiction",
                "ES",
                "--idempotency-key",
                f"iva-acceptance-multirate-purchase-{journey_year.year}-1t",
            ),
            result_keys=("transaction_id",),
        )
    )
    transaction_id = required_id(transaction, "transaction_id")
    run(
        cli,
        receipts,
        artifact,
        (
            "app",
            "ledger",
            "classify",
            transaction_id,
            "--classification",
            "BUSINESS",
            "--deduction-kind",
            "domestic_current",
            "--counterparty-country",
            "ES",
            "--reaffirm",
        ),
        result_keys=(),
    )
    return transaction_id


def add_purchase_invoice(
    *, cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, journey_year: IvaJourneyYear
) -> str:
    """Add the purchase invoice through the CLI and return its invoice id."""
    invoice = result(
        run(
            cli,
            receipts,
            artifact,
            (
                "app",
                "ledger",
                "invoice",
                "add",
                "--kind",
                "received",
                "--counterparty-name",
                "Synthetic supplier SL",
                "--counterparty-nif",
                "B00000281",
                "--invoice-number",
                f"IVA-REC-MULTIRATE-{journey_year.year}-1T",
                "--invoice-date",
                journey_year.iso_date(2, 18),
                "--country-code",
                "ES",
                "--iva-category",
                "domestic_general",
                "--line",
                _invoice_line(
                    description="Synthetic purchase",
                    subtotal=Decimal("50.00"),
                    iva_rate="RATE_21",
                    iva_amount=_PURCHASE_IVA,
                ),
            ),
            result_keys=("invoice_id",),
        )
    )
    return required_id(invoice, "invoice_id")


def _invoice_line(*, description: str, subtotal: Decimal, iva_rate: str, iva_amount: Decimal) -> str:
    return json.dumps(
        {
            "description": description,
            "quantity": "1",
            "unit_price": f"{subtotal:.2f}",
            "subtotal": f"{subtotal:.2f}",
            "iva_rate": iva_rate,
            "iva_amount": f"{iva_amount:.2f}",
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def _assert_reopened_persistence(
    *,
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    transaction_ids: tuple[str, str, str],
    invoice_ids: tuple[str, str],
    issued_invoice_id: str,
    issued_transaction_ids: tuple[str, str],
    evidence_id: str,
) -> tuple[tuple[str, str], tuple[str, str]]:
    ledger = result(run(cli, receipts, artifact, ("app", "ledger", "list", "--all"), result_keys=()))
    invoices = result(run(cli, receipts, artifact, ("app", "ledger", "invoice", "list", "--all"), result_keys=()))
    evidence = result(run(cli, receipts, artifact, ("app", "ledger", "evidence", "list", "--all"), result_keys=()))
    if row_ids(ledger, "transaction_id") != set(transaction_ids):
        raise IvaCliJourneyError("fresh-process ledger readback lost a transaction identity")
    if row_ids(invoices, "invoice_id") != set(invoice_ids):
        raise IvaCliJourneyError("fresh-process invoice readback lost an invoice identity")
    if row_ids(evidence, "evidence_id") != {evidence_id}:
        raise IvaCliJourneyError("fresh-process evidence readback lost the purchase evidence identity")
    issued = result(
        run(
            cli,
            receipts,
            artifact,
            ("app", "ledger", "invoice", "view", issued_invoice_id),
            result_keys=("invoice_id",),
        )
    )
    return _require_issued_invoice_readback(issued, issued_transaction_ids)


def _decimal_field(calculated: Mapping[str, object], casilla_id: str) -> Decimal:
    raw_casillas = calculated.get("casilla_values")
    if not isinstance(raw_casillas, Mapping):
        raise IvaCliJourneyError("Modelo 303 calculate returned no public casilla projection")
    value = raw_casillas.get(casilla_id)
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise IvaCliJourneyError(f"Modelo 303 calculate returned no decimal {casilla_id}") from exc


def _require_rate_observation(
    observations: Mapping[object, object], casilla_id: str, expected: Decimal
) -> RateObservation:
    """Require exact rate value and both legal and source grounding before retaining evidence."""
    raw = observations.get(casilla_id)
    if not isinstance(raw, Mapping):
        raise IvaCliJourneyError(f"Modelo 303 calculate omitted rate-specific observation {casilla_id}")
    try:
        observed = Decimal(str(raw.get("value"))).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise IvaCliJourneyError(f"rate-specific observation {casilla_id} is not decimal") from exc
    if observed != expected:
        raise IvaCliJourneyError(
            f"rate-specific observation mismatch for {casilla_id}: expected {expected:.2f}, got {observed:.2f}"
        )
    legal_refs = raw.get("legal_refs")
    source_refs = raw.get("source_refs")
    if not isinstance(legal_refs, list) or not legal_refs:
        raise IvaCliJourneyError(f"rate-specific observation {casilla_id} has no legal grounding")
    if not isinstance(source_refs, list) or not source_refs:
        raise IvaCliJourneyError(f"rate-specific observation {casilla_id} has no source grounding")
    return RateObservation(
        casilla_id=casilla_id,
        value=f"{observed:.2f}",
        legal_ref_count=len(legal_refs),
        source_ref_count=len(source_refs),
    )


def _rate_observations(*, calculated: Mapping[str, object]) -> tuple[RateObservation, RateObservation, RateObservation]:
    raw_observations = calculated.get("observations")
    if not isinstance(raw_observations, list):
        raise IvaCliJourneyError("Modelo 303 calculate returned no public observations")
    observations = {
        row.get("casilla_id"): row
        for item in raw_observations
        if isinstance(item, Mapping)
        if isinstance((row := cast(Mapping[str, object], item)).get("casilla_id"), str)
    }
    resolved: list[RateObservation] = []
    for casilla_id, expected in _RATE_OBSERVATIONS:
        resolved.append(_require_rate_observation(observations, casilla_id, expected))
    return cast(tuple[RateObservation, RateObservation, RateObservation], tuple(resolved))


__all__ = ["IvaMultirateCliJourneyReceipt", "RateObservation", "run_iva_multirate_cli_journey"]
