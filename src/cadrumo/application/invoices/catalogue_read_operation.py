"""Recorded invoice inspection under exact-profile, whole-period authority.

Both reads open the authenticated stored catalogue and validate only the
invoices they return: the list each invoice it lists, the view the one invoice
it selects. Selection itself reads stored ids alone.

Core types: :class:`~cadrumo.domain.invoices.catalogue.StoredInvoiceCatalogue`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.identity.hex_ids import InvoiceId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    OperationCancellation,
    OperationClosePolicy,
    OperationDeadline,
    OperationDurability,
    OperationEffect,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.invoices.catalogue import StoredInvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.models import Transaction
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..ledger.protocols import InvoiceCitingMovementsReaderProtocol
from ..ledger.read_access import resolve_ledger_read_access
from ..ledger.transaction_repository import transaction_catalogue_repository
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import (
    OperationBaselinePolicy,
    OperationCapabilities,
    OperationConflictScope,
    OperationReplayPolicy,
    OperationRequestStoragePolicy,
    OperationSensitiveInputPolicy,
)
from ..operations.models import CredentialFreeOperationRequest, OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from .catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError, select_catalogue_invoice_id
from .inspection_read_ports import InvoiceInspectionReadPorts, InvoiceInspectionReadPortsFactory

INVOICE_LIST_OPERATION_DEFINITION_ID = "ledger.invoice.list"
INVOICE_VIEW_OPERATION_DEFINITION_ID = "ledger.invoice.view"
INVOICE_VIEW_REFUSAL_CODE = "REFUSED_INVOICE_LOOKUP"


#: The most invoices one page of the list returns.
INVOICE_LIST_PAGE_LIMIT = 500


class InvoiceListRequest(CredentialFreeOperationRequest):
    """Inspect the canonical catalogue, optionally one kind and one page of it.

    With ``limit`` the list returns at most that many invoices, newest issue
    date first, and the result names the ``cursor`` of the page after it;
    only that page is read. Without ``limit`` every invoice is returned.
    """

    profile_id: UUID
    kind: InvoiceKind | None = None
    limit: int | None = Field(default=None, ge=1, le=INVOICE_LIST_PAGE_LIMIT)
    cursor: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="after")
    def _page(self) -> Self:
        if self.cursor is not None:
            if self.limit is None:
                raise ValueError("an invoice list cursor continues a page, so it needs a limit")
            _page_position(self.cursor)
        return self


class InvoiceViewRequest(BaseModel):
    """An invoice identity or prefix, kept out of the generic operation journal."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str


class InvoiceViewSuccess(BaseModel):
    """One explicitly selected canonical record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["success"] = "success"
    invoice: CatalogueInvoiceSnapshot


class InvoiceViewRefusal(BaseModel):
    """Finite lookup guidance released only through authorized result access."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    kind: Literal["refused"] = "refused"
    reason: InvoiceLookupRefusalReason
    candidate_ids: tuple[InvoiceId, ...] = ()

    @model_validator(mode="after")
    def _candidates(self) -> Self:
        if self.reason is InvoiceLookupRefusalReason.AMBIGUOUS:
            if len(self.candidate_ids) < 2 or len(set(self.candidate_ids)) != len(self.candidate_ids):
                raise ValueError("ambiguous invoice lookup requires distinct candidates")
        elif self.candidate_ids:
            raise ValueError("non-ambiguous invoice lookup cannot carry candidates")
        return self


type InvoiceViewOutcome = Annotated[InvoiceViewSuccess | InvoiceViewRefusal, Field(discriminator="kind")]


def _page_position(cursor: str) -> tuple[date, str]:
    """Return the ``(issue date, invoice id)`` a list cursor names, refusing any other text."""
    issued, separator, invoice_id = cursor.partition(":")
    if not separator or not invoice_id or any(character not in "0123456789abcdef" for character in invoice_id):
        raise ValueError("an invoice list cursor names an issue date and an invoice id")
    return date.fromisoformat(issued), invoice_id


def _page_cursor(position: tuple[date, str]) -> str:
    """Return the cursor naming ``position``."""
    return f"{position[0].isoformat()}:{position[1]}"


def _validate_invoices(
    profile_id: UUID, kind: InvoiceKind | None, invoices: tuple[CatalogueInvoiceSnapshot, ...]
) -> None:
    if len({row.invoice_id for row in invoices}) != len(invoices):
        raise ValueError("duplicate invoice identities")
    for row in invoices:
        if row.bucket_id is not None and row.bucket_id != str(profile_id):
            raise ValueError("invoice snapshot belongs to another profile")
        if kind is not None and row.kind is not kind:
            raise ValueError("invoice snapshot differs from selected kind")


def _validate_view(profile_id: UUID, invoice_id: str, outcome: InvoiceViewOutcome) -> None:
    selector = invoice_id.strip()
    if isinstance(outcome, InvoiceViewSuccess):
        _validate_invoices(profile_id, None, (outcome.invoice,))
        if not selector or not outcome.invoice.invoice_id.startswith(selector):
            raise ValueError("invoice snapshot differs from selected identity")
    elif (outcome.reason is InvoiceLookupRefusalReason.REQUIRED) != (not selector):
        raise ValueError("invoice refusal contradicts selector")
    elif any(not candidate.startswith(selector) for candidate in outcome.candidate_ids):
        raise ValueError("invoice refusal contains unrelated candidates")


class InvoiceListResult(BaseModel):
    """Encrypted inventory snapshot with the exact request scope."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    kind: InvoiceKind | None
    invoices: tuple[CatalogueInvoiceSnapshot, ...]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_invoices(self.profile_id, self.kind, self.invoices)
        if self.next_cursor is not None:
            _page_position(self.next_cursor)
        return self


class InvoiceListProjection(BaseModel):
    """Independent authorized frontend inventory schema."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    kind: InvoiceKind | None
    invoices: tuple[CatalogueInvoiceSnapshot, ...]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_invoices(self.profile_id, self.kind, self.invoices)
        if self.next_cursor is not None:
            _page_position(self.next_cursor)
        return self


class InvoiceViewResult(BaseModel):
    """Encrypted selected record or bounded refusal facts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str
    outcome: InvoiceViewOutcome

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_view(self.profile_id, self.invoice_id, self.outcome)
        return self


class InvoiceViewProjection(BaseModel):
    """Independent authorized schema for selected-record disclosure."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str
    outcome: InvoiceViewOutcome

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_view(self.profile_id, self.invoice_id, self.outcome)
        return self


def _receipt(receipt: OperationTerminalReceipt, *, definition_id: str, profile_id: UUID, refused: bool) -> None:
    code = INVOICE_VIEW_REFUSAL_CODE if refused else None
    if (
        receipt.identity.definition_id != definition_id
        or receipt.identity.subject_ref != profile_operation_subject(str(profile_id))
        or receipt.effect is not OperationEffect.NONE
        or receipt.condition
        is not (OperationTerminalCondition.REFUSED if refused else OperationTerminalCondition.SUCCEEDED)
        or receipt.refusal_ref != code
        or (receipt.refusal_detail_ref is not None) != refused
    ):
        raise ValueError("invoice projection differs from its terminal receipt")


def project_invoice_list_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> InvoiceListProjection:
    """Release only a coherent inventory from a successful exact-profile read."""
    if type(result) is not InvoiceListResult:
        raise ValueError("invalid invoice inventory result")
    private = InvoiceListResult.model_validate(result.model_dump(mode="python"), strict=True)
    _receipt(receipt, definition_id=INVOICE_LIST_OPERATION_DEFINITION_ID, profile_id=private.profile_id, refused=False)
    return InvoiceListProjection(
        profile_id=private.profile_id,
        kind=private.kind,
        invoices=private.invoices,
        next_cursor=private.next_cursor,
    )


def project_invoice_view_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> InvoiceViewProjection:
    """Validate refusal and success facts against their distinct terminal conditions."""
    if type(result) is not InvoiceViewResult:
        raise ValueError("invalid invoice selection result")
    private = InvoiceViewResult.model_validate(result.model_dump(mode="python"), strict=True)
    _receipt(
        receipt,
        definition_id=INVOICE_VIEW_OPERATION_DEFINITION_ID,
        profile_id=private.profile_id,
        refused=isinstance(private.outcome, InvoiceViewRefusal),
    )
    return InvoiceViewProjection(profile_id=private.profile_id, invoice_id=private.invoice_id, outcome=private.outcome)


class InvoiceCatalogueReadExecutor:
    """Read one canonical catalogue inside immutable worker custody."""

    def __init__(self, factory: InvoiceInspectionReadPortsFactory, definition_id: str) -> None:
        """Retain the declared reader and exact operation identity."""
        self._factory = factory
        self._definition_id = definition_id

    def _capture(
        self, payload: InvoiceListRequest | InvoiceViewRequest, operation: PinnedAuthorityOperation
    ) -> InvoiceListResult | InvoiceViewResult:
        profile = str(payload.profile_id)
        ports = self._factory(bucket_id=profile, operation=operation)
        if ports.bucket_id != profile or ports.invoices.bucket_id != profile:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        with validating_governed_facts(operation):
            movements = transaction_catalogue_repository(bucket_id=profile)
            if movements.bucket_id != profile:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            if isinstance(payload, InvoiceViewRequest):
                return _capture_invoice_view(payload, ports, movements)
            if payload.limit is not None:
                return _capture_invoice_page(payload, payload.limit, ports, movements)
            catalogue = _own_invoices(ports.invoices.load_authenticated(), profile)
            if not len(catalogue):
                return InvoiceListResult(profile_id=payload.profile_id, kind=payload.kind, invoices=())
            documents = InvoiceDocumentIndex.read(ports.documents)
            return _capture_invoice_list(payload, catalogue, documents, movements.load().transactions)

    async def execute(
        self, request: OperationRequest[InvoiceListRequest | InvoiceViewRequest], context: OperationExecutorContext
    ) -> str | OperationRefusalEvidence:
        """Retain read/publication ownership until all encrypted operands settle."""
        payload = request.payload
        expected = (
            INVOICE_LIST_OPERATION_DEFINITION_ID
            if isinstance(payload, InvoiceListRequest)
            else INVOICE_VIEW_OPERATION_DEFINITION_ID
        )
        if request.definition_id != expected or request.definition_id != self._definition_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(self._definition_id)

        async def capture() -> str | OperationRefusalEvidence:
            result = await asyncio.to_thread(self._capture, payload, context.authority_operation)
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            if isinstance(result, InvoiceViewResult) and isinstance(result.outcome, InvoiceViewRefusal):
                return OperationRefusalEvidence(refusal_code=INVOICE_VIEW_REFUSAL_CODE, detail_ref=reference)
            return reference

        return await await_cancellation_complete(capture(), task_name="invoice-catalogue-read")


def _capture_invoice_list(
    payload: InvoiceListRequest,
    catalogue: StoredInvoiceCatalogue,
    documents: InvoiceDocumentIndex,
    transactions: Mapping[str, Transaction],
) -> InvoiceListResult:
    invoices = catalogue.values(kind=payload.kind)
    reverse_links: dict[str, dict[str, Transaction]] = {}
    for transaction_id, transaction in transactions.items():
        if transaction.invoice_id is not None:
            reverse_links.setdefault(transaction.invoice_id, {})[transaction_id] = transaction

    def snapshot(invoice: Invoice) -> CatalogueInvoiceSnapshot:
        linked = dict(reverse_links.get(invoice.invoice_id, {}))
        for transaction_id in invoice.linked_transaction_ids:
            if transaction_id in transactions:
                linked[transaction_id] = transactions[transaction_id]
        if invoice.payment_id is not None and invoice.payment_id in transactions:
            linked[invoice.payment_id] = transactions[invoice.payment_id]
        return CatalogueInvoiceSnapshot.from_invoice(invoice, documents=documents, transactions=linked)

    return InvoiceListResult(profile_id=payload.profile_id, kind=payload.kind, invoices=tuple(map(snapshot, invoices)))


def _own_invoices(catalogue: StoredInvoiceCatalogue, profile: str) -> StoredInvoiceCatalogue:
    """Return ``catalogue`` once every invoice it holds is known to belong to ``profile``."""
    if any(bucket_id != profile for bucket_id in catalogue.attributed_bucket_ids()):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return catalogue


def _linked_movements(
    invoices: Sequence[Invoice], movements: TransactionCatalogueRepositoryProtocol
) -> Mapping[str, Mapping[str, Transaction]]:
    """Return, for each of ``invoices``, the movements linked to it, read by key.

    A link is held by either record, so the movements read are the ones each
    invoice names and the ones that cite it. A ledger that cannot find the
    citing movements by key is read whole instead.
    """
    if not isinstance(movements, InvoiceCitingMovementsReaderProtocol):
        transactions = movements.load().transactions
        return {invoice.invoice_id: transactions for invoice in invoices}
    named: dict[str, list[str]] = {}
    for invoice in invoices:
        ids = list(invoice.linked_transaction_ids)
        if invoice.payment_id is not None:
            ids.append(invoice.payment_id)
        ids.extend(movements.transaction_ids_citing_invoice(invoice.invoice_id))
        named[invoice.invoice_id] = list(dict.fromkeys(ids))
    wanted = {transaction_id for ids in named.values() for transaction_id in ids}
    stored: Mapping[str, Transaction] = movements.load_by_ids(wanted).transactions
    return {
        invoice_id: {transaction_id: stored[transaction_id] for transaction_id in ids if transaction_id in stored}
        for invoice_id, ids in named.items()
    }


def _capture_invoice_page(
    payload: InvoiceListRequest,
    limit: int,
    ports: InvoiceInspectionReadPorts,
    movements: TransactionCatalogueRepositoryProtocol,
) -> InvoiceListResult:
    """Read one page of the list: the index names it, and only its invoices and their movements are read."""
    profile = str(payload.profile_id)
    position = None if payload.cursor is None else _page_position(payload.cursor)
    chosen: list[Invoice] = []
    more = True
    while more and len(chosen) < limit:
        pairs = ports.invoices.invoice_page(limit=limit, after=position)
        more = len(pairs) == limit
        stored = _own_invoices(ports.invoices.load_authenticated_by_ids(invoice_id for _, invoice_id in pairs), profile)
        for index, pair in enumerate(pairs):
            position = pair
            # An invoice removed since the index was read is simply not listed.
            invoice = stored.get(pair[1])
            if invoice is None or (payload.kind is not None and invoice.kind is not payload.kind):
                continue
            chosen.append(invoice)
            if len(chosen) == limit:
                more = more or index < len(pairs) - 1
                break
    documents = InvoiceDocumentIndex.read(ports.documents) if chosen else InvoiceDocumentIndex({})
    linked = _linked_movements(chosen, movements)
    return InvoiceListResult(
        profile_id=payload.profile_id,
        kind=payload.kind,
        invoices=tuple(
            CatalogueInvoiceSnapshot.from_invoice(invoice, documents=documents, transactions=linked[invoice.invoice_id])
            for invoice in chosen
        ),
        next_cursor=_page_cursor(position) if more and position is not None else None,
    )


def _capture_invoice_view(
    payload: InvoiceViewRequest,
    ports: InvoiceInspectionReadPorts,
    movements: TransactionCatalogueRepositoryProtocol,
) -> InvoiceViewResult:
    """Read the one invoice the selector names: its id from the index, then its row and its movements."""
    selector = payload.invoice_id.strip()
    try:
        candidates = ports.invoices.invoice_ids_with_prefix(selector) if selector else ()
        invoice_id = select_catalogue_invoice_id(candidates, payload.invoice_id)
        stored = _own_invoices(ports.invoices.load_authenticated_by_ids((invoice_id,)), str(payload.profile_id))
        invoice = stored.get(invoice_id)
        if invoice is None:
            raise InvoiceLookupRefusedError(reason=InvoiceLookupRefusalReason.NOT_FOUND, invoice_id=selector)
    except InvoiceLookupRefusedError as exc:
        outcome: InvoiceViewOutcome = InvoiceViewRefusal(reason=exc.reason, candidate_ids=exc.candidate_ids)
    else:
        outcome = InvoiceViewSuccess(
            invoice=CatalogueInvoiceSnapshot.from_invoice(
                invoice,
                documents=InvoiceDocumentIndex.read(ports.documents),
                transactions=_linked_movements((invoice,), movements)[invoice_id],
            )
        )
    return InvoiceViewResult(profile_id=payload.profile_id, invoice_id=payload.invoice_id, outcome=outcome)


def _definition(
    definition_id: str,
    request_type: type[BaseModel],
    result_type: type[BaseModel],
    factory: InvoiceInspectionReadPortsFactory,
    *,
    private_request: bool,
) -> OperationDefinition:
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=result_type,
        executor_type=InvoiceCatalogueReadExecutor,
        build=lambda: InvoiceCatalogueReadExecutor(factory, definition_id),
        capabilities=OperationCapabilities(
            durability=OperationDurability.RECORDED,
            cancellation=OperationCancellation.UNSUPPORTED,
            deadline=OperationDeadline.ABSENT,
            replay=OperationReplayPolicy.IDEMPOTENT_SUBMIT,
            baseline=OperationBaselinePolicy.NONE,
            request_storage=OperationRequestStoragePolicy.for_private_request(private_request),
            sensitive_input=OperationSensitiveInputPolicy.SECURE_REFERENCE
            if private_request
            else OperationSensitiveInputPolicy.NONE,
            conflict_scope=OperationConflictScope.DEFINITION_SUBJECT,
            owned_resources=frozenset(),
            permitted_effects=frozenset({OperationEffect.NONE, OperationEffect.UNKNOWN}),
            close_policy=OperationClosePolicy.DETACH_ALLOWED,
        ),
        refusal_detail_codes=frozenset({INVOICE_VIEW_REFUSAL_CODE}) if private_request else frozenset(),
    )


def build_invoice_list_definition(factory: InvoiceInspectionReadPortsFactory) -> OperationDefinition:
    """Declare a whole-profile catalogue inventory without mutation capability."""
    return _definition(
        INVOICE_LIST_OPERATION_DEFINITION_ID, InvoiceListRequest, InvoiceListResult, factory, private_request=False
    )


def build_invoice_view_definition(factory: InvoiceInspectionReadPortsFactory) -> OperationDefinition:
    """Declare selected-record inspection with encrypted request/refusal custody."""
    return _definition(
        INVOICE_VIEW_OPERATION_DEFINITION_ID, InvoiceViewRequest, InvoiceViewResult, factory, private_request=True
    )


def resolve_invoice_read_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require all periods because catalogue discovery and prefix matching span years."""
    payload = request.payload
    if not isinstance(payload, (InvoiceListRequest, InvoiceViewRequest)):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    expected = (
        INVOICE_LIST_OPERATION_DEFINITION_ID
        if isinstance(payload, InvoiceListRequest)
        else INVOICE_VIEW_OPERATION_DEFINITION_ID
    )
    if request.definition_id != expected:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    return resolve_ledger_read_access(request, context, profile_id=payload.profile_id, periods=frozenset())


def build_invoice_list_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Expose independently typed inventory output behind the shared access policy."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceListProjection,
        result_projector=project_invoice_list_result,
        access_resolver=resolve_invoice_read_access,
    )


def build_invoice_view_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Expose a guarded selected record or explicitly registered refusal detail."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceViewProjection,
        result_projector=project_invoice_view_result,
        access_resolver=resolve_invoice_read_access,
    )
