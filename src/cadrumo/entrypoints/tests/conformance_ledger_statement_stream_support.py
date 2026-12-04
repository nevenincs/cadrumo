"""Composed-supervisor scenario for protected statement preview."""

from __future__ import annotations

from datetime import date

from ...application.ledger.import_operation import LedgerImportStreamRequest
from ...application.ledger.import_stream_operation import LedgerImportStreamProjection
from ...application.operations.secret_submission import LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID
from ...core.hashing import sha256_hex
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .conformance_family_contract import (
    ConformanceFamily,
    ConformanceFamilyContext,
    ConformancePreparation,
    RegisteredExecutorConformanceCase,
)


def _prepare(context: ConformanceFamilyContext) -> ConformancePreparation:
    booked = date(context.operation.supported_filing_years().horizon, 3, 19).isoformat()
    content = f"Fecha;Concepto;Importe;Moneda\n{booked};Synthetic private statement;19,25;EUR\n".encode()
    return ConformancePreparation(
        subject_ref=profile_operation_subject(str(context.profile_id)),
        request=LedgerImportStreamRequest(profile_id=context.profile_id),
        secret=content,
        expected_result=LedgerImportStreamProjection(
            profile_id=context.profile_id,
            rows=1,
            imported=1,
            skipped=0,
            likely_duplicates=0,
            dry_run=True,
            source_sha256=sha256_hex(content),
        ),
    )


LEDGER_STATEMENT_STREAM_CONFORMANCE_FAMILY = ConformanceFamily(
    cases=(
        RegisteredExecutorConformanceCase(
            LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
            OperationTerminalCondition.SUCCEEDED,
            OperationEffect.NONE,
            (LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,),
        ),
    ),
    prepare=_prepare,
)
