"""Ledger allocation registration keeps exact-profile authority and fresh writes."""

from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import cast, override
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo_client.contracts.access_vocabulary import AccessAction

from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.categories.spending_category_catalogue import spending_category_tokens
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.modelos.calculation_revision import CalculationRevisionCatalogue
from ....domain.modelos.work_unit import WorkUnitCatalogue
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.usage_ratios.model import UsageRatioProfile
from ...aggregation.tests.ledger_transaction_support import ledger_raw_transaction
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationRegistry,
)
from ...review.filter import LedgerReviewStatus
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import allocate_operation as operation
from ..action_ports import LedgerActionPorts
from ..rule_results import LEDGER_RULE_VALIDATION_REFUSAL_CODE
from ..transaction_projection import LedgerTransactionProjection
from .in_memory_transaction_repository import InMemoryTransactionRepository
from .recording_executor_context_support import RecordingEvents, RecordingOperands
from .registration_access_context_support import registration_access_context
from .transaction_projection_support import ledger_transaction_projection
from .unused_repository_ports import ProfileOnlyCatalogueRepository, UnusedAttachmentStore, UnusedBucketEventRepository

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OTHER_PROFILE = UUID("6bb00000-0000-4000-8000-0000000000bb")
_CURRENT_TRANSACTION_ID = "b" * 64


def _unused_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
    raise AssertionError(f"unexpected operation execution for {bucket_id} with {operation!r}")


def _registry() -> tuple[OperationRegistry, OperationPublicDefinitionRegistrationV1]:
    definition = operation.build_ledger_allocate_definition(_unused_ports)
    registration = operation.build_ledger_allocate_registration(definition)
    return OperationRegistry(definitions=(definition,), public_registrations=(registration,)), registration


def _request(*, profile_id: UUID = _PROFILE) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=operation.LedgerAllocateRequest(
            profile_id=profile_id,
            transaction_id="a" * 12,
            business_pct="0.5",
        ),
    )


def _access_context(
    registration: OperationPublicDefinitionRegistrationV1,
    *,
    profile_id: UUID = _PROFILE,
) -> OperationAccessContext:
    return registration_access_context(registration, profile_id=profile_id, action=AccessAction.SUBMIT)


def _transaction_projection(transaction_id: str = _CURRENT_TRANSACTION_ID) -> LedgerTransactionProjection:
    return ledger_transaction_projection(transaction_id=transaction_id)


def test_registered_allocate_request_is_secure_and_requires_commit() -> None:
    registry, registration = _registry()
    request = _request()

    resolved = resolve_operation_access(
        registry=registry,
        request=request,
        context=_access_context(registration),
    )

    definition = registry.lookup(operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID)
    assert definition.capabilities.request_storage.value == "secure_reference"
    assert definition.capabilities.sensitive_input.value == "secure_reference"
    assert AccessAction.COMMIT in resolved.policy.actions
    assert operation.LedgerAllocateRequest.model_validate_json(request.payload.model_dump_json()) == request.payload


def test_allocate_access_refuses_a_request_for_another_profile() -> None:
    registry, registration = _registry()

    with pytest.raises(ProfileAccessRefusedError):
        resolve_operation_access(
            registry=registry,
            request=_request(profile_id=_OTHER_PROFILE),
            context=_access_context(registration),
        )


def test_allocation_share_and_event_projection_are_bounded() -> None:
    with pytest.raises(ValidationError):
        operation.LedgerAllocateRequest(
            profile_id=_PROFILE,
            transaction_id="a" * 12,
            business_pct="1.5",
        )

    projection = operation.LedgerAllocateOperationResult(
        profile_id=_PROFILE,
        outcome="allocated",
        transaction=_transaction_projection(),
        review_status=LedgerReviewStatus.PENDING,
        bucket_event_ids=("f" * 64,),
    )
    assert operation.LedgerAllocateOperationResult.model_validate_json(projection.model_dump_json()) == projection
    with pytest.raises(ValidationError):
        operation.LedgerAllocateOperationResult(
            profile_id=_PROFILE,
            outcome="allocated",
            transaction=_transaction_projection(),
            review_status=LedgerReviewStatus.PENDING,
            bucket_event_ids=("f" * 64,) * 4097,
        )


@pytest.mark.asyncio
@pytest.mark.usefixtures("operation")
async def test_executor_loads_and_resolves_the_current_catalogue_inside_commit(
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    in_commit = False
    loads: list[object] = []
    mutation: dict[str, object] = {}
    authority = cast(PinnedAuthorityOperation, object())
    transaction = Transaction(
        raw=ledger_raw_transaction("allocate-current", booked_date=date(2026, 4, 15), amount=Decimal("121.00")),
        direction=TransactionDirection.OUTGOING,
        source_jurisdiction="ES",
        group_label=None,
    )
    current_id = transaction.transaction_id
    current_catalogue = TransactionCatalogue.from_transactions((transaction,), authority=authority_operation)

    class TransactionRepository(InMemoryTransactionRepository):
        @override
        def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
            assert in_commit
            loads.append(current_catalogue)
            return current_catalogue

        @override
        def load_by_ids(
            self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
        ) -> TransactionCatalogue:
            assert in_commit
            return current_catalogue

    transaction_repository = TransactionRepository(bucket_id=str(_PROFILE), catalogue=current_catalogue)

    def unused_ratio_loader(*, bucket_id: str, operation: PinnedAuthorityOperation) -> UsageRatioProfile:
        raise AssertionError("the allocation update seam does not load usage ratios")

    ports = LedgerActionPorts(
        operation=authority,
        transaction_repository=transaction_repository,
        bucket_event_repository=UnusedBucketEventRepository(),
        invoice_repository=ProfileOnlyCatalogueRepository[InvoiceCatalogue](str(_PROFILE)),
        attachment_store=UnusedAttachmentStore(),
        usage_ratio_profile=UsageRatioProfile(),
        usage_ratio_profile_loader=unused_ratio_loader,
        work_unit_repository=ProfileOnlyCatalogueRepository[WorkUnitCatalogue](str(_PROFILE)),
        calculation_repository=ProfileOnlyCatalogueRepository[CalculationRevisionCatalogue](str(_PROFILE)),
        purchase_invoice_evidence_records=(),
    )

    class Cancellation:
        @asynccontextmanager
        async def irreversible_section(self):
            nonlocal in_commit
            in_commit = True
            try:
                yield
            finally:
                in_commit = False

    events = RecordingEvents()
    operands = RecordingOperands()
    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        authority_operation=authority,
        cancellation=Cancellation(),
        events=events,
        operands=operands,
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(operation, "operation_result", lambda _profile_id, _result, **_kwargs: projection)

    def update(**kwargs: object) -> SimpleNamespace:
        assert in_commit
        mutation.update(kwargs)
        return SimpleNamespace(bucket_event_ids=("f" * 64,))

    monkeypatch.setattr(operation, "update_manual_transaction_fields", update)
    projection = operation.LedgerAllocateOperationResult(
        profile_id=_PROFILE,
        outcome="allocated",
        transaction=_transaction_projection(),
        review_status=LedgerReviewStatus.PENDING,
        bucket_event_ids=("f" * 64,),
    )
    executor = operation.LedgerAllocateExecutor(lambda **_kwargs: ports)
    request = OperationRequest[operation.LedgerAllocateRequest](
        definition_id=operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=operation.LedgerAllocateRequest(
            profile_id=_PROFILE,
            transaction_id=current_id[:12],
            business_pct="0.5",
        ),
    )

    result_ref = await executor.execute(request, cast(OperationExecutorContext, context))

    assert result_ref == "d" * 64
    assert len(loads) == 1
    assert mutation["transaction_id"] == current_id
    assert mutation["catalogue"] is current_catalogue
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    assert operands.value == operation.LedgerAllocateExecutionResult(projection=projection)


@pytest.mark.asyncio
async def test_an_unknown_category_is_refused_with_an_accepted_example_before_any_write(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    """The operation reads the spending catalogue under its pinned authority; the surface no longer does.

    A family-prefixed guess is the observed mistake, so the refusal carries one accepted id to show the
    exact shape. Nothing is loaded or written: the effect is NONE and the detail is the sealed refusal.
    """

    class RefusingRepository(ProfileOnlyCatalogueRepository[TransactionCatalogue]):
        @override
        def load(self, **_kwargs: object) -> TransactionCatalogue:
            raise AssertionError("a refused allocation loads no transaction")

    def unused_ratio_loader(*, bucket_id: str, operation: PinnedAuthorityOperation) -> UsageRatioProfile:
        raise AssertionError("a refused allocation loads no usage ratio")

    ports = LedgerActionPorts(
        operation=authority_operation,
        transaction_repository=RefusingRepository(str(_PROFILE)),
        bucket_event_repository=UnusedBucketEventRepository(),
        invoice_repository=ProfileOnlyCatalogueRepository[InvoiceCatalogue](str(_PROFILE)),
        attachment_store=UnusedAttachmentStore(),
        usage_ratio_profile=UsageRatioProfile(),
        usage_ratio_profile_loader=unused_ratio_loader,
        work_unit_repository=ProfileOnlyCatalogueRepository[WorkUnitCatalogue](str(_PROFILE)),
        calculation_repository=ProfileOnlyCatalogueRepository[CalculationRevisionCatalogue](str(_PROFILE)),
        purchase_invoice_evidence_records=(),
    )
    events = RecordingEvents()
    operands = RecordingOperands()
    context = SimpleNamespace(
        identity=SimpleNamespace(
            definition_id=operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        authority_operation=authority_operation,
        events=events,
        operands=operands,
    )
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    request = OperationRequest[operation.LedgerAllocateRequest](
        definition_id=operation.LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=operation.LedgerAllocateRequest(
            profile_id=_PROFILE,
            transaction_id=_CURRENT_TRANSACTION_ID[:12],
            business_pct="0.5",
            category_id="office:material_oficina",
        ),
    )

    refused = await operation.LedgerAllocateExecutor(lambda **_kwargs: ports).execute(
        request, cast(OperationExecutorContext, context)
    )

    assert isinstance(refused, OperationRefusalEvidence)
    assert refused.refusal_code == LEDGER_RULE_VALIDATION_REFUSAL_CODE
    assert refused.detail_ref == "d" * 64
    assert events.effects == [OperationEffect.NONE]
    sealed = operands.value
    assert isinstance(sealed, operation.LedgerAllocateExecutionResult)
    detail = sealed.projection
    assert detail.outcome == "validation_error"
    assert detail.validation_code == "category"
    assert detail.transaction is None
    assert detail.validation_messages
    accepted = {category.value for category in spending_category_tokens(authority=authority_operation)}
    assert detail.category_example in accepted


def test_a_known_category_passes_the_allocation_patch(authority_operation: PinnedAuthorityOperation) -> None:
    """The positive control: the operation admits the catalogue it refuses against."""
    known = spending_category_tokens(authority=authority_operation)[0].value
    patch = operation.allocation_patch(
        operation.LedgerAllocateRequest(
            profile_id=_PROFILE, transaction_id=_CURRENT_TRANSACTION_ID, business_pct="1", category_id=f" {known} "
        ),
        operation=authority_operation,
    )

    assert patch.category_id == known


def test_an_allocation_refusal_carries_only_its_bounded_details() -> None:
    """A refusal never carries a transaction, and an allocation never carries refusal details."""
    with pytest.raises(ValidationError):
        operation.LedgerAllocateOperationResult(
            profile_id=_PROFILE, outcome="validation_error", validation_code="category"
        )
    with pytest.raises(ValidationError):
        operation.LedgerAllocateOperationResult(
            profile_id=_PROFILE,
            outcome="allocated",
            transaction=_transaction_projection(),
            review_status=LedgerReviewStatus.PENDING,
            validation_code="category",
            validation_messages=("unknown",),
            category_example="x",
        )


@pytest.mark.parametrize("share", ["0.333", "0.0175", "0.5"])
def test_an_allocation_share_keeps_the_fraction_digits_it_has(share: str) -> None:
    request = operation.LedgerAllocateRequest(profile_id=_PROFILE, transaction_id="a" * 12, business_pct=share)

    assert request.business_pct == share


@pytest.mark.usefixtures("operation")
def test_an_allocation_prorrata_reference_must_use_the_reference_grammar() -> None:
    def submitted(reference: str) -> str:
        return json.dumps(
            {
                "profile_id": str(_PROFILE),
                "transaction_id": "a" * 12,
                "business_pct": "0.5",
                "prorrata_reference": reference,
            },
        )

    accepted = operation.LedgerAllocateRequest.model_validate_json(submitted(" prorrata:2026:provisional:general "))
    assert accepted.prorrata_reference == "prorrata:2026:provisional:general"
    sectoral = operation.LedgerAllocateRequest.model_validate_json(
        submitted("prorrata:2026:provisional:especial:sector-retail"),
    )
    assert sectoral.prorrata_reference == "prorrata:2026:provisional:especial:sector-retail"
    earlier = operation.LedgerAllocateRequest.model_validate_json(submitted("prorrata:1999:provisional:general"))
    assert earlier.prorrata_reference == "prorrata:1999:provisional:general"

    for malformed in (
        "telefonia_movil",
        "prorrata:2026:usage_ratio_personal:general",
        "prorrata:2026:provisional:general:sector with spaces",
        "prorrata:2026:provisional:general:" + "s" * 128,
    ):
        with pytest.raises(ValidationError, match="prorrata"):
            operation.LedgerAllocateRequest.model_validate_json(submitted(malformed))


@pytest.mark.usefixtures("operation")
def test_an_allocation_prorrata_reference_is_bounded_before_it_is_parsed() -> None:
    with pytest.raises(ValidationError, match="at most 128 characters"):
        operation.LedgerAllocateRequest(
            profile_id=_PROFILE,
            transaction_id="a" * 12,
            business_pct="0.5",
            prorrata_reference="p" * 129,
        )
