"""Encrypted ledger selection under the exact profile and canonical filter scope.

Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, TypeAdapter, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.gasto_capital_inmobiliario import GastoCapitalInmobiliario
from ...core.i18n.render import tr
from ...core.ledger_sort import LedgerSortField, LedgerSortOrder
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.categories.public_payee import DatedPublicPayees
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.iva_ledger_classification import is_received_outside_iva_scope, iva_category_by_spending_category
from ..aggregation.received_invoice_withholding import (
    MovementWithholding,
    page_has_received_retencion,
    received_invoice_movement_withholding,
)
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import EPHEMERAL_SECURE_INPUT_READ_CAPABILITIES
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.page_contract import (
    PAGE_LIMIT_DEFAULT,
    PageCursor,
    PageLimit,
    PageRequest,
    PageResult,
    encode_page_cursor,
    page_position,
)
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_profile_operation_identity
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.second_process_read import reads_in_second_process
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..review.errors import FilterParseError
from ..review.filter import LedgerReviewFilterSpec, ledger_filter_grammar, ledger_filter_refusal
from ..user_profile.access_errors import ProfileAccessRefusedError
from .actions_common import display_decimal
from .entry_option_families import LEDGER_LINK_FIELDS, served_link_fields
from .entry_options_operation import ENTRY_OPTION_LABEL_PREFIX
from .linked_invoice_classification import linked_invoice_classification
from .linked_invoice_kind import InvoiceLookup, movement_takes_expense_category
from .list_months import listed_page_from_months
from .list_query import LedgerTransactionListQuery, query_ledger_transaction_list
from .manual_read import ledger_transaction_payload_fields
from .models import LedgerAmountInconsistencyPayload
from .protocols import InvoiceCitingMovementsReaderProtocol
from .public_payee_classification import public_payee_classification
from .read_access import resolve_ledger_read_access
from .read_ports import LedgerReadPorts, LedgerReadPortsFactory
from .review_projection import ledger_transaction_review_status
from .transaction_projection import (
    LedgerAmountInconsistencyProjection,
    LedgerLinkedInvoiceClassificationProjection,
    LedgerMovementWithholdingProjection,
    LedgerPublicPayeeClassificationProjection,
    LedgerTransactionReviewProjection,
    classification_reason_source,
    classification_reason_words,
)

_CONCEPT_WORDS_PREFIX: Final = f"{ENTRY_OPTION_LABEL_PREFIX}gasto_capital_inmobiliario."
"""Where the words of a rental expense concept live; the entry options serve the same words."""


def rental_expense_concept_words(concept: GastoCapitalInmobiliario | None, language: OutputLanguage) -> str | None:
    """The words that name a row's rental expense concept in ``language``; ``None`` for a row without one."""
    return None if concept is None else tr(f"{_CONCEPT_WORDS_PREFIX}{concept}", locale=language.value)


def iva_scope_words(
    transaction: Transaction,
    language: OutputLanguage,
    *,
    operation: PinnedAuthorityOperation,
) -> str | None:
    """Why a row stating no IVA category is outside IVA by its spending category, in ``language``; else ``None``."""
    if iva_category_by_spending_category(transaction, operation=operation) is None or not is_received_outside_iva_scope(
        transaction, operation=operation
    ):
        return None
    return tr(
        "application.ledger.iva_scope.outside_by_spending_category",
        locale=language.value,
        category=tr(f"desktop.ledger.category.{transaction.category_id}", locale=language.value),
    )


def _withholding_projection(withholding: MovementWithholding) -> LedgerMovementWithholdingProjection:
    return LedgerMovementWithholdingProjection(
        invoice_id=withholding.invoice_id,
        invoice_number=withholding.invoice_number,
        modelo=withholding.modelo,
        scheme=None if withholding.scheme is None else withholding.scheme.value,
        retencion=None if withholding.retencion is None else display_decimal(withholding.retencion),
        recognised_on=None if withholding.recognised_on is None else withholding.recognised_on.isoformat(),
        held_back=None if withholding.held_back is None else withholding.held_back.value,
    )


_LISTED_ROWS: Final = TypeAdapter(tuple[LedgerTransactionReviewProjection, ...])


def ledger_list_rows(
    transactions: Sequence[Transaction],
    *,
    withholding: Mapping[str, tuple[MovementWithholding, ...]] | None = None,
    invoices: InvoiceLookup | None = None,
    language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerTransactionReviewProjection, ...]:
    """The listed rows of ``transactions``, in their order, validated as one page.

    A row is the canonical payload plus the list's own facts, its reason's
    words said in ``language``. ``withholding`` is, by movement, what the
    invoices it pays leave on it, as the declarations read it; a movement it
    does not name pays none that states a retención. ``invoices`` finds the
    catalogue invoice a movement is linked to, whose kind decides whether its
    document makes it a purchase; omitted, the movements are read as linked to
    none.

    Each row's facts are read from its transaction once and the page is checked
    against the served contract in a single pass, so a page costs its rows and
    not a model round trip for each of them.
    """
    lookup: InvoiceLookup = invoices if invoices is not None else dict[str, Invoice]()
    held = withholding if withholding is not None else dict[str, tuple[MovementWithholding, ...]]()
    # One reader of the registry's public payees for the page.
    public_payees = DatedPublicPayees(operation)
    link_fields = tuple(
        (spec.field, served.model_dump())
        for spec, served in zip(LEDGER_LINK_FIELDS, served_link_fields(language), strict=True)
    )
    return _LISTED_ROWS.validate_python(
        tuple(
            _listed_row_facts(
                transaction,
                withholding=held.get(transaction.transaction_id, ()),
                invoices=lookup,
                language=language,
                operation=operation,
                public_payees=public_payees,
                link_fields=link_fields,
            )
            for transaction in transactions
        )
    )


def _listed_row_facts(
    transaction: Transaction,
    *,
    withholding: tuple[MovementWithholding, ...],
    invoices: InvoiceLookup,
    language: OutputLanguage,
    operation: PinnedAuthorityOperation,
    public_payees: DatedPublicPayees,
    link_fields: Sequence[tuple[str, Mapping[str, object]]],
) -> dict[str, object]:
    """One listed row's facts under the served contract's names, before the page is validated."""
    stored = ledger_transaction_payload_fields(transaction, authority=operation)
    income = stored["m210_income_classification"]
    if isinstance(income, BaseModel):
        stored["m210_income_classification"] = income.model_dump(mode="json")
    mark = stored["amount_inconsistency"]
    if isinstance(mark, LedgerAmountInconsistencyPayload):
        stored["amount_inconsistency"] = LedgerAmountInconsistencyProjection.from_payload(mark, language=language)
    stored["link_fields"] = tuple({**served, "value": stored[field]} for field, served in link_fields)
    source = classification_reason_source(transaction.classification_reason)
    words = classification_reason_words(source, language)
    concept_words = rental_expense_concept_words(transaction.gasto_capital_inmobiliario, language)
    scope_words = iva_scope_words(transaction, language, operation=operation)
    classification = linked_invoice_classification(transaction, invoices)
    payee_offer = public_payee_classification(transaction, payees=public_payees)
    return {
        "transaction": stored,
        "review_status": ledger_transaction_review_status(transaction),
        "takes_expense_category": movement_takes_expense_category(transaction, invoices),
        "group_label": transaction.group_label,
        "own_account_id": transaction.own_account_id,
        "classification_reason_source": source,
        "classification_reason_words": words,
        "classification_reason_words_language": language if words else None,
        "withholding": tuple(_withholding_projection(item) for item in withholding),
        "gasto_capital_inmobiliario_words": concept_words,
        "gasto_capital_inmobiliario_words_language": None if concept_words is None else language,
        "iva_scope_words": scope_words,
        "iva_scope_words_language": None if scope_words is None else language,
        "public_payee_classification": (
            None
            if payee_offer is None
            else LedgerPublicPayeeClassificationProjection(
                payee=payee_offer.payee, offered=payee_offer.offered, category_id=payee_offer.category.value
            )
        ),
        "linked_invoice_classification": (
            None if classification is None else LedgerLinkedInvoiceClassificationProjection.from_reading(classification)
        ),
    }


def listed_movement_invoices(
    transactions: Sequence[Transaction], *, ports: LedgerReadPorts, operation: PinnedAuthorityOperation
) -> InvoiceCatalogue:
    """Read, by key, the invoices the listed ``transactions`` are linked to from either record.

    A link is one fact stored on both records, and a record written before the
    two were kept together can hold it alone, so the invoices read are the ones
    a movement names and the ones that cite a movement. Nothing else of the
    catalogue is read, whatever it holds.
    """
    if not transactions:
        return InvoiceCatalogue()
    citing = ports.invoice_repository.invoice_ids_citing_transactions(
        tuple(transaction.transaction_id for transaction in transactions)
    )
    wanted = {transaction.invoice_id for transaction in transactions if transaction.invoice_id is not None}
    wanted.update(invoice_id for invoice_ids in citing.values() for invoice_id in invoice_ids)
    return ports.invoice_repository.load_by_ids(sorted(wanted), operation=operation) if wanted else InvoiceCatalogue()


def listed_movement_withholding(
    transactions: Sequence[Transaction], *, bucket_id: str, ports: LedgerReadPorts, invoices: InvoiceCatalogue
) -> Mapping[str, tuple[MovementWithholding, ...]]:
    """Read, for the listed ``transactions``, the retención each carries through the declarations' own reading.

    ``invoices`` is the :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`
    of the invoices the listed movements are linked to.

    An invoice's retención is shared among all its payments, and a payment
    outside the listed window changes each one's share. So the other payments
    of each such invoice are read as well, by key: the movements the invoice
    names and the ones that cite it. No other movement is read.
    """
    if not page_has_received_retencion(invoices, tuple(transactions), bucket_id=bucket_id):
        return dict[str, tuple[MovementWithholding, ...]]()
    listed = {transaction.transaction_id: transaction for transaction in transactions}
    repository = ports.transaction_repository
    paying = {transaction_id for invoice in invoices.values() for transaction_id in invoice.linked_transaction_ids}
    if not isinstance(repository, InvoiceCitingMovementsReaderProtocol):
        raise InternalInvariantError(
            "a listed retención needs the ledger's keyed read of the movements citing an invoice"
        )
    citing = repository.transaction_ids_citing_invoices(tuple(invoices.invoices), operation=ports.operation)
    paying.update(transaction_id for transaction_ids in citing.values() for transaction_id in transaction_ids)
    others = repository.load_by_ids(sorted(paying - set(listed)), operation=ports.operation).transactions
    movements = TransactionCatalogue.from_transactions((*listed.values(), *others.values()), authority=ports.operation)
    found = received_invoice_movement_withholding(
        invoices,
        movements,
        bucket_id=bucket_id,
        authority=ports.operation,
    )
    return {transaction_id: rows for transaction_id, rows in found.items() if transaction_id in listed}


LEDGER_LIST_OPERATION_DEFINITION_ID = "ledger.list"


class LedgerListRequest(BaseModel):
    """Private filter input stored only in the encrypted operand repository."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    filters: tuple[str, ...] = Field(
        default=(),
        description=(
            f"{ledger_filter_grammar()} A text search, by_group, exclude_llm_rejected and any sort_by other than date "
            "are answered only with period and year."
        ),
    )
    group: str | None = None
    by_group: bool = False
    limit: PageLimit = PAGE_LIMIT_DEFAULT
    cursor: PageCursor | None = None
    sort_by: LedgerSortField | None = None
    sort_order: LedgerSortOrder = LedgerSortOrder.ASC
    exclude_llm_rejected: bool = False
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE

    def filter_spec(self) -> LedgerReviewFilterSpec:
        """Resolve scope and execution through the same canonical grammar."""
        try:
            return LedgerReviewFilterSpec.from_strings(self.filters)
        except FilterParseError as error:
            raise ValueError(ledger_filter_refusal(self.filters, error)) from None

    @model_validator(mode="after")
    def valid_filters(self) -> LedgerListRequest:
        """Refuse invalid clauses without echoing private values in diagnostics."""
        self.filter_spec()
        return self


class LedgerListProjection(PageResult[LedgerTransactionReviewProjection]):
    """One page of the selected rows, in the listing's order, and how many rows the selection holds."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    total: NonNegativeInt
    by_group: bool

    @model_validator(mode="after")
    def consistent_window(self) -> LedgerListProjection:
        """Reject a page larger than its selection, one that repeats a row, or one that ends a longer selection."""
        if len(self.items) > self.total:
            raise ValueError("ledger page holds more rows than its selection")
        if self.next_cursor is not None and len(self.items) >= self.total:
            raise ValueError("ledger page names a next page its selection cannot hold")
        if len({row.transaction.transaction_id for row in self.items}) != len(self.items):
            raise ValueError("ledger page repeats a transaction")
        return self


@reads_in_second_process
class LedgerListExecutor:
    """Host the canonical list query without frontend persistence access."""

    def __init__(self, ports: LedgerReadPortsFactory) -> None:
        """Retain the exact-profile port factory."""
        self._ports = ports

    async def execute(self, request: OperationRequest[LedgerListRequest], context: OperationExecutorContext) -> str:
        """Publish selected financial facts as an encrypted no-effect result."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_LIST_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_profile_operation_identity(request, context, payload.profile_id)
        await context.events.phase(LEDGER_LIST_OPERATION_DEFINITION_ID)

        def read() -> LedgerListProjection:
            operation = context.authority_operation
            ports = self._ports(bucket_id=bucket_id, operation=operation)
            if ports.transaction_repository.bucket_id != bucket_id or ports.operation is not operation:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            position = page_position(
                PageRequest(limit=payload.limit, cursor=payload.cursor),
                operation=LEDGER_LIST_OPERATION_DEFINITION_ID,
                profile_id=payload.profile_id,
            )
            query = LedgerTransactionListQuery(
                spec=payload.filter_spec(),
                group=payload.group,
                by_group=payload.by_group,
                limit=position.limit,
                after=position.after,
                sort_by=payload.sort_by,
                sort_order=payload.sort_order,
                exclude_llm_rejected=payload.exclude_llm_rejected,
            )

            def list_rows(
                movements: Sequence[Transaction], with_invoices: bool
            ) -> tuple[LedgerTransactionReviewProjection, ...]:
                if not with_invoices:
                    return ledger_list_rows(movements, language=payload.output_language, operation=operation)
                # Only what these rows are linked to is read: a page costs the same whatever the ledger holds.
                invoices = listed_movement_invoices(movements, ports=ports, operation=operation)
                return ledger_list_rows(
                    movements,
                    withholding=listed_movement_withholding(
                        movements, bucket_id=bucket_id, ports=ports, invoices=invoices
                    ),
                    invoices=invoices,
                    language=payload.output_language,
                    operation=operation,
                )

            kept = listed_page_from_months(
                query,
                bucket_id=bucket_id,
                ports=ports,
                store=ports.month_result_store,
                language=payload.output_language,
                list_rows=list_rows,
                operation=operation,
            )
            if kept is not None:
                items, total, next_after = kept
                return LedgerListProjection(
                    profile_id=payload.profile_id,
                    items=items,
                    next_cursor=(
                        None
                        if next_after is None
                        else encode_page_cursor(
                            next_after, operation=LEDGER_LIST_OPERATION_DEFINITION_ID, profile_id=payload.profile_id
                        )
                    ),
                    total=total,
                    by_group=payload.by_group,
                )
            page = query_ledger_transaction_list(query, bucket_id=bucket_id, ports=ports, operation=operation)
            if page.bucket_id != bucket_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            return LedgerListProjection(
                profile_id=payload.profile_id,
                items=list_rows(tuple(item.transaction for item in page.results), True),
                next_cursor=(
                    None
                    if page.next_after is None
                    else encode_page_cursor(
                        page.next_after, operation=LEDGER_LIST_OPERATION_DEFINITION_ID, profile_id=payload.profile_id
                    )
                ),
                total=page.total,
                by_group=payload.by_group,
            )

        return await capture_read_result(context, read, task_name="ledger-list")


def build_ledger_list_definition(ports: LedgerReadPortsFactory) -> OperationDefinition:
    """Register a private-query read without commit or provider authority."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_LIST_OPERATION_DEFINITION_ID,
        request_type=LedgerListRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerListProjection,
        executor_type=LedgerListExecutor,
        build=lambda: LedgerListExecutor(ports),
        capabilities=EPHEMERAL_SECURE_INPUT_READ_CAPABILITIES,
        public_error_detail=True,
    )


def resolve_ledger_list_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Derive period authority from the immutable canonical filter, never caller scope hints."""
    if request.definition_id != LEDGER_LIST_OPERATION_DEFINITION_ID or not isinstance(
        request.payload, LedgerListRequest
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    period = request.payload.filter_spec().period
    return resolve_ledger_read_access(
        request,
        context,
        profile_id=request.payload.profile_id,
        periods=frozenset({period}) if period is not None else frozenset(),
    )


def build_ledger_list_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind encrypted selection schemas to canonical period-scope evaluation."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerListProjection,
        access_resolver=resolve_ledger_list_access,
    )
