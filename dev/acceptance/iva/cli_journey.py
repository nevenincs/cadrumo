"""Exercise one ordinary 1T Modelo 303 path through installed CLI commands.

The journey deliberately owns no repository or product fixture.  It makes each
write through the installed ``aeat`` command, retains only a sanitized command
receipt, and independently checks the one expected IVA result.  The filing
year is explicit; every date and synthetic reference is derived from it.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from contextlib import AbstractContextManager, ExitStack
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Final, cast

from cadrumo.core.hashing import sha256_hex
from cadrumo.domain.calculations.registry.authority import IndexedRegistryAuthority
from cadrumo.domain.calculations.registry.authority_store import AUTHORITY_DESCRIPTOR_FILENAME
from cadrumo.domain.calculations.registry.export import resolve_export_layout
from cadrumo.domain.calculations.registry.export_parse import parse_export_payload
from cadrumo.tests.pdf_fixtures import text_pdf_bytes
from dev.acceptance.installed_cli import (
    CommandEvidence,
    InstalledCli,
    InstalledCliError,
    authority_generation,
    profile_create_args,
)

from .filing_year import IvaJourneyYear, require_journey_year, require_m303_developer_header_positions

_PERIOD: Final = "1T"
_SALE_IVA: Final = Decimal("21.00")
_PURCHASE_IVA: Final = Decimal("10.50")
_EXPECTED_RESULT: Final = _SALE_IVA - _PURCHASE_IVA
_PRIVATE_ARTIFACT_PLACEHOLDER: Final = "<synthetic-purchase-artifact>"
_EXPORT_ARTIFACT_PLACEHOLDER: Final = "<local-m303-export-artifact>"
_DEVELOPMENT_MOCK_PROGRAM_IDENTIFIER: Final = b"0000"
_DEVELOPMENT_MOCK_DEVELOPER_TAX_ID: Final = b"X0000000T"
_AUTHORITY_GENERATION: Final = authority_generation


def _require_ordinary_calculation(
    reopened: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, work_unit_id: str
) -> tuple[str, Decimal]:
    """Require ordinary calculation."""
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
    revision_id = required_id(calculated, "calculation_revision_id")
    casillas_raw = calculated.get("casilla_values")
    if not isinstance(casillas_raw, dict):
        raise IvaCliJourneyError("Modelo 303 calculate returned no public casilla projection")
    casillas = cast(dict[str, object], casillas_raw)
    raw_resultado = casillas.get("iva.resultado")
    try:
        iva_resultado = Decimal(str(raw_resultado)).quantize(Decimal("0.01"))
    except Exception as exc:  # Decimal exposes several public parse exceptions.
        raise IvaCliJourneyError("Modelo 303 calculate returned no decimal iva.resultado") from exc
    if iva_resultado != _EXPECTED_RESULT:
        raise IvaCliJourneyError(
            f"independent IVA oracle mismatch: expected {_EXPECTED_RESULT:.2f}, got {iva_resultado:.2f}"
        )
    return revision_id, iva_resultado


class IvaCliJourneyError(RuntimeError):
    """A public IVA command refused before the acceptance path completed."""


@dataclass(frozen=True, slots=True)
class SanitizedCommandReceipt:
    """One exact installed invocation with private local input paths removed."""

    argv: tuple[str, ...]
    returncode: int
    status: str
    notice_codes: tuple[str, ...]
    result_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IvaM303CliJourneyReceipt:
    """Minimal durable evidence of the public ordinary-M303 calculation path."""

    schema_version: str
    filing_year: int
    executable: str
    executable_sha256: str
    source_identity: str
    package_identity: str
    authority_generation: str
    authority_descriptor_sha256: str
    storage_root: str
    purchase_artifact: str
    transaction_ids: tuple[str, str]
    invoice_ids: tuple[str, str]
    evidence_id: str
    work_unit_id: str
    calculation_revision_id: str
    iva_resultado: str
    verification_report_id: str
    verification_status: str
    verification_granted: bool
    export_status: str
    export_artifact: str
    export_size: int
    export_sha256: str
    export_layout_id: str
    export_parser_verdict: str
    exported_iva_resultado: str
    local_export_only: bool
    export_software_identity_grade: str
    developer_header_record: str
    commands: tuple[SanitizedCommandReceipt, ...]

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe receipt without financial source bytes or secrets."""
        return cast(dict[str, object], asdict(self))


def run_iva_m303_cli_journey(
    *,
    executable: Path,
    authority_root: Path,
    storage_root: Path,
    artifact_root: Path,
    year: int,
    cli_argument_prefix: tuple[str, ...] = (),
    runtime_scope: AbstractContextManager[object] | None = None,
) -> IvaM303CliJourneyReceipt:
    """Capture and calculate the smallest truthful ordinary ``year``/1T IVA case.

    Enter a supplied runtime scope only after validating and creating the fresh
    store, and retain it through both readback and export CLI reopens.

    Raises:
        IvaFilingYearUnsupportedError: Before any side effect, when the published
            authority has no Modelo 303 1T revision authored for ``year``, or its
            record design is not one whose developer-header positions the journey holds.
    """
    journey_year = require_journey_year(authority_root=authority_root, year=year, coordinates=(("303", _PERIOD),))
    developer_header_positions = require_m303_developer_header_positions(journey_year, period=_PERIOD)
    if storage_root.exists() and any(storage_root.iterdir()):
        raise IvaCliJourneyError(f"storage root must be fresh and empty: {storage_root}")
    storage_root.mkdir(parents=True, exist_ok=True)
    with ExitStack() as resources:
        if runtime_scope is not None:
            resources.enter_context(runtime_scope)
        artifact_root.mkdir(parents=True, exist_ok=True)
        artifact = artifact_root / "synthetic-purchase.pdf"
        artifact.write_bytes(text_pdf_bytes(("synthetic acceptance purchase evidence",)))

        cli = InstalledCli(
            executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=secrets.token_urlsafe(32),
            cli_argument_prefix=cli_argument_prefix,
        )
        receipts: list[SanitizedCommandReceipt] = []
        _create_ordinary_profile(cli, receipts, artifact, year)

        evidence = result(
            run(
                cli,
                receipts,
                artifact,
                ("app", "ledger", "evidence", "add", str(artifact), "--supplier", "Synthetic supplier SL"),
                result_keys=("evidence_id",),
            )
        )
        evidence_id = required_id(evidence, "evidence_id")

        sale_transaction_id, sale_invoice_id = _capture_ordinary_sale(cli, receipts, artifact, journey_year, year)

        purchase_transaction_id, purchase_invoice_id = _capture_ordinary_purchase(
            cli, receipts, artifact, journey_year, year, evidence_id
        )

        reopened = InstalledCli(
            cli.executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=cli.passphrase,
            cli_argument_prefix=cli.cli_argument_prefix,
        )
        _assert_reopened_identities(
            cli=reopened,
            receipts=receipts,
            artifact=artifact,
            transaction_ids=(sale_transaction_id, purchase_transaction_id),
            invoice_ids=(sale_invoice_id, purchase_invoice_id),
            evidence_id=evidence_id,
        )

        work_unit_id = _create_ordinary_work(reopened, receipts, artifact, year)
        revision_id, iva_resultado = _require_ordinary_calculation(reopened, receipts, artifact, work_unit_id)

        export_cli = InstalledCli(
            cli.executable,
            storage_root=storage_root,
            authority_root=authority_root,
            passphrase=cli.passphrase,
            cli_argument_prefix=cli.cli_argument_prefix,
        )
        verification = result(
            run(
                export_cli,
                receipts,
                artifact,
                ("app", "modelo", "work", "verify", revision_id),
                result_keys=("verification_report_id", "calculation_revision_id"),
            )
        )
        verification_report_id = required_id(verification, "verification_report_id")
        verification_status = required_text(verification, "completeness_status")
        if verification.get("calculation_revision_id") != revision_id:
            raise IvaCliJourneyError("Modelo 303 verify returned a different calculation revision")
        if verification.get("granted_verificado_completo") is not True:
            raise IvaCliJourneyError(
                "Modelo 303 verify did not grant complete verification: "
                f"status={verification_status}; findings={verification.get('finding_count')}"
            )

        payload, software_identity_grade, export_layout_id, parsed_resultado = _export_ordinary_quarter(
            export_cli,
            receipts,
            artifact,
            artifact_root,
            year,
            work_unit_id,
            revision_id,
            developer_header_positions,
            authority_root,
            journey_year,
        )

        descriptor = authority_root.resolve(strict=True) / AUTHORITY_DESCRIPTOR_FILENAME
        return IvaM303CliJourneyReceipt(
            schema_version="iva-01-installed-cli-journey-v3",
            filing_year=year,
            executable=str(cli.executable),
            executable_sha256=sha256_path(cli.executable),
            source_identity=checkout_source_identity(),
            package_identity=installed_package_identity(),
            authority_generation=_AUTHORITY_GENERATION(authority_root),
            authority_descriptor_sha256=sha256_path(descriptor),
            storage_root=str(storage_root.resolve()),
            purchase_artifact=_PRIVATE_ARTIFACT_PLACEHOLDER,
            transaction_ids=(sale_transaction_id, purchase_transaction_id),
            invoice_ids=(sale_invoice_id, purchase_invoice_id),
            evidence_id=evidence_id,
            work_unit_id=work_unit_id,
            calculation_revision_id=revision_id,
            iva_resultado=f"{iva_resultado:.2f}",
            verification_report_id=verification_report_id,
            verification_status=verification_status,
            verification_granted=True,
            export_status="verified_exported",
            export_artifact=_EXPORT_ARTIFACT_PLACEHOLDER,
            export_size=len(payload),
            export_sha256=sha256_hex(payload),
            export_layout_id=export_layout_id,
            export_parser_verdict="canonical_export_parser_verified",
            exported_iva_resultado=f"{parsed_resultado:.2f}",
            local_export_only=True,
            export_software_identity_grade=software_identity_grade,
            developer_header_record=developer_header_positions[0],
            commands=tuple(receipts),
        )


def _create_ordinary_work(
    reopened: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, year: int
) -> str:
    """Seed the explicit zero opening wallet and create the ordinary first-quarter work unit."""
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
    return work_unit_id


def _export_ordinary_quarter(
    export_cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    artifact_root: Path,
    year: int,
    work_unit_id: str,
    revision_id: str,
    developer_header_positions: tuple[str, str, str],
    authority_root: Path,
    journey_year: IvaJourneyYear,
) -> tuple[bytes, str, str, Decimal]:
    """Export locally and independently validate the header and parsed IVA result."""
    export_artifact = artifact_root / f"m303-{year}-1t.fichero-boe"
    export_document = run(
        export_cli,
        receipts,
        artifact,
        ("app", "modelo", "export", work_unit_id, "--output", str(export_artifact)),
        result_keys=("work_unit_id", "calculation_revision_id", "file_sha256"),
        redacted_paths={export_artifact: _EXPORT_ARTIFACT_PLACEHOLDER},
    )
    exported = result(export_document)
    _require_export_receipt(
        exported=exported,
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        artifact=export_artifact,
    )
    payload = export_artifact.read_bytes()
    if not payload:
        raise IvaCliJourneyError("Modelo 303 export wrote an empty artifact")
    software_identity_grade = str(exported.get("software_identity_grade"))
    if software_identity_grade != "development_mock":
        raise IvaCliJourneyError(f"Modelo 303 export reported software identity grade {software_identity_grade!r}")
    _require_developer_header(payload, developer_header_positions)
    export_layout_id, parsed_resultado = _parse_exported_iva_resultado(
        authority_root=authority_root,
        journey_year=journey_year,
        payload=payload,
    )
    if parsed_resultado != _EXPECTED_RESULT:
        raise IvaCliJourneyError(
            f"canonical export IVA result mismatch: expected {_EXPECTED_RESULT:.2f}, got {parsed_resultado:.2f}"
        )

    return payload, software_identity_grade, export_layout_id, parsed_resultado


def _create_ordinary_profile(
    cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, year: int
) -> None:
    """Perform this ordinary IVA capture phase through the installed command boundary."""
    profile_start = len(cli.commands)
    try:
        cli.create_profile(year=year)
    except InstalledCliError as exc:
        raise IvaCliJourneyError("config profile create refused") from exc
    profile_commands = cli.commands[profile_start:]
    if len(profile_commands) != 2:
        raise IvaCliJourneyError("profile setup did not produce its two public command receipts")
    receipts.extend(
        (
            command_receipt(
                args=profile_create_args(year),
                evidence=profile_commands[0],
                artifact=artifact,
                result_ids=(),
                cli_argument_prefix=cli.cli_argument_prefix,
            ),
            command_receipt(
                args=("config", "profile", "complete-setup"),
                evidence=profile_commands[1],
                artifact=artifact,
                result_ids=(),
                cli_argument_prefix=cli.cli_argument_prefix,
            ),
        )
    )


def _capture_ordinary_sale(
    cli: InstalledCli, receipts: list[SanitizedCommandReceipt], artifact: Path, journey_year: IvaJourneyYear, year: int
) -> tuple[str, str]:
    """Perform this ordinary IVA capture phase through the installed command boundary."""
    sale_transaction = result(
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
                "121.00",
                "--direction",
                "INCOMING",
                "--description",
                "Synthetic ordinary IVA sale",
                "--classification",
                "BUSINESS",
                "--taxable-base",
                "100.00",
                "--iva-rate",
                "0.21",
                "--iva-amount",
                "21.00",
                "--iva-category",
                "domestic_general",
                "--source-jurisdiction",
                "ES",
                "--idempotency-key",
                f"iva-acceptance-sale-{year}-1t",
            ),
            result_keys=("transaction_id",),
        )
    )
    sale_transaction_id = required_id(sale_transaction, "transaction_id")
    sale_invoice = result(
        run(
            cli,
            receipts,
            artifact,
            invoice_add_args(
                kind="issued",
                counterparty_name="Synthetic client SL",
                counterparty_nif="B00000281",
                invoice_number=f"IVA-ISS-{year}-1T",
                invoice_date=journey_year.iso_date(2, 15),
                iva_category="domestic_general",
                line=invoice_line(description="Synthetic sale", subtotal="100.00", iva_amount="21.00"),
            ),
            result_keys=("invoice_id",),
        )
    )
    sale_invoice_id = required_id(sale_invoice, "invoice_id")
    run(
        cli,
        receipts,
        artifact,
        ("app", "ledger", "link", sale_transaction_id, "--invoice-id", sale_invoice_id),
        result_keys=(),
    )

    return sale_transaction_id, sale_invoice_id


def _capture_ordinary_purchase(
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    journey_year: IvaJourneyYear,
    year: int,
    evidence_id: str,
) -> tuple[str, str]:
    """Perform this ordinary IVA capture phase through the installed command boundary."""
    purchase_transaction = result(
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
                f"iva-acceptance-purchase-{year}-1t",
            ),
            result_keys=("transaction_id",),
        )
    )
    purchase_transaction_id = required_id(purchase_transaction, "transaction_id")
    run(
        cli,
        receipts,
        artifact,
        (
            "app",
            "ledger",
            "classify",
            purchase_transaction_id,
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
    purchase_invoice = result(
        run(
            cli,
            receipts,
            artifact,
            invoice_add_args(
                kind="received",
                counterparty_name="Synthetic supplier SL",
                counterparty_nif="B00000281",
                invoice_number=f"IVA-REC-{year}-1T",
                invoice_date=journey_year.iso_date(2, 15),
                iva_category="domestic_general",
                line=invoice_line(description="Synthetic purchase", subtotal="50.00", iva_amount="10.50"),
            ),
            result_keys=("invoice_id",),
        )
    )
    purchase_invoice_id = required_id(purchase_invoice, "invoice_id")
    run(
        cli,
        receipts,
        artifact,
        ("app", "ledger", "link", purchase_transaction_id, "--invoice-id", purchase_invoice_id),
        result_keys=(),
    )

    return purchase_transaction_id, purchase_invoice_id


def invoice_add_args(
    *,
    kind: str,
    counterparty_name: str,
    counterparty_nif: str,
    invoice_number: str,
    invoice_date: str,
    iva_category: str,
    line: str,
) -> tuple[str, ...]:
    """Build the argv for adding a ledger invoice through the public CLI."""
    return (
        "app",
        "ledger",
        "invoice",
        "add",
        "--kind",
        kind,
        "--counterparty-name",
        counterparty_name,
        "--counterparty-nif",
        counterparty_nif,
        "--invoice-number",
        invoice_number,
        "--invoice-date",
        invoice_date,
        "--country-code",
        "ES",
        "--iva-category",
        iva_category,
        "--line",
        line,
    )


def invoice_line(*, description: str, subtotal: str, iva_amount: str) -> str:
    """Serialize one synthetic 21 percent IVA invoice line as compact sorted JSON."""
    return json.dumps(
        {
            "description": description,
            "quantity": "1",
            "unit_price": subtotal,
            "subtotal": subtotal,
            "iva_rate": "RATE_21",
            "iva_amount": iva_amount,
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def _assert_reopened_identities(
    *,
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    transaction_ids: tuple[str, str],
    invoice_ids: tuple[str, str],
    evidence_id: str,
) -> None:
    ledger = result(run(cli, receipts, artifact, ("app", "ledger", "list", "--all"), result_keys=()))
    invoices = result(run(cli, receipts, artifact, ("app", "ledger", "invoice", "list", "--all"), result_keys=()))
    evidence = result(run(cli, receipts, artifact, ("app", "ledger", "evidence", "list", "--all"), result_keys=()))
    if row_ids(ledger, "transaction_id") != set(transaction_ids):
        raise IvaCliJourneyError("fresh-process ledger readback lost a transaction identity")
    if row_ids(invoices, "invoice_id") != set(invoice_ids):
        raise IvaCliJourneyError("fresh-process invoice readback lost an invoice identity")
    if row_ids(evidence, "evidence_id") != {evidence_id}:
        raise IvaCliJourneyError("fresh-process evidence readback lost the purchase evidence identity")


def row_ids(payload: dict[str, object], key: str) -> set[str]:
    """Collect the string values of a key across the rows of a public list result."""
    rows_raw = payload.get("items")
    if not isinstance(rows_raw, list):
        raise IvaCliJourneyError(f"public list returned no rows for {key}")
    rows = cast(list[object], rows_raw)
    resolved: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        value = cast(Mapping[str, object], row).get(key)
        if isinstance(value, str):
            resolved.add(value)
    return resolved


def run(
    cli: InstalledCli,
    receipts: list[SanitizedCommandReceipt],
    artifact: Path,
    args: tuple[str, ...],
    *,
    result_keys: tuple[str, ...],
    redacted_paths: Mapping[Path, str] | None = None,
) -> dict[str, object]:
    """Run one public command and retain a strict, sanitized receipt only."""
    document = cli.run(args, allow_error=True)
    evidence = cli.commands[-1]
    result = cast(object, document.get("result"))
    result_mapping = _object_mapping(result)
    result_ids = tuple(str(value) for key in result_keys if isinstance((value := result_mapping.get(key)), str))
    receipts.append(
        command_receipt(
            args=args,
            evidence=evidence,
            artifact=artifact,
            result_ids=result_ids,
            redacted_paths=redacted_paths,
            cli_argument_prefix=cli.cli_argument_prefix,
        )
    )
    if evidence.returncode != 0:
        error = cast(object, document.get("error"))
        error_mapping = _object_mapping(error)
        code = error_mapping.get("code")
        message = error_mapping.get("message")
        raise IvaCliJourneyError(
            "public command refused: "
            f"{' '.join(_sanitize_argv(args, artifact, redacted_paths))}; code={code}; message={message}"
        )
    return cast(dict[str, object], document)


def _require_developer_header(payload: bytes, positions: tuple[str, str, str]) -> None:
    """Refuse unless the official developer-header bytes carry the all-zero development identity."""
    record, program_span, developer_span = positions
    envelope_start = payload.find(b"<T303")
    if envelope_start < 0:
        raise IvaCliJourneyError(f"Modelo 303 export carries no {record} envelope prefix")
    for span, expected in (
        (program_span, _DEVELOPMENT_MOCK_PROGRAM_IDENTIFIER),
        (developer_span, _DEVELOPMENT_MOCK_DEVELOPER_TAX_ID),
    ):
        first, last = (int(bound) for bound in span.split("-"))
        observed = payload[envelope_start + first - 1 : envelope_start + last]
        if observed != expected:
            raise IvaCliJourneyError(f"{record} bytes {span} carry {observed!r}, not the development identity")


def command_receipt(
    *,
    args: tuple[str, ...],
    evidence: CommandEvidence,
    artifact: Path,
    result_ids: tuple[str, ...],
    redacted_paths: Mapping[Path, str] | None = None,
    cli_argument_prefix: tuple[str, ...] = (),
) -> SanitizedCommandReceipt:
    """Build a sanitized receipt for one CLI command, redacting artifact paths in its argv."""
    return SanitizedCommandReceipt(
        argv=(*cli_argument_prefix, "--format", "json", *_sanitize_argv(args, artifact, redacted_paths)),
        returncode=int(evidence.returncode),
        status=str(evidence.status),
        notice_codes=tuple(evidence.notice_codes),
        result_ids=result_ids,
    )


def _sanitize_argv(
    args: tuple[str, ...],
    artifact: Path,
    redacted_paths: Mapping[Path, str] | None = None,
) -> tuple[str, ...]:
    replacements = {str(artifact.resolve()): _PRIVATE_ARTIFACT_PLACEHOLDER}
    if redacted_paths is not None:
        replacements.update({str(path.resolve()): placeholder for path, placeholder in redacted_paths.items()})
    return tuple(replacements.get(value, value) for value in args)


def result(document: dict[str, object]) -> dict[str, object]:
    """Return the object result of a public command document or refuse when it has none."""
    result = document.get("result")
    if not isinstance(result, dict):
        raise IvaCliJourneyError("public command returned no object result")
    return cast(dict[str, object], result)


def _require_export_receipt(
    *,
    exported: Mapping[str, object],
    work_unit_id: str,
    calculation_revision_id: str,
    artifact: Path,
) -> None:
    """Bind the command receipt to the local artifact before parsing its bytes."""
    if exported.get("work_unit_id") != work_unit_id:
        raise IvaCliJourneyError("Modelo 303 export returned a different work unit")
    if exported.get("calculation_revision_id") != calculation_revision_id:
        raise IvaCliJourneyError("Modelo 303 export returned a different calculation revision")
    if not artifact.is_file():
        raise IvaCliJourneyError("Modelo 303 export reported success without an artifact")
    size = exported.get("byte_size")
    if not isinstance(size, int) or size != artifact.stat().st_size:
        raise IvaCliJourneyError("Modelo 303 export byte-size receipt does not match its artifact")
    sha256 = exported.get("file_sha256")
    if not isinstance(sha256, str) or sha256 != sha256_path(artifact):
        raise IvaCliJourneyError("Modelo 303 export digest receipt does not match its artifact")


def _parse_exported_iva_resultado(
    *, authority_root: Path, journey_year: IvaJourneyYear, payload: bytes
) -> tuple[str, Decimal]:
    """Read the selected official M303 layout and its semantic IVA result field."""
    descriptor = authority_root.resolve(strict=True) / AUTHORITY_DESCRIPTOR_FILENAME
    try:
        authority = IndexedRegistryAuthority(descriptor)
        with authority.operation() as operation:
            snapshot = operation.snapshot("303", filing_year=journey_year.year, period=_PERIOD)
            layout = resolve_export_layout(snapshot).layout
        parsed = parse_export_payload(layout, payload)
    except Exception as exc:
        raise IvaCliJourneyError(f"canonical Modelo 303 export parser refused: {type(exc).__name__}") from exc
    values: set[Decimal] = set()
    for field in parsed.casillas:
        if str(field.casilla_id) != "iva.resultado":
            continue
        try:
            values.add(Decimal(str(field.value)).quantize(Decimal("0.01")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise IvaCliJourneyError("canonical export iva.resultado is not decimal") from exc
    if len(values) != 1:
        raise IvaCliJourneyError("canonical export has no unambiguous iva.resultado field")
    return str(parsed.layout_id), values.pop()


def _object_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return cast(Mapping[str, object], {})
    return cast(Mapping[str, object], value)


def required_id(payload: dict[str, object], key: str) -> str:
    """Return the non-empty string id stored under a key or refuse when absent."""
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise IvaCliJourneyError(f"public command returned no {key}")
    return value


def required_text(payload: Mapping[str, object], key: str) -> str:
    """Return the non-empty string stored under a key or refuse when absent."""
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise IvaCliJourneyError(f"public command returned no {key}")
    return value


def sha256_path(path: Path) -> str:
    """Return the SHA-256 hex digest of a file's bytes."""
    return sha256_hex(path.read_bytes())


def checkout_source_identity() -> str:
    """Resolve the checked-out source commit identity by reading the repository HEAD."""
    root = Path(__file__).resolve().parents[3]
    dot_git = root / ".git"
    if dot_git.is_file():
        raw = dot_git.read_text(encoding="utf-8").strip()
        if raw.startswith("gitdir: "):
            dot_git = (root / raw.removeprefix("gitdir: ").strip()).resolve()
    head = (dot_git / "HEAD").read_text(encoding="utf-8").strip()
    if head.startswith("ref: "):
        ref = head.removeprefix("ref: ")
        resolved = dot_git / ref
        if resolved.is_file():
            head = resolved.read_text(encoding="utf-8").strip()
    return head


def installed_package_identity() -> str:
    """Return the installed cadrumo distribution name and version or refuse when unavailable."""
    try:
        return f"cadrumo=={version('cadrumo')}"
    except PackageNotFoundError as exc:
        raise IvaCliJourneyError("installed executable has no cadrumo distribution metadata") from exc


__all__ = ["IvaCliJourneyError", "IvaM303CliJourneyReceipt", "run_iva_m303_cli_journey"]
