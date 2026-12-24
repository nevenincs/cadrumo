"""Canonical export/link effects and disclosure; synthetic inward repositories only."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo_client.contracts.access_refusals import AccessAllowed, AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, DisclosureCategory

from ....core.config import override_settings
from ....core.hashing import canonical_json_bytes, sha256_hex
from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....core.time.clock import now
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.own_accounts import OwnAccountHolding, OwnAccountRegister, OwnBankAccountDetails
from ...invoices.catalogue_creation import build_catalogue_invoice
from ...modelo.tests.m036_operation_support import PROFILE_ID as POLICY_PROFILE_ID
from ...modelo.tests.m036_operation_support import policy_decision
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.operation_definition import OperationDefinition
from ...operations.public_period import PublicPeriod
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operations.registry import OperationRegistry
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..action_ports import LedgerActionPorts
from ..export_operation import (
    LedgerExportExecutionResult,
    LedgerExportRequest,
    build_ledger_export_definition,
    build_ledger_export_registration,
)
from ..link_operation import (
    LEDGER_LINK_VALIDATION_REFUSAL_CODE,
    LedgerLinkExecutionResult,
    LedgerLinkRequest,
    build_ledger_link_definition,
    build_ledger_link_registration,
)
from ..manual_read import LedgerSelectionNeedsPeriodError
from ..persistence_ports import LedgerPersistenceConflictError
from .bulk_classify_operation_support import PROFILE_ID
from .export_link_operation_support import OwnAccounts, Rates, Subject, own_accounts_without_any

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: Far below the 16 MiB result cap, and above any report of one file: its size must not grow with its rows.
_EXPORT_REPORT_BYTES_BOUND = 4096


def _definition(subject: Subject, kind: str) -> OperationDefinition:
    def factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
        assert bucket_id == str(PROFILE_ID) and operation is subject.operation and not subject.fence.active
        return subject.ports

    return (
        build_ledger_export_definition(factory, own_accounts_without_any)
        if kind == "export"
        else build_ledger_link_definition(factory)
    )


def _request(definition: OperationDefinition, payload: BaseModel) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=definition.definition_id, subject_ref=profile_operation_subject(str(PROFILE_ID)), payload=payload
    )


def _receipt(definition: OperationDefinition, *, refusal: bool = False) -> OperationTerminalReceipt:
    return OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=definition.definition_id,
            subject_ref=profile_operation_subject(str(PROFILE_ID)),
        ),
        revision=1,
        settled_at=now(),
        condition=OperationTerminalCondition.REFUSED if refusal else OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE if refusal else OperationEffect.UPDATED,
        result_ref=None if refusal else "d" * 64,
        refusal_ref=LEDGER_LINK_VALIDATION_REFUSAL_CODE if refusal else None,
        refusal_detail_ref="d" * 64 if refusal else None,
    )


@pytest.fixture
def subject(authority_operation: PinnedAuthorityOperation) -> Iterator[Subject]:
    with override_settings(cadrumo_active_profile=str(PROFILE_ID)):
        yield Subject(authority_operation)


def test_both_strict_public_contracts_compile_and_share_no_artifact_automation_purpose(subject: Subject) -> None:
    definitions = tuple(
        sorted((_definition(subject, "link"), _definition(subject, "export")), key=lambda item: item.definition_id)
    )
    registrations = tuple(
        build_ledger_export_registration(row)
        if row.definition_id == "ledger.export"
        else build_ledger_link_registration(row)
        for row in definitions
    )
    registry = OperationRegistry(definitions=definitions, public_registrations=registrations)
    assert registry.lookup_public_registration("ledger.export").contract.result_schema is not None
    assert all(row.capabilities.request_storage.value == "secure_reference" for row in definitions)


def test_an_export_tells_accounts_sharing_a_label_apart_by_their_masked_numbers(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    register = OwnAccountRegister()
    for iban in ("ES9121000418450200051332", "ES7921000813610123456789"):
        register = register.with_new_account(
            OwnBankAccountDetails.model_validate(
                {"label": "Cuenta corriente", "holding": OwnAccountHolding.TITULAR, "iban": iban}
            )
        )
    target = tmp_path / "ledger.csv"
    with override_settings(cadrumo_active_profile=str(PROFILE_ID)):
        subject = Subject(authority_operation, extra_rows=1)
        rows = subject.repository.load(operation=authority_operation).transactions.values()
        bound = tuple(
            row.model_copy(update={"own_account_id": account.own_account_id})
            for row, account in zip(rows, register.accounts, strict=True)
        )
        subject.repository._catalogue = TransactionCatalogue.from_transactions(bound, authority=authority_operation)

        def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
            del bucket_id, operation
            return subject.ports

        def own_accounts(*, bucket_id: str) -> OwnAccounts:
            del bucket_id
            return OwnAccounts(register)

        definition = build_ledger_export_definition(ports, own_accounts)
        payload = LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target), every_period=True)
        asyncio.run(
            definition.executor_factory.create().execute(
                _request(definition, payload), subject.context(definition.definition_id)
            )
        )

    written = target.read_text(encoding="utf-8-sig")
    for account in register.accounts:
        assert f"Cuenta corriente ({account.masked_iban})" in written
        assert account.iban is not None and account.iban not in written
        assert account.own_account_id not in written


@pytest.mark.parametrize("mode", ["normal", "conflict", "uncertain"])
def test_export_fences_real_file_then_guarded_event_and_preserves_effects(
    subject: Subject, tmp_path: Path, mode: str
) -> None:
    subject.repository.mode = mode
    target = tmp_path / "ledger.csv"
    definition = _definition(subject, "export")
    payload = LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target), every_period=True)
    request = _request(definition, payload)
    task = definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    if mode == "normal":
        asyncio.run(task)
        retained = subject.operands.values[0]
        assert isinstance(retained, LedgerExportExecutionResult)
        projection = retained.projection
        assert projection.sha256 == sha256_hex(target.read_bytes()) and projection.byte_size == target.stat().st_size
        assert projection.row_count == 1
        assert "payload" not in projection.model_dump() and "rows" not in projection.model_dump()
        assert len(subject.events.load().events) == 1 and subject.repository.commits == 1
        registration = build_ledger_export_registration(definition)
        assert registration.result_projector is not None
        assert registration.result_projector(retained, _receipt(definition)) == projection
        with pytest.raises(ValueError):
            registration.result_projector(
                retained, _receipt(definition).model_copy(update={"effect": OperationEffect.PARTIAL})
            )
        assert subject.effects.effects[-1] is OperationEffect.UPDATED
    else:
        with pytest.raises(LedgerPersistenceConflictError if mode == "conflict" else OSError):
            asyncio.run(task)
        assert target.is_file() and not subject.operands.values
        assert subject.effects.effects[-1] is (
            OperationEffect.PARTIAL if mode == "conflict" else OperationEffect.UNKNOWN
        )
        assert len(subject.events.load().events) == (0 if mode == "conflict" else 1)
    assert not subject.fence.active


@pytest.mark.parametrize("extra_rows", [0, 20000])
def test_an_export_report_names_the_file_and_stays_small_however_many_rows_it_writes(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path, extra_rows: int
) -> None:
    # A row's old report entry was about 1 KiB, so a ledger of about 17,000 rows overran the 16 MiB
    # result cap and settled refused after the file was written; 20,001 rows exceed it, and the
    # report must still settle succeeded with a size that does not follow the row count.
    with override_settings(cadrumo_active_profile=str(PROFILE_ID)):
        subject = Subject(authority_operation, extra_rows=extra_rows)
        target = tmp_path / "ledger.csv"
        definition = _definition(subject, "export")
        request = _request(
            definition, LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target), every_period=True)
        )
        asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))

        retained = subject.operands.values[0]
        assert isinstance(retained, LedgerExportExecutionResult)
        projection = retained.projection
        written = len(list(csv.DictReader(StringIO(target.read_text(encoding="utf-8-sig")), delimiter=";")))
        assert written == extra_rows + 1 == projection.row_count
        assert len(canonical_json_bytes(projection.model_dump(mode="json"))) < _EXPORT_REPORT_BYTES_BOUND
        assert subject.effects.effects[-1] is OperationEffect.UPDATED


def test_denied_artifact_writer_creates_no_file_or_event(subject: Subject, tmp_path: Path) -> None:
    subject.fence.deny = True
    target = tmp_path / "ledger.csv"
    definition = _definition(subject, "export")
    request = _request(
        definition, LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target), every_period=True)
    )
    with pytest.raises(ProfileAccessRefusedError):
        asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))
    assert not target.exists() and not subject.events.load().events and subject.repository.commits == 0
    assert subject.effects.effects[-1] is OperationEffect.NONE


@pytest.mark.parametrize("mode", ["normal", "conflict", "uncertain"])
def test_link_single_atomic_writer_returns_full_quintet_or_truthful_failure(subject: Subject, mode: str) -> None:
    subject.repository.mode = mode
    definition = _definition(subject, "link")
    payload = LedgerLinkRequest(
        profile_id=PROFILE_ID,
        transaction_id=subject.transaction.transaction_id[:12],
        invoice_id=subject.invoice.invoice_id,
    )
    request = _request(definition, payload)
    task = definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    if mode == "normal":
        asyncio.run(task)
        retained = subject.operands.values[0]
        assert isinstance(retained, LedgerLinkExecutionResult) and retained.result.projection is not None
        projection = retained.result.projection
        assert (
            projection.bucket_id == str(PROFILE_ID) and projection.transaction_id == subject.transaction.transaction_id
        )
        assert projection.transaction.invoice_id == subject.invoice.invoice_id and projection.review_status is not None
        assert len(projection.bucket_event_ids) == 1 and projection.bucket_event_ids[0] in subject.events.load().events
        invoice = subject.invoices.load(operation=subject.operation).get(subject.invoice.invoice_id)
        assert invoice is not None and subject.transaction.transaction_id in invoice.linked_transaction_ids
        assert subject.repository.commits == 1 and subject.fence.entries == 1
        registration = build_ledger_link_registration(definition)
        assert registration.result_projector is not None
        assert registration.result_projector(retained, _receipt(definition)) == retained.result
        with pytest.raises(ValueError):
            registration.result_projector(
                retained, _receipt(definition).model_copy(update={"effect": OperationEffect.UNKNOWN})
            )
    else:
        with pytest.raises(LedgerPersistenceConflictError if mode == "conflict" else OSError):
            asyncio.run(task)
        assert not subject.operands.values
        assert subject.effects.effects[-1] is (OperationEffect.NONE if mode == "conflict" else OperationEffect.UNKNOWN)
        assert subject.repository.commits == (0 if mode == "conflict" else 1)


def test_link_resolves_an_invoice_prefix_to_the_one_catalogue_invoice(subject: Subject) -> None:
    definition = _definition(subject, "link")
    request = _request(
        definition,
        LedgerLinkRequest(
            profile_id=PROFILE_ID,
            transaction_id=subject.transaction.transaction_id[:12],
            invoice_id=subject.invoice.invoice_id[:12],
        ),
    )

    asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))

    retained = subject.operands.values[0]
    assert isinstance(retained, LedgerLinkExecutionResult) and retained.result.projection is not None
    assert retained.result.outcome == "linked"
    assert retained.result.invoice_id == subject.invoice.invoice_id
    assert retained.result.projection.invoice_id == subject.invoice.invoice_id
    stored = subject.invoices.load(operation=subject.operation).get(subject.invoice.invoice_id)
    assert stored is not None and subject.transaction.transaction_id in stored.linked_transaction_ids
    registration = build_ledger_link_registration(definition)
    assert registration.result_projector is not None
    assert registration.result_projector(retained, _receipt(definition)) == retained.result


def test_link_refuses_an_ambiguous_invoice_prefix_naming_every_candidate_without_writing(subject: Subject) -> None:
    # Seventeen content-addressed hex ids cannot all begin with a different digit.
    invoices = {
        invoice.invoice_id: invoice
        for invoice in (
            build_catalogue_invoice(
                bucket_id=str(PROFILE_ID),
                kind=InvoiceKind.RECEIVED,
                counterparty_name="Synthetic supplier",
                counterparty_tax_id="B00015016",
                counterparty_country="ES",
                invoice_number=f"synthetic-prefix-{number}",
                issued_at=date(filing_year_envelope().horizon, 4, 10),
                currency="EUR",
                taxable_base=Decimal("10"),
                iva_rate=Decimal("21"),
                rate_provider=Rates(),
                operation=subject.operation,
            )
            for number in range(17)
        )
    }
    subject.invoices._catalogue = InvoiceCatalogue(invoices=invoices)
    prefix = next(
        digit for digit in "0123456789abcdef" if sum(invoice_id.startswith(digit) for invoice_id in invoices) > 1
    )
    candidates = tuple(invoice_id for invoice_id in invoices if invoice_id.startswith(prefix))
    definition = _definition(subject, "link")
    request = _request(
        definition,
        LedgerLinkRequest(
            profile_id=PROFILE_ID, transaction_id=subject.transaction.transaction_id[:12], invoice_id=prefix
        ),
    )

    evidence = asyncio.run(
        definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    )

    assert (
        isinstance(evidence, OperationRefusalEvidence) and evidence.refusal_code == LEDGER_LINK_VALIDATION_REFUSAL_CODE
    )
    retained = subject.operands.values[0]
    assert isinstance(retained, LedgerLinkExecutionResult)
    assert retained.result.reason == "ambiguous_invoice" and retained.result.projection is None
    assert retained.result.invoice_id == prefix
    assert retained.result.candidate_invoice_ids == candidates
    assert (
        not subject.events.load().events
        and subject.repository.commits == 0
        and subject.effects.effects[-1] is OperationEffect.NONE
    )
    registration = build_ledger_link_registration(definition)
    assert registration.result_projector is not None
    assert registration.result_projector(retained, _receipt(definition, refusal=True)) == retained.result


@pytest.mark.parametrize("reason", ["missing_invoice", "cross_bucket_invoice"])
def test_operator_invoice_refusal_retains_only_closed_no_write_facts(subject: Subject, reason: str) -> None:
    if reason == "missing_invoice":
        subject.invoices._catalogue = InvoiceCatalogue()
    else:
        foreign = subject.invoice.model_copy(update={"bucket_id": str(uuid4())})
        subject.invoices._catalogue = InvoiceCatalogue(invoices={foreign.invoice_id: foreign})
    definition = _definition(subject, "link")
    request = _request(
        definition,
        LedgerLinkRequest(
            profile_id=PROFILE_ID,
            transaction_id=subject.transaction.transaction_id[:12],
            invoice_id=subject.invoice.invoice_id,
        ),
    )
    evidence = asyncio.run(
        definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    )
    assert (
        isinstance(evidence, OperationRefusalEvidence) and evidence.refusal_code == LEDGER_LINK_VALIDATION_REFUSAL_CODE
    )
    retained = subject.operands.values[0]
    assert (
        isinstance(retained, LedgerLinkExecutionResult)
        and retained.result.reason == reason
        and retained.result.projection is None
    )
    assert (
        not subject.events.load().events
        and subject.repository.commits == 0
        and subject.effects.effects[-1] is OperationEffect.NONE
    )
    assert "counterparty" not in retained.model_dump_json() and "invoice_bucket_id" not in retained.model_dump_json()
    registration = build_ledger_link_registration(definition)
    assert registration.result_projector is not None
    assert registration.result_projector(retained, _receipt(definition, refusal=True)) == retained.result
    with pytest.raises(ValueError):
        registration.result_projector(
            retained, _receipt(definition, refusal=True).model_copy(update={"effect": OperationEffect.UNKNOWN})
        )


@pytest.mark.parametrize(
    "facts",
    [
        {"direction": TransactionDirection.INTERNAL_TRANSFER},
        {"lifecycle_state": TransactionLifecycleState.ARCHIVED},
        {"lifecycle_state": TransactionLifecycleState.STASHED},
        {"lifecycle_state": TransactionLifecycleState.SPLIT},
    ],
)
def test_a_transfer_or_a_row_that_takes_no_change_refuses_the_link_without_writing(
    subject: Subject, facts: dict[str, object]
) -> None:
    row = subject.transaction.model_copy(update=facts)
    subject.repository._catalogue = TransactionCatalogue.from_transactions(
        (row,), authority=pinned_operation_for_tests()
    )
    definition = _definition(subject, "link")
    request = _request(
        definition,
        LedgerLinkRequest(
            profile_id=PROFILE_ID,
            transaction_id=row.transaction_id,
            invoice_id=subject.invoice.invoice_id,
        ),
    )
    evidence = asyncio.run(
        definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    )
    assert isinstance(evidence, OperationRefusalEvidence)
    retained = subject.operands.values[0]
    assert isinstance(retained, LedgerLinkExecutionResult)
    assert retained.result.reason == "transaction_takes_no_invoice" and retained.result.projection is None
    assert subject.repository.commits == 0 and not subject.events.load().events
    invoice = subject.invoices.load(operation=subject.operation).get(subject.invoice.invoice_id)
    assert invoice is not None and invoice.linked_transaction_ids == ()


def test_guarded_invoice_owner_recheck_refuses_changed_snapshot_before_atomic_writer(
    subject: Subject, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = subject.invoice.model_copy(update={"bucket_id": str(uuid4())})
    changed = InvoiceCatalogue(invoices={foreign.invoice_id: foreign})

    def revised_invoice(invoice_ids: Iterable[str], *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        assert not subject.fence.active
        assert operation is subject.operation
        assert tuple(invoice_ids) == (foreign.invoice_id,)
        return changed

    monkeypatch.setattr(subject.invoices, "load_by_ids", revised_invoice)
    definition = _definition(subject, "link")
    request = _request(
        definition,
        LedgerLinkRequest(
            profile_id=PROFILE_ID,
            transaction_id=subject.transaction.transaction_id,
            invoice_id=subject.invoice.invoice_id,
        ),
    )
    evidence = asyncio.run(
        definition.executor_factory.create().execute(request, subject.context(definition.definition_id))
    )
    assert isinstance(evidence, OperationRefusalEvidence)
    retained = subject.operands.values[0]
    assert isinstance(retained, LedgerLinkExecutionResult) and retained.result.reason == "cross_bucket_invoice"
    assert subject.repository.attempts == 0 and not subject.events.load().events


def test_an_export_naming_no_period_is_refused_before_any_write(subject: Subject, tmp_path: Path) -> None:
    target = tmp_path / "ledger.csv"
    definition = _definition(subject, "export")
    request = _request(definition, LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target)))
    with pytest.raises(LedgerSelectionNeedsPeriodError):
        asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))
    assert not target.exists() and not subject.events.load().events and subject.repository.attempts == 0


def test_an_export_names_one_period_or_every_period_not_both(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="one period or asks for every period"):
        LedgerExportRequest(
            profile_id=PROFILE_ID,
            output_path=str(tmp_path / "ledger.csv"),
            period=PublicPeriod(filing_year=filing_year_envelope().horizon, code="2T"),
            every_period=True,
        )


def test_an_export_of_every_period_fails_when_the_ledger_moved_since_it_was_read(
    subject: Subject, tmp_path: Path
) -> None:
    target = tmp_path / "ledger.csv"
    definition = _definition(subject, "export")
    subject.repository.revisions_read = ["a" * 64, "c" * 64]
    request = _request(
        definition, LedgerExportRequest(profile_id=PROFILE_ID, output_path=str(target), every_period=True)
    )
    with pytest.raises(LedgerPersistenceConflictError):
        asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))
    assert not target.exists() and not subject.events.load().events and subject.repository.attempts == 0


@pytest.mark.parametrize("output_path", ["ledger.csv", "exports/ledger.csv", "/mnt/c/Users/x/ledger.csv"])
def test_export_request_refuses_a_path_the_runtime_would_place_itself(output_path: str) -> None:
    # A rooted path with no drive is absolute on POSIX, where the runtime writes it as given.
    if Path(output_path).is_absolute():
        assert LedgerExportRequest(profile_id=PROFILE_ID, output_path=output_path).output_path == output_path
        return
    with pytest.raises(ValueError, match="ledger export output path must be absolute"):
        LedgerExportRequest(profile_id=PROFILE_ID, output_path=output_path)


@pytest.mark.parametrize("kind", ["export", "link"])
def test_foreign_worker_subject_refuses_before_private_ports(subject: Subject, tmp_path: Path, kind: str) -> None:
    definition = _definition(subject, kind)
    foreign = uuid4()
    payload = (
        LedgerExportRequest(profile_id=foreign, output_path=str(tmp_path / "private.csv"))
        if kind == "export"
        else LedgerLinkRequest(
            profile_id=foreign, transaction_id=subject.transaction.transaction_id, invoice_id=subject.invoice.invoice_id
        )
    )
    with pytest.raises(ProfileAccessRefusedError) as raised:
        asyncio.run(
            definition.executor_factory.create().execute(
                _request(definition, payload), subject.context(definition.definition_id)
            )
        )
    assert (
        raised.value.reason is AccessDenialCode.PROFILE_MISMATCH
        and subject.repository.attempts == 0
        and not subject.operands.values
    )


@pytest.mark.parametrize("kind", ["export", "link"])
def test_exact_scope_and_dual_category_consent_on_every_frontend(subject: Subject, tmp_path: Path, kind: str) -> None:
    definition = _definition(subject, kind)
    registration = (
        build_ledger_export_registration(definition) if kind == "export" else build_ledger_link_registration(definition)
    )
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    payload = (
        LedgerExportRequest(
            profile_id=POLICY_PROFILE_ID,
            output_path=str(tmp_path / "ledger.csv"),
            period=PublicPeriod(filing_year=filing_year_envelope().horizon, code="2T"),
        )
        if kind == "export"
        else LedgerLinkRequest(
            profile_id=POLICY_PROFILE_ID,
            transaction_id=subject.transaction.transaction_id[:12],
            invoice_id=subject.invoice.invoice_id,
        )
    )
    request = OperationRequest[BaseModel](
        definition_id=definition.definition_id,
        subject_ref=profile_operation_subject(str(POLICY_PROFILE_ID)),
        payload=payload,
    )
    context = OperationAccessContext(
        profile_id=POLICY_PROFILE_ID,
        destination_id=uuid4(),
        action=AccessAction.RESULT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
        authority_operation=subject.operation,
    )
    resolved = resolve_operation_access(registry=registry, request=request, context=context)
    assert resolved.policy.requires_all_periods is (kind == "link")
    assert {row.category for row in resolved.policy.disclosures} == {
        DisclosureCategory.PROFILE_VALUES,
        DisclosureCategory.TAX_VALUES,
    }
    # A session under the person's sign-in and one under an enrolled key are answered alike.
    for human in (True, False):
        assert isinstance(
            policy_decision(resolved, registry, disclosures=resolved.policy.disclosures, human=human),
            AccessAllowed,
        )
        for missing in (DisclosureCategory.PROFILE_VALUES, DisclosureCategory.TAX_VALUES):
            denied = policy_decision(
                resolved,
                registry,
                disclosures=frozenset(row for row in resolved.policy.disclosures if row.category is not missing),
                human=human,
            )
            assert isinstance(denied, AccessDenied) and denied.code is AccessDenialCode.DISCLOSURE_DENIED
    observed = resolve_operation_access(
        registry=registry, request=request, context=replace(context, action=AccessAction.OBSERVE)
    )
    assert {row.category for row in observed.policy.disclosures} == {DisclosureCategory.OPERATION_METADATA}
    for frontend in OperationFrontendProjection:
        elsewhere = resolve_operation_access(
            registry=registry, request=request, context=replace(context, frontend=frontend)
        )
        assert elsewhere.request.frontend is frontend
        assert elsewhere.policy == resolved.policy
