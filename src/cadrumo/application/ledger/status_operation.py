"""Registered encrypted ledger status under whole-profile read authority.

The status reads the period's :class:`~cadrumo.domain.transactions.models.TransactionCatalogue` and the filings'
:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision` records whose ledger snapshots name further
rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from uuid import UUID

from pydantic import BaseModel, NonNegativeInt, field_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.errors.hierarchy import InternalInvariantError
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.models import TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..aggregation.ledger_filing_snapshot import CURRENT_FINGERPRINT_FIELD_SET_VERSION
from ..modelo.filed_register_reader import filed_invoice_reader, filed_register_reader
from ..modelo.verification_repository_ports import VerificationRepositoryBundleFactory
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_profile_operation_identity
from ..operations.public_period import PublicPeriod
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPortsFactory
from .business_money import read_month_totals
from .manual_read import require_summary_period_span, summarize_manual_transactions
from .models import LedgerStatusReport
from .preflight import LedgerPreflightReport, load_period_preflight_catalogue, preflight_ledger_tax_readiness
from .preflight_operation import LedgerPreflightProjection
from .read_access import resolve_ledger_request_read_access
from .readiness_outcomes import flagged_transaction_ids, readiness_report
from .readiness_query import LedgerReadinessIssueV1, ledger_readiness_issues
from .stale_filing_query import LedgerStaleFilingV1, read_stale_ledger_filings
from .state_counts import ledger_state_tally

LEDGER_STATUS_OPERATION_DEFINITION_ID = "ledger.status"


class LedgerStatusRequest(CredentialFreeOperationRequest):
    """Optional period scoping the counts, money totals and readiness; filing history remains global.

    With a period, only that period's rows are decrypted, so the counts are the
    period's rows by their ledger filing date; without one they span the bucket.
    """

    profile_id: UUID
    period: PublicPeriod | None = None


class LedgerStatusReadinessIssueProjection(BaseModel):
    """JSON-stable readiness facts with exact decimal strings for encrypted storage."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: str
    reason: str
    detail: str
    transaction_present: bool
    business_classification: str | None = None
    category_id: str | None = None
    taxable_base: str | None = None
    iva_rate: str | None = None
    iva_amount: str | None = None

    @field_validator("taxable_base", "iva_rate", "iva_amount")
    @classmethod
    def _require_decimal_text(cls, value: str | None) -> str | None:
        """Reject malformed decimal text without ever routing through float."""
        if value is not None:
            try:
                parsed = Decimal(value)
            except InvalidOperation as error:
                raise ValueError("readiness issue decimal facts must be decimal strings") from error
            if not parsed.is_finite():
                raise ValueError("readiness issue decimal facts must be finite")
        return value

    @classmethod
    def from_issue(cls, issue: LedgerReadinessIssueV1) -> LedgerStatusReadinessIssueProjection:
        """Project one canonical readiness issue into a strict JSON-safe shape."""
        return cls(
            transaction_id=issue.transaction_id,
            reason=issue.reason,
            detail=issue.detail,
            transaction_present=issue.transaction_present,
            business_classification=issue.business_classification,
            category_id=issue.category_id,
            taxable_base=str(issue.taxable_base) if issue.taxable_base is not None else None,
            iva_rate=str(issue.iva_rate) if issue.iva_rate is not None else None,
            iva_amount=str(issue.iva_amount) if issue.iva_amount is not None else None,
        )

    def to_issue(self) -> LedgerReadinessIssueV1:
        """Restore the canonical issue using exact ``Decimal(str)`` conversion."""
        return LedgerReadinessIssueV1(
            transaction_id=self.transaction_id,
            reason=self.reason,
            detail=self.detail,
            transaction_present=self.transaction_present,
            business_classification=self.business_classification,
            category_id=self.category_id,
            taxable_base=Decimal(self.taxable_base) if self.taxable_base is not None else None,
            iva_rate=Decimal(self.iva_rate) if self.iva_rate is not None else None,
            iva_amount=Decimal(self.iva_amount) if self.iva_amount is not None else None,
        )


class LedgerStatusProjection(BaseModel):
    """Strict encrypted snapshot preserving all existing status result facts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    period: PublicPeriod | None
    business_income_total: str
    business_expense_total: str
    business_net_total: str
    total_count: NonNegativeInt
    active_count: NonNegativeInt
    archived_count: NonNegativeInt
    stashed_count: NonNegativeInt
    split_count: NonNegativeInt
    pending_review_count: NonNegativeInt
    reviewed_count: NonNegativeInt
    skipped_count: NonNegativeInt
    checked_transaction_count: NonNegativeInt
    readiness_issue_count: NonNegativeInt
    unconverted_currency_count: NonNegativeInt
    ready: bool | None
    readiness_issues: tuple[LedgerStatusReadinessIssueProjection, ...]
    stale_filings: tuple[LedgerStaleFilingV1, ...]
    #: The period's preflight from the same snapshot as the counts, so a reader
    #: never asks for it again; "All periods" has none.
    preflight: LedgerPreflightProjection | None

    @classmethod
    def from_report(
        cls,
        report: LedgerStatusReport,
        *,
        readiness_issues: tuple[LedgerReadinessIssueV1, ...],
        stale_filings: tuple[LedgerStaleFilingV1, ...],
        preflight: LedgerPreflightReport | None,
    ) -> LedgerStatusProjection:
        """Project canonical facts without a second totals or readiness policy."""
        values = report.model_dump(exclude={"bucket_id", "period"})
        return cls.model_validate(
            {
                **values,
                "profile_id": UUID(report.bucket_id),
                "period": PublicPeriod.from_period(report.period) if report.period is not None else None,
                "readiness_issues": tuple(
                    LedgerStatusReadinessIssueProjection.from_issue(issue) for issue in readiness_issues
                ),
                "stale_filings": stale_filings,
                "preflight": (
                    LedgerPreflightProjection.from_report(preflight, profile_id=UUID(report.bucket_id))
                    if preflight is not None
                    else None
                ),
            }
        )

    def to_report(self) -> LedgerStatusReport:
        """Restore the canonical summary for frontend rendering."""
        values = self.model_dump(exclude={"profile_id", "period", "readiness_issues", "stale_filings", "preflight"})
        return LedgerStatusReport.model_validate(
            {
                **values,
                "bucket_id": str(self.profile_id),
                "period": self.period.to_period() if self.period is not None else None,
            }
        )


class LedgerStatusExecutor:
    """Read status only inside the retained exact-profile worker."""

    def __init__(self, ports: LedgerActionPortsFactory, repositories: VerificationRepositoryBundleFactory) -> None:
        """Retain the explicit profile-port factories used during execution."""
        self._ports = ports
        self._repositories = repositories

    async def execute(self, request: OperationRequest[LedgerStatusRequest], context: OperationExecutorContext) -> str:
        """Capture canonical queries and publish an encrypted no-effect result."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_STATUS_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_profile_operation_identity(request, context, payload.profile_id)
        await context.events.phase(LEDGER_STATUS_OPERATION_DEFINITION_ID)

        def read() -> LedgerStatusProjection:
            operation = context.authority_operation
            ports = self._ports(bucket_id=bucket_id, operation=operation)
            repositories = self._repositories(bucket_id, operation=operation)
            if (
                ports.transaction_repository.bucket_id != bucket_id
                or repositories.calculation.bucket_id != bucket_id
                or repositories.work_unit.bucket_id != bucket_id
                or ports.operation is not operation
            ):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            period = payload.period.to_period() if payload.period is not None else None
            # The money totals select rows by filing date, so a period without
            # a date span is refused before the catalogue is decrypted.
            require_summary_period_span(period)
            tally = (
                ledger_state_tally(ports.state_tally_reader, period, operation=operation)
                if ports.state_tally_reader is not None
                else None
            )
            money = read_month_totals(ports.month_totals_reader, period, operation=operation)
            ledger_fingerprints = (
                money if period is None else read_month_totals(ports.month_totals_reader, None, operation=operation)
            )
            # A period decrypts at most its own date partition: its preflight,
            # readiness facts, counts and totals all inspect that one snapshot.
            # A kept readiness report spares the partition when the plain tally
            # and month totals answer the counts and money: only the movements
            # its issues name are read, to explain them. Without a period the
            # plain tally and month totals answer it: no row is decoded.
            preflight: LedgerPreflightReport | None = None
            if period is None:
                if tally is None or money is None:
                    raise InternalInvariantError(
                        "a status of the whole ledger needs the ledger's plain tally and month totals"
                    )
                transactions = TransactionCatalogue()
            else:
                partition: list[TransactionCatalogue] = []

                def period_rows() -> TransactionCatalogue:
                    if not partition:
                        partition.append(
                            load_period_preflight_catalogue(ports.transaction_repository, period, operation=operation)
                        )
                    return partition[0]

                preflight, kept = readiness_report(
                    ports.readiness_store,
                    period,
                    bucket_id=bucket_id,
                    operation=operation,
                    check=lambda: preflight_ledger_tax_readiness(
                        bucket_id=bucket_id,
                        period=period,
                        transaction_repository=ports.transaction_repository,
                        usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
                        invoice_reader=ports.invoice_repository,
                        operation=operation,
                        catalogue=period_rows(),
                    ),
                )
                transactions = (
                    ports.transaction_repository.load_by_ids(flagged_transaction_ids(preflight), operation=operation)
                    if kept and tally is not None and money is not None
                    else period_rows()
                )
            # The counts come from the store's plain tally when it holds every
            # row; otherwise from the decoded snapshot, by the same rule.
            report = summarize_manual_transactions(
                bucket_id=bucket_id,
                period=period,
                ports=ports,
                catalogue=transactions
                if period is None
                else _filed_in_period(transactions, period, authority=operation),
                preflight=preflight,
                tally=tally,
                money=money,
            )
            readiness = ledger_readiness_issues(preflight, transactions) if preflight is not None else ()
            work_units = repositories.work_unit.load()
            revisions = repositories.calculation.load(operation=operation).revisions
            stale = read_stale_ledger_filings(
                bucket_id=bucket_id,
                revisions=revisions,
                work_units=work_units,
                transactions=_with_snapshot_rows(
                    transactions,
                    revisions,
                    ports.transaction_repository,
                    earlier_field_sets_only=ledger_fingerprints is not None,
                    operation=operation,
                ),
                fingerprints=None if ledger_fingerprints is None else ledger_fingerprints.fingerprints,
                register_reader=filed_register_reader(
                    bucket_id=bucket_id,
                    work_units=work_units,
                    ports=repositories.ledger_membership_ports,
                    operation=operation,
                ),
                invoice_reader=filed_invoice_reader(
                    bucket_id=bucket_id,
                    work_units=work_units,
                    ports=repositories.ledger_membership_ports.invoice_catalogue_read_ports,
                    operation=operation,
                ),
            )
            return LedgerStatusProjection.from_report(
                report, readiness_issues=readiness, stale_filings=stale, preflight=preflight
            )

        return await capture_read_result(context, read, task_name="ledger-status")


def _filed_in_period(
    transactions: TransactionCatalogue, period: Period, *, authority: GovernedFactSource
) -> TransactionCatalogue:
    """Narrow the period's partition, a superset chosen by eligible span, to the rows filed in ``period``."""
    return TransactionCatalogue.from_transactions(
        (transaction for transaction in transactions.values() if period.contains(transaction_filing_date(transaction))),
        authority=authority,
    )


def _with_snapshot_rows(
    transactions: TransactionCatalogue,
    revisions: Mapping[str, CalculationRevision],
    repository: TransactionCatalogueRepositoryProtocol,
    *,
    earlier_field_sets_only: bool,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Add, read by id, the rows the filings' ledger snapshots name that the snapshot does not hold.

    A filing's staleness compares only the rows its snapshot fingerprinted, so
    those rows are all it needs from the live ledger, wherever they are dated.
    When the store keeps every row's current fingerprint, only a snapshot taken
    under an earlier field set needs its rows, to fingerprint them that way.
    """
    named = {
        row.transaction_id
        for revision in revisions.values()
        if revision.ledger_filing_snapshot is not None
        and not (
            earlier_field_sets_only
            and revision.ledger_filing_snapshot.fingerprint_field_set_version == CURRENT_FINGERPRINT_FIELD_SET_VERSION
        )
        for row in revision.ledger_filing_snapshot.rows
    }
    missing = sorted(named.difference(transaction.transaction_id for transaction in transactions.values()))
    if not missing:
        return transactions
    return TransactionCatalogue.from_transactions(
        (*transactions.values(), *repository.load_by_ids(missing, operation=operation).values()), authority=operation
    )


def build_ledger_status_definition(
    ports: LedgerActionPortsFactory, repositories: VerificationRepositoryBundleFactory
) -> OperationDefinition:
    """Register the existing read services without mutation or provider authority."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_STATUS_OPERATION_DEFINITION_ID,
        request_type=LedgerStatusRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerStatusProjection,
        executor_type=LedgerStatusExecutor,
        build=lambda: LedgerStatusExecutor(ports, repositories),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def resolve_ledger_status_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require all-period permission even when money totals select one period."""
    return resolve_ledger_request_read_access(
        request, context, definition_id=LEDGER_STATUS_OPERATION_DEFINITION_ID, request_type=LedgerStatusRequest
    )


def build_ledger_status_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind current strict schemas and the whole-profile disclosure policy."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerStatusProjection,
        access_resolver=resolve_ledger_status_access,
    )
