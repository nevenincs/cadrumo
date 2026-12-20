"""Batch forms of ledger exclude, link and attach over real encrypted custody."""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.action_ports import LedgerActionPorts
from cadrumo.application.ledger.models import LedgerSourceImportCommand
from cadrumo.application.ledger.row_batch_contracts import (
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
    LedgerAttachBatchRequest,
    LedgerExcludeBatchRequest,
    LedgerLinkBatchRequest,
    LedgerRowBatchOperationId,
    LedgerRowBatchRowResult,
)
from cadrumo.application.ledger.row_batch_operation import LedgerRowBatchRun
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.service import AttachmentBytesContent, AttachmentIngestionRequest, add_attachment
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.enums import BusinessClassification
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    import_ledger_source,
    persist_verified_revision_citing_transaction,
    purchase_invoice,
    repositories,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID(BUCKET_ID)
_MISSING_ID = "f" * 64


@contextmanager
def _ports(secure_objects: SecureObjectRepository) -> Generator[LedgerActionPorts]:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        invoice_repository=InvoiceCatalogueRepository(objects=secure_objects),
        work_unit_repository=WorkUnitCatalogueRepository(objects=secure_objects),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
    ) as ports:
        yield ports


def _import_rows(
    secure_objects: SecureObjectRepository, tmp_path: Path, count: int, *, operation: PinnedAuthorityOperation
) -> list[dict[str, str]]:
    """Import ``count`` outgoing rows and name each with the ``modified_at`` it is seen with."""
    transaction_repository, event_repository = repositories(secure_objects)
    statement = tmp_path / "rows.csv"
    lines = ["Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID"]
    lines.extend(f"{_HORIZON}-04-15,Vendor {i},Reference {i},-{i + 1}.00,EUR,row-batch-{i:05d}" for i in range(count))
    statement.write_text("\n".join(lines) + "\n", encoding="utf-8")
    import_ledger_source(
        LedgerSourceImportCommand(bucket_id=BUCKET_ID, path=statement, provider="csv", actor="operator-A"),
        ports=build_ledger_import_ports(),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        operation=operation,
    )
    catalogue = every_transaction(transaction_repository, operation=operation)
    return [
        {"transaction_id": row.transaction_id, "expected_modified_at": row.modified_at.isoformat()}
        for row in sorted(catalogue.transactions.values(), key=lambda row: row.transaction_id)
    ]


def _run(
    operation_id: LedgerRowBatchOperationId,
    payload: LedgerExcludeBatchRequest | LedgerLinkBatchRequest | LedgerAttachBatchRequest,
    ports: LedgerActionPorts,
) -> tuple[LedgerRowBatchRowResult, ...]:
    run = LedgerRowBatchRun(operation_id=operation_id, payload=payload, ports=ports, actor="operator-A")
    return run.run()


def test_exclude_batch_answers_every_row_and_writes_only_the_seen_active_rows(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    seen = _import_rows(secure_objects, tmp_path, 4, operation=operation)
    stale = {**seen[1], "expected_modified_at": datetime(_HORIZON - 6, 1, 1, tzinfo=UTC).isoformat()}
    persist_verified_revision_citing_transaction(
        secure_objects, transaction_id=seen[2]["transaction_id"], operation=operation
    )
    rows = (seen[0], stale, seen[2], {**seen[0], "transaction_id": _MISSING_ID}, seen[3])
    payload = LedgerExcludeBatchRequest.model_validate({"profile_id": _PROFILE, "rows": rows, "reason": "not filing"})

    with _ports(secure_objects) as ports:
        first = _run(LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID, payload, ports)
        catalogue = every_transaction(ports.transaction_repository, operation=operation)

    assert [(row.outcome, row.cause) for row in first] == [
        ("applied", None),
        ("conflict", "changed_since_seen"),
        ("refused", "sealed"),
        ("conflict", "not_found"),
        ("applied", None),
    ]
    assert first[2].messages
    excluded = {
        txid
        for txid, row in catalogue.transactions.items()
        if row.business_classification is BusinessClassification.REVIEWED_EXCLUDED
    }
    assert excluded == {seen[0]["transaction_id"], seen[3]["transaction_id"]}

    replay = LedgerExcludeBatchRequest.model_validate(
        {
            "profile_id": _PROFILE,
            "rows": (
                {
                    **seen[0],
                    "expected_modified_at": catalogue.transactions[seen[0]["transaction_id"]].modified_at.isoformat(),
                },
            ),
        }
    )
    with _ports(secure_objects) as ports:
        (again,) = _run(LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID, replay, ports)
    assert again.outcome == "unchanged"


def test_link_and_attach_batches_write_each_row_through_the_single_actions(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    seen = _import_rows(secure_objects, tmp_path, 2, operation=operation)
    invoice = purchase_invoice()
    InvoiceCatalogueRepository(objects=secure_objects).save(build_invoice_catalogue((invoice,)), operation=operation)
    link = LedgerLinkBatchRequest.model_validate(
        {
            "profile_id": _PROFILE,
            "rows": (
                {**seen[0], "invoice_id": invoice.invoice_id},
                {**seen[1], "invoice_id": _MISSING_ID},
            ),
        }
    )
    with _ports(secure_objects) as ports:
        linked = _run(LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID, link, ports)
        attachments = {row["transaction_id"]: _attachment(ports, index) for index, row in enumerate(seen)}
        current = every_transaction(ports.transaction_repository, operation=operation)
        attach = LedgerAttachBatchRequest.model_validate(
            {
                "profile_id": _PROFILE,
                "rows": tuple(
                    {
                        "transaction_id": txid,
                        "expected_modified_at": current.transactions[txid].modified_at.isoformat(),
                        "attachment_ids": (attachment,),
                    }
                    for txid, attachment in attachments.items()
                ),
            }
        )
        attached = _run(LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID, attach, ports)
        stored = every_transaction(ports.transaction_repository, operation=operation)

    assert [(row.outcome, row.cause) for row in linked] == [("applied", None), ("refused", "invalid")]
    assert stored.transactions[seen[0]["transaction_id"]].invoice_id == invoice.invoice_id
    assert [row.outcome for row in attached] == ["applied", "applied"]
    assert all(attachments[txid] in row.attachment_ids for txid, row in stored.transactions.items())


def _attachment(ports: LedgerActionPorts, index: int) -> str:
    stored = add_attachment(
        ports.attachment_store,
        content=AttachmentBytesContent(
            data=f"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n% row {index}\ntrailer<</Root 1 0 R>>\n%%EOF\n".encode()
        ),
        request=AttachmentIngestionRequest(
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.INLINE,
            source_reference=f"row-batch-test-{index}",
            mime_type="application/pdf",
            captured_at=datetime(_HORIZON, 5, 4, 9, 0, tzinfo=UTC),
            bucket_id=BUCKET_ID,
            captured_by="operator-A",
            source_command="row batch test seed",
        ),
    )
    return stored.attachment_id


def _invoice_numbered(index: int) -> Invoice:
    """Return the purchase invoice under its own number, so each is a distinct stored invoice."""
    values = purchase_invoice().model_dump(exclude={"invoice_id"})
    values["invoice_number"] = f"P-2026-{index:05d}"
    return Invoice.model_validate(values)


@pytest.mark.perf
def test_one_thousand_row_batches_are_timed_per_form(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    seen = _import_rows(secure_objects, tmp_path, 1000, operation=operation)
    invoices = tuple(_invoice_numbered(index) for index in range(len(seen)))
    InvoiceCatalogueRepository(objects=secure_objects).save(build_invoice_catalogue(invoices), operation=operation)
    timings: dict[str, float] = {}
    with _ports(secure_objects) as ports:
        started = time.perf_counter()
        linked = _run(
            LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
            LedgerLinkBatchRequest.model_validate(
                {
                    "profile_id": _PROFILE,
                    "rows": tuple(
                        {**row, "invoice_id": invoice.invoice_id} for row, invoice in zip(seen, invoices, strict=True)
                    ),
                }
            ),
            ports,
        )
        timings["link"] = time.perf_counter() - started
        attachments = {row["transaction_id"]: _attachment(ports, index) for index, row in enumerate(seen)}
        current = every_transaction(ports.transaction_repository, operation=operation).transactions
        rows = tuple(
            {
                "transaction_id": txid,
                "expected_modified_at": current[txid].modified_at.isoformat(),
                "attachment_ids": (attachment,),
            }
            for txid, attachment in attachments.items()
        )
        started = time.perf_counter()
        attached = _run(
            LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
            LedgerAttachBatchRequest.model_validate({"profile_id": _PROFILE, "rows": rows}),
            ports,
        )
        timings["attach"] = time.perf_counter() - started
        current = every_transaction(ports.transaction_repository, operation=operation).transactions
        rows = tuple(
            {"transaction_id": txid, "expected_modified_at": current[txid].modified_at.isoformat()}
            for txid in (row["transaction_id"] for row in seen)
        )
        started = time.perf_counter()
        excluded = _run(
            LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
            LedgerExcludeBatchRequest.model_validate({"profile_id": _PROFILE, "rows": rows}),
            ports,
        )
        timings["exclude"] = time.perf_counter() - started

    for answered in (linked, attached, excluded):
        assert {row.outcome for row in answered} == {"applied"}, {
            (row.outcome, row.cause, row.messages) for row in answered
        }
    print("row batch 1000 rows: " + ", ".join(f"{name}={seconds:.2f}s" for name, seconds in timings.items()))
