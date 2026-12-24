"""Recorded invoice inspection under exact-profile, whole-period authority.

Both reads open the authenticated stored catalogue and validate only the
invoices they return: the list each invoice it lists, the view the one invoice
it selects. Selection itself reads stored ids alone.

Core types: :class:`~cadrumo.domain.invoices.catalogue.StoredInvoiceCatalogue`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.errors.hierarchy import CoreValidationError, InternalInvariantError
from ...core.hex import Hex64Str
from ...core.identity.hex_ids import InvoiceId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    OperationEffect,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.invoices.catalogue import StoredInvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.invoices.validation_pass import invoice_validation_pass
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.models import Transaction
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..ledger.protocols import InvoiceCitingMovementsReaderProtocol
from ..ledger.read_access import resolve_ledger_read_access
from ..ledger.transaction_repository import transaction_catalogue_repository
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import (
    EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    EPHEMERAL_SECURE_INPUT_READ_CAPABILITIES,
)
from ..operations.models import CredentialFreeOperationRequest, OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.page_contract import (
    KEYED_NARROWING_MAX,
    PAGE_LIMIT_DEFAULT,
    PageCursor,
    PageCursorRefusedError,
    PageLimit,
    PagePosition,
    PageRequest,
    PageResult,
    encode_page_cursor,
    keyed_narrowing,
    page_position,
)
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
#: Longest invoice number a list narrowing looks up; a longer one names no stored invoice's lookup worth a read.
_INVOICE_NUMBER_MAX = 256


class InvoiceListRequest(CredentialFreeOperationRequest):
    """Inspect one page of the canonical catalogue, optionally of one kind.

    The list returns at most ``limit`` invoices, newest issue date first, and
    the result names the ``cursor`` of the page after it; only that page is
    read. Every invoice is read by following that cursor to its end.
    ``issued_from`` and ``issued_to`` keep the invoices issued on those days
    and between them.

    ``invoice_ids`` narrows the list to those invoices, ``transaction_ids``
    to the invoices that cite those movements, and ``invoice_numbers`` to the
    invoices carrying exactly one of those numbers; each is read by key and
    served newest first in one page with no cursor.
    """

    profile_id: UUID
    kind: InvoiceKind | None = None
    issued_from: date | None = None
    issued_to: date | None = None
    invoice_ids: tuple[InvoiceId, ...] | None = Field(default=None, min_length=1, max_length=KEYED_NARROWING_MAX)
    transaction_ids: tuple[Hex64Str, ...] | None = Field(default=None, min_length=1, max_length=KEYED_NARROWING_MAX)
    invoice_numbers: tuple[Annotated[str, Field(min_length=1, max_length=_INVOICE_NUMBER_MAX)], ...] | None = Field(
        default=None, min_length=1, max_length=KEYED_NARROWING_MAX
    )
    limit: PageLimit = PAGE_LIMIT_DEFAULT
    cursor: PageCursor | None = None

    @model_validator(mode="after")
    def _narrowed_one_way(self) -> Self:
        narrowed = keyed_narrowing(
            {
                "invoice_ids": self.invoice_ids,
                "transaction_ids": self.transaction_ids,
                "invoice_numbers": self.invoice_numbers,
            },
            cursor=self.cursor,
        )
        if narrowed is not None and (self.issued_from is not None or self.issued_to is not None):
            raise ValueError(f"a narrowing by {narrowed} takes no issue dates")
        if self.issued_from is not None and self.issued_to is not None and self.issued_to < self.issued_from:
            raise ValueError("issued_to must not precede issued_from")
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


def _listed_after(position: PagePosition) -> tuple[date, str] | None:
    """Return the ``(issue date, invoice id)`` the page starts after, refusing a cursor that names anything else."""
    if position.after is None:
        return None
    match position.after:
        case (str() as issued, str() as invoice_id) if invoice_id and all(
            character in "0123456789abcdef" for character in invoice_id
        ):
            try:
                return date.fromisoformat(issued), invoice_id
            except ValueError:
                raise PageCursorRefusedError from None
        case _:
            raise PageCursorRefusedError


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


class InvoiceListResult(PageResult[CatalogueInvoiceSnapshot]):
    """Encrypted page of the inventory with the exact request scope."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    kind: InvoiceKind | None

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_invoices(self.profile_id, self.kind, self.items)
        return self


class InvoiceListProjection(PageResult[CatalogueInvoiceSnapshot]):
    """Independent authorized frontend schema of one page of the inventory."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    kind: InvoiceKind | None

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _validate_invoices(self.profile_id, self.kind, self.items)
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
        items=private.items,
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
                return _capture_invoice_view(payload, ports, movements, authority=operation)
            return _capture_invoice_page(payload, ports, movements, authority=operation)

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


def _own_invoices(catalogue: StoredInvoiceCatalogue, profile: str) -> StoredInvoiceCatalogue:
    """Return ``catalogue`` once every invoice it holds is known to belong to ``profile``."""
    if any(bucket_id != profile for bucket_id in catalogue.attributed_bucket_ids()):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return catalogue


def _linked_movements(
    invoices: Sequence[Invoice],
    movements: TransactionCatalogueRepositoryProtocol,
    *,
    operation: PinnedAuthorityOperation,
) -> Mapping[str, Mapping[str, Transaction]]:
    """Return, for each of ``invoices``, the movements linked to it, read by key.

    A link is held by either record, so the movements read are the ones each
    invoice names and the ones that cite it.
    """
    if not isinstance(movements, InvoiceCitingMovementsReaderProtocol):
        raise InternalInvariantError(
            "an invoice's linked movements need the ledger's keyed read of the movements citing it"
        )
    # One keyed read answers for every invoice listed; a read per invoice made a page cost its length in queries.
    citing = movements.transaction_ids_citing_invoices(
        tuple(invoice.invoice_id for invoice in invoices), operation=operation
    )
    named: dict[str, list[str]] = {}
    for invoice in invoices:
        ids = list(invoice.linked_transaction_ids)
        if invoice.payment_id is not None:
            ids.append(invoice.payment_id)
        ids.extend(citing[invoice.invoice_id])
        named[invoice.invoice_id] = list(dict.fromkeys(ids))
    wanted = {transaction_id for ids in named.values() for transaction_id in ids}
    stored: Mapping[str, Transaction] = movements.load_by_ids(wanted, operation=operation).transactions
    return {
        invoice_id: {transaction_id: stored[transaction_id] for transaction_id in ids if transaction_id in stored}
        for invoice_id, ids in named.items()
    }


@dataclass(frozen=True, slots=True)
class _PaymentGroupReads:
    """The movements each read invoice's payment group holds, and the invoices sharing them."""

    movements: Mapping[str, Mapping[str, Transaction]]
    sharing: Mapping[str, Invoice]


def _payment_group_reads(
    invoices: Sequence[Invoice],
    ports: InvoiceInspectionReadPorts,
    movements: TransactionCatalogueRepositoryProtocol,
    *,
    profile: str,
    operation: PinnedAuthorityOperation,
) -> _PaymentGroupReads:
    """Read, by key, the other invoices the read invoices' movements pay, and those invoices' movements.

    A movement may pay several invoices, so what it pays of one depends on the
    others; reading them lets the payment be shared out rather than counted
    whole against each. Nothing else of either catalogue is read.
    """
    linked = _linked_movements(invoices, movements, operation=operation)
    movement_ids = sorted({transaction_id for found in linked.values() for transaction_id in found})
    known = {invoice.invoice_id for invoice in invoices}
    wanted = {
        movement.invoice_id
        for found in linked.values()
        for movement in found.values()
        if movement.invoice_id is not None
    }
    if movement_ids:
        citing = ports.invoices.invoice_ids_citing_transactions(movement_ids)
        wanted.update(invoice_id for invoice_ids in citing.values() for invoice_id in invoice_ids)
    wanted -= known
    others: list[Invoice] = []
    if wanted:
        stored = _own_invoices(ports.invoices.load_authenticated_by_ids(sorted(wanted), operation=operation), profile)
        with invoice_validation_pass(operation) as memo:
            others = [
                invoice
                for invoice_id in sorted(wanted)
                if (invoice := stored.get(invoice_id, authority=operation, memo=memo))
            ]
    pool = {transaction_id: movement for found in linked.values() for transaction_id, movement in found.items()}
    if others:
        for found in _linked_movements(others, movements, operation=operation).values():
            pool.update(found)
    group_movements = {
        invoice.invoice_id: {**pool, **linked[invoice.invoice_id]} if others else linked[invoice.invoice_id]
        for invoice in invoices
    }
    return _PaymentGroupReads(
        movements=group_movements,
        sharing={invoice.invoice_id: invoice for invoice in (*invoices, *others)},
    )


def _named_invoice_ids(payload: InvoiceListRequest, ports: InvoiceInspectionReadPorts) -> tuple[str, ...] | None:
    """Return the ids a keyed narrowing names, each found by key, or ``None`` for a list that is not narrowed."""
    if payload.invoice_ids is not None:
        return payload.invoice_ids
    if payload.transaction_ids is not None:
        found = ports.invoices.invoice_ids_citing_transactions(payload.transaction_ids)
    elif payload.invoice_numbers is not None:
        found = ports.invoices.invoice_ids_with_numbers(payload.invoice_numbers)
    else:
        return None
    return tuple(dict.fromkeys(invoice_id for ids in found.values() for invoice_id in ids))


def _capture_invoice_page(
    payload: InvoiceListRequest,
    ports: InvoiceInspectionReadPorts,
    movements: TransactionCatalogueRepositoryProtocol,
    *,
    authority: PinnedAuthorityOperation,
) -> InvoiceListResult:
    """Read one page of the list: the index names it, and only its invoices and their movements are read."""
    profile = str(payload.profile_id)
    asked = page_position(
        PageRequest(limit=payload.limit, cursor=payload.cursor),
        operation=INVOICE_LIST_OPERATION_DEFINITION_ID,
        profile_id=payload.profile_id,
    )
    limit = asked.limit
    position = _listed_after(asked)
    chosen: list[Invoice] = []
    named = _named_invoice_ids(payload, ports)
    more = named is None
    # One pass for the page: its invoices ask the registry the same questions, answered once.
    with invoice_validation_pass(authority) as memo:
        if named is not None:
            stored = _own_invoices(ports.invoices.load_authenticated_by_ids(named, operation=authority), profile)
            found = (stored.get(invoice_id, authority=authority, memo=memo) for invoice_id in stored.invoice_ids())
            chosen = sorted(
                (
                    invoice
                    for invoice in found
                    if invoice is not None and (payload.kind is None or invoice.kind is payload.kind)
                ),
                key=lambda invoice: (invoice.issued_at, invoice.invoice_id),
                reverse=True,
            )
            if len(chosen) > limit:
                raise CoreValidationError("more invoices answer this narrowing than the page limit allows")
        while more and len(chosen) < limit:
            pairs = ports.invoices.invoice_page(
                limit=limit, after=position, issued_from=payload.issued_from, issued_to=payload.issued_to
            )
            more = len(pairs) == limit
            stored = _own_invoices(
                ports.invoices.load_authenticated_by_ids((invoice_id for _, invoice_id in pairs), operation=authority),
                profile,
            )
            for index, pair in enumerate(pairs):
                position = pair
                # An invoice removed since the index was read is simply not listed.
                invoice = stored.get(pair[1], authority=authority, memo=memo)
                if invoice is None or (payload.kind is not None and invoice.kind is not payload.kind):
                    continue
                chosen.append(invoice)
                if len(chosen) == limit:
                    more = more or index < len(pairs) - 1
                    break
    documents = InvoiceDocumentIndex.read(ports.documents, [invoice.invoice_id for invoice in chosen])
    groups = _payment_group_reads(chosen, ports, movements, profile=profile, operation=authority)
    return InvoiceListResult(
        profile_id=payload.profile_id,
        kind=payload.kind,
        items=tuple(
            CatalogueInvoiceSnapshot.from_invoice(
                invoice,
                documents=documents,
                transactions=groups.movements[invoice.invoice_id],
                sharing=groups.sharing,
                authority=authority,
            )
            for invoice in chosen
        ),
        next_cursor=(
            encode_page_cursor(
                (position[0].isoformat(), position[1]),
                operation=INVOICE_LIST_OPERATION_DEFINITION_ID,
                profile_id=payload.profile_id,
            )
            if more and position is not None
            else None
        ),
    )


def _capture_invoice_view(
    payload: InvoiceViewRequest,
    ports: InvoiceInspectionReadPorts,
    movements: TransactionCatalogueRepositoryProtocol,
    *,
    authority: PinnedAuthorityOperation,
) -> InvoiceViewResult:
    """Read the one invoice the selector names: its id from the index, then its row and its movements."""
    selector = payload.invoice_id.strip()
    try:
        candidates = ports.invoices.invoice_ids_with_prefix(selector) if selector else ()
        invoice_id = select_catalogue_invoice_id(candidates, payload.invoice_id)
        stored = _own_invoices(
            ports.invoices.load_authenticated_by_ids((invoice_id,), operation=authority), str(payload.profile_id)
        )
        invoice = stored.get(invoice_id, authority=authority)
        if invoice is None:
            raise InvoiceLookupRefusedError(reason=InvoiceLookupRefusalReason.NOT_FOUND, invoice_id=selector)
    except InvoiceLookupRefusedError as exc:
        outcome: InvoiceViewOutcome = InvoiceViewRefusal(reason=exc.reason, candidate_ids=exc.candidate_ids)
    else:
        groups = _payment_group_reads(
            (invoice,), ports, movements, profile=str(payload.profile_id), operation=authority
        )
        outcome = InvoiceViewSuccess(
            invoice=CatalogueInvoiceSnapshot.from_invoice(
                invoice,
                documents=InvoiceDocumentIndex.read(ports.documents, (invoice_id,)),
                transactions=groups.movements[invoice_id],
                sharing=groups.sharing,
                authority=authority,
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
        capabilities=EPHEMERAL_SECURE_INPUT_READ_CAPABILITIES
        if private_request
        else EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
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
