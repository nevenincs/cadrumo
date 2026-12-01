"""Installation act that verifies a file an operator holds: a calculation report.

The handler calls the application function the matching command-line verb
calls, on the same bytes, and answers with a projection of the verdict. The
projections exist because the verification models load the tax registry, which
a process that only connects to the runtime must not import. Nothing here opens
a profile, and nothing here contacts the tax agency.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from cadrumo.core.hex import HEX_PATTERN_64
from cadrumo_client.contracts.installation_requests import (
    ReportVerifyDocumentReply,
    ReportVerifyDocumentRequest,
)

if TYPE_CHECKING:
    from cadrumo.application.modelo.calculation_report_verification import CalculationSummaryVerification

    from .installation_composition import InstallationActRegistry
    from .installation_door import InstallationActExchange

_TRUSTED_KEY_INVALID = "a trusted signing key is 64 hexadecimal characters"


def _report_verification_document(path: str, verification: CalculationSummaryVerification) -> dict[str, object]:
    return {
        "operation": "modelo.work.report_verify",
        "path": path,
        "outcome": verification.outcome.value,
        "store_checked": verification.store_checked,
        "reasons": [reason.value for reason in verification.reasons],
        "checks": [
            {
                "check": row.check.value,
                "layer": row.layer.value,
                "reason": None if row.reason is None else row.reason.value,
                "detail": row.detail,
                "refuses": row.refuses,
            }
            for row in verification.checks
        ],
        "calculation_revision_id": verification.calculation_revision_id,
        "report_sha256": verification.report_sha256,
        "statement_sha256": verification.statement_sha256,
        "signing_key_fingerprint": verification.signing_key_fingerprint,
    }


def serve_report_verify_document(
    request: ReportVerifyDocumentRequest, exchange: InstallationActExchange
) -> ReportVerifyDocumentReply:
    """Check a calculation summary by its own bytes, tracing it to no profile."""
    from cadrumo.adapters.outbound.calculation_summary_pdf.summary_reading import read_calculation_summary_pdf
    from cadrumo.application.modelo.calculation_report_verification import verify_calculation_summary
    from cadrumo.application.modelo.calculation_summary_pdf_ports import CalculationSummaryPdfUnreadableError
    from cadrumo.application.modelo.review_package_signing import ReviewPackageSigningError

    trusted_public_key_hex = None if request.trusted_key is None else request.trusted_key.strip().lower()
    if trusted_public_key_hex is not None and not re.fullmatch(HEX_PATTERN_64, trusted_public_key_hex):
        raise ReviewPackageSigningError(_TRUSTED_KEY_INVALID, context={"detail": _TRUSTED_KEY_INVALID})
    try:
        payload = Path(request.path).read_bytes()
    except OSError as error:
        raise CalculationSummaryPdfUnreadableError(
            translated_message="application.modelo.errors.calculation_summary_pdf_unreadable",
            context={"error_type": type(error).__name__},
        ) from error
    verification = verify_calculation_summary(
        payload, reader=read_calculation_summary_pdf, trusted_public_key_hex=trusted_public_key_hex
    )
    return exchange.reply(ReportVerifyDocumentReply, **_report_verification_document(request.path, verification))


def register_artefact_acts(registry: InstallationActRegistry) -> None:
    """Serve the file-verification act on ``registry``."""
    registry.register(ReportVerifyDocumentRequest, serve_report_verify_document)
