"""Backend readiness preflight for bucket-scoped ledger transactions.

:func:`preflight_ledger_tax_readiness` reads the period's rows of a
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue` via
:class:`~cadrumo.domain.transactions.protocols.TransactionCatalogueRepositoryProtocol` from the
active bucket, or takes a catalogue the caller already holds, and delegates to
:func:`preflight_transaction_catalogue` for pure in-memory analysis. The report
is consumed by modelo readiness projection and ledger read surfaces; it is not a
calculation engine and never mutates the catalogue it inspects.

See Also:
    :func:`~cadrumo.application.state_projection.build_operator_state_projection`
        Modelo readiness consumer that embeds blocking ledger issues in the
        operator state projection.
    :mod:`cadrumo.entrypoints.cli.ledger_read_commands`
        CLI read surface that reports these preflight issues without mutating
        ledger state.
    :mod:`cadrumo.application.aggregation`
        Calculation source mesh that consumes ledger facts only after this
        readiness layer has reported operator-facing gaps.

Core types:
:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field, NonNegativeInt, computed_field, field_serializer, field_validator

from ...core.errors.hierarchy import InternalInvariantError, pydantic_validation_boundary
from ...core.external_constants import DEFAULT_CURRENCY, OutputLanguage
from ...core.i18n.render import normalise_supported_language, output_language, tr
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.transaction_ids import PERIOD_ISSUE_ANCHOR, LedgerIssueAnchor
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import OperatorActionAxis
from ...core.period import Period
from ...core.prose_elision import IssueDetail
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.iva_category_catalogue import require_iva_category
from ...domain.categories.spending_category import (
    HOME_OFFICE_FAMILIES,
    family_for,
    home_office_categories,
)
from ...domain.categories.spending_category_catalogue import require_spending_category
from ...domain.invoices.rectification_modification import RectificationModification
from ...domain.transactions.amount_consistency import amount_inconsistency
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import (
    BusinessClassification,
    TransactionDirection,
    TransactionLifecycleState,
    is_classified,
)
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.irpf_categories import has_employment_irpf_category
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ...domain.usage_ratios.errors import CensoRatioMismatchError
from ..aggregation.currency_predicates import lacks_eur_tax_substrate
from ..aggregation.invoice_iva_source import (
    InvoiceIvaFinding,
    PeriodInvoiceIvaSide,
    TransactionCatalogueByIdReader,
    period_invoice_iva_findings,
    period_invoice_iva_side,
)
from ..aggregation.iva_ledger import IvaLedgerAggregationIssueReason
from ..aggregation.iva_ledger_classification import (
    IVA_LEDGER_COUNTERPARTY_GATE_REASONS,
    IVA_LEDGER_DEDUCTION_GATE_REASONS,
    IVA_LEDGER_MISSING_FACT_REASONS,
    is_received_outside_iva_scope,
    is_uncategorised_iva_candidate,
    iva_ledger_missing_fact_reasons,
    validate_iva_ledger_counterparty_category,
    validate_iva_ledger_deduction_classification,
)
from ..aggregation.iva_one_stop_shop_gate import (
    OneStopShopUnregisteredOn,
    one_stop_shop_registration_issue,
)
from ..aggregation.iva_one_stop_shop_gate import (
    one_stop_shop_unregistered_on as profile_one_stop_shop_unregistered_on,
)
from ..aggregation.iva_transaction import IvaTransactionAdmissions, iva_admissions_of
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
from ..modelo.edit_value_grammar import ModeloEditRatioUnit
from ..modelo.value_presentation import format_casilla_value
from ..user_profile.censo_sync import raw_afectacion_ratio_for_record
from .linked_invoice_kind import InvoiceLookup, movement_takes_expense_category
from .preflight_memo import HeldLedgerPreflight, LedgerPreflightMemoKey
from .transaction_repository import transaction_catalogue_repository
from .usage_ratio_repository import UsageRatioProfileLoader, usage_ratio_profile_with_censo_guard

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.invoices.models import Invoice
    from ...domain.user_profile.values import UserProfileRecord


class LedgerPreflightIssueReason(StrEnum):
    """Machine-readable ledger facts missing before modelo calculation."""

    MISSING_BUSINESS_CLASSIFICATION = "missing_business_classification"
    MISSING_CATEGORY = "missing_category"
    MISSING_TAXABLE_BASE = "missing_taxable_base"
    MISSING_IVA_AMOUNT = "missing_iva_amount"
    MISSING_IVA_RATE = "missing_iva_rate"
    # The row's own amounts disagree: its base, cuota and recargo do not make its
    # amount, or its cuota is not its base at its tipo. The ledger keeps it as it
    # was written, marked with the field to look at.
    INCONSISTENT_AMOUNTS = "inconsistent_amounts"
    MISSING_EUR_TAX_SUBSTRATE = "missing_eur_tax_substrate"
    # Ley 37/1992 art. 25 exempts an intra-community supply on the acquirer's IVA
    # IDENTIFICATION in another Member State, not on where it is established, so
    # these two name identification. An operator-facing reason has to name what
    # actually determines the outcome: keyed on establishment it sent the
    # operator to check the wrong field, and it moved money in BOTH directions --
    # a Spanish-established acquirer holding a German IVA number, and a
    # German-established acquirer purchasing under a Spanish NIF-IVA.
    MISSING_COUNTERPARTY_IDENTIFICATION_STATE = "missing_counterparty_identification_state"
    DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION = "domestic_identification_on_intra_community_transaction"
    # Establishment, deliberately, and NOT identification: an export leaves the
    # Union, so the question is where the counterparty IS, not who IVA-identifies
    # it. The narrowing above is one concept, not a global substitution.
    EU_MEMBER_STATE_ON_EXPORT_TRANSACTION = "eu_member_state_on_export_transaction"
    # The other half of the same establishment question, and the direction that
    # cost money: an EU member state on an export is a wrong place, while NO
    # place at all was silently accepted as a third country. The operator is
    # sent to the same field either way, which is why both name establishment.
    MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT = "missing_counterparty_establishment_on_export"
    # An issued row not subject by the place-of-supply rules, with no invoice to
    # name a one-stop-shop scheme, while the profile does not state the taxpayer
    # is registered in none: its Modelo 303 box (120 or 123) turns on that
    # registration, so it holds the period until the invoice is attached or the
    # profile states the regime.
    ONE_STOP_SHOP_REGISTRATION_UNSTATED = "one_stop_shop_registration_unstated"
    # The row declares an input-IVA deduction the law does not grant on it: an
    # exempt or not-subject purchase classified as an ordinary domestic
    # deduction, an investment kind with no reciprocal asset identity, a kind
    # whose required evidence authority is not the one attached, or deduction
    # authority carried on an output row. Reported here rather than only at
    # calculation because the answer depends on nothing the operator cannot see
    # on their own row, and until it was reported the taxpayer met an internal
    # defect naming a model class instead of the field to correct.
    INADMISSIBLE_DEDUCTION_CLASSIFICATION = "inadmissible_deduction_classification"
    # A received row whose cuota the IVA aggregation leaves out of the deducible
    # total because nothing on it justifies the deduction: no purchase-invoice
    # evidence, from which alone the ledger mints the deduction provenance, and no
    # linked invoice (LIVA art. 97.Uno). It does not hold the period's calculation;
    # the row is not done until its invoice is attached or linked.
    MISSING_DEDUCTION_INVOICE = "missing_deduction_invoice"
    # A business movement that states no IVA treatment at all: no IVA category
    # and no base, tipo, cuota, recargo or euro figure. Its treatment decides
    # what counts on the IVA returns and, through its base, on the Renta ones, so
    # nothing is guessed: every return leaves it out of its boxes and names it.
    UNCATEGORISED_IVA_MOVEMENT = "uncategorised_iva_movement"
    # The same absence where the deduction rests on another document than an
    # invoice (fact 0085; LIVA art. 97.Uno.3.º and 5.º, art. 97.Dos): the import's
    # liquidation document, the REAGP receipt or the rectifying document.
    MISSING_DEDUCTION_IMPORT_DOCUMENT = "missing_deduction_import_document"
    MISSING_DEDUCTION_REAGP_RECEIPT = "missing_deduction_reagp_receipt"
    MISSING_DEDUCTION_RECTIFICATION_DOCUMENT = "missing_deduction_rectification_document"
    # A received row that holds its purchase invoice but states no IVA
    # deduction kind, so the IVA aggregation leaves its cuota out of the
    # deducible total although the invoice justifies it. A part of a split
    # purchase classified without the kind was the case found. The deduction is
    # due, and only the kind is missing.
    MISSING_DEDUCTION_CLASSIFICATION = "missing_deduction_classification"
    MISSING_PROPORTIONALITY_REFERENCE = "missing_proportionality_reference"
    UNSUPPORTED_CURRENCY = "unsupported_currency"
    UNSUPPORTED_PERIOD = "unsupported_period"
    CENSO_RATIO_MISMATCH = "censo_ratio_mismatch"
    # The absence that used to pass silently. A home-office row deducts a
    # PROPORTION, and art. 30.2.5.b takes that proportion from the taxpayer's own
    # declared m2. With neither a stored ratio nor censo m2 the row is ineligible
    # and contributes nothing, which looks identical to having no such expense.
    # Unlike the mismatch above, nothing here disagrees -- the datum is simply
    # absent, and the operator is the only one who can supply it.
    MISSING_HOME_OFFICE_AFECTACION = "missing_home_office_afectacion"
    # Anomaly channel: present-but-suspicious rows (distinct from missing-fact),
    # so a reviewer sees real anomalies without first classifying every row.
    ANOMALY_NON_DECLARABLE_IVA_CATEGORY = "anomaly_non_declarable_iva_category"
    ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA = "anomaly_non_declarable_recargo_equivalencia"
    # The invoice side of the period, as calculation reads it. Each value
    # equals its :class:`InvoiceIvaFindingReason`, so the ledger reports
    # exactly what calculation would refuse.
    INVOICE_DEDUCTION_FAMILY_UNRESOLVED = "invoice_deduction_family_unresolved"
    INVOICE_CATEGORY_CONTRADICTED = "invoice_category_contradicted"
    MOVEMENT_INVOICE_DOUBLE_COUNT = "movement_invoice_double_count"
    INVOICE_CASH_ACCOUNTING_REGIME_UNMODELLED = "invoice_cash_accounting_regime_unmodelled"
    LINKED_MOVEMENT_CONTRADICTS_INVOICE = "linked_movement_contradicts_invoice"
    INVOICE_RECARGO_SPLIT_UNRESOLVED = "invoice_recargo_split_unresolved"
    INVOICE_RECARGO_NOT_DECLARABLE = "invoice_recargo_not_declarable"
    INVOICE_RECTIFICATIVA_MODIFICATION_UNMODELLED = "invoice_rectificativa_modification_unmodelled"
    INVOICE_RECTIFICATIVA_PERIOD_NEEDS_FACT = "invoice_rectificativa_period_needs_fact"
    INVOICE_RECTIFICATIVA_DEDUCTION_ROW_UNDECLARABLE = "invoice_rectificativa_deduction_row_undeclarable"
    INVOICE_RECTIFICATIVA_ISSUED_ROW_UNDECLARABLE = "invoice_rectificativa_issued_row_undeclarable"
    INVOICE_USED_GOODS_MARGIN_UNMODELLED = "invoice_used_goods_margin_unmodelled"
    INVOICE_IVA_CATEGORY_UNRESOLVED = "invoice_iva_category_unresolved"


#: Reasons that leave a row to fix without holding a period's calculation.
#:
#: The ledger is data and always editable: a movement enters a Modelo only once
#: it is categorised and complete for it. An incomplete one is left out of every
#: box and named by the calculation, whichever return reads it, so no fact
#: missing on a movement, and no disagreement among its own amounts, holds
#: anything. A cuota withheld for want of its document is left out the same way.
#: What still holds is a contradiction on the invoice side, and a profile fact no
#: movement can supply. The calculation's hold and a Modelo's ledger readiness
#: both read this one set, so neither refuses what the other admits.
CALCULATION_NON_HOLDING_PREFLIGHT_REASONS: Final[frozenset[LedgerPreflightIssueReason]] = frozenset(
    {
        LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION,
        LedgerPreflightIssueReason.MISSING_CATEGORY,
        LedgerPreflightIssueReason.MISSING_TAXABLE_BASE,
        LedgerPreflightIssueReason.MISSING_IVA_AMOUNT,
        LedgerPreflightIssueReason.MISSING_IVA_RATE,
        LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE,
        LedgerPreflightIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE,
        LedgerPreflightIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION,
        LedgerPreflightIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION,
        LedgerPreflightIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT,
        LedgerPreflightIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION,
        LedgerPreflightIssueReason.INCONSISTENT_AMOUNTS,
        # Neither record says which figure is right: both are left out and named.
        LedgerPreflightIssueReason.LINKED_MOVEMENT_CONTRADICTS_INVOICE,
        # The invoice declares the operation, so the movement is left out and named.
        LedgerPreflightIssueReason.MOVEMENT_INVOICE_DOUBLE_COUNT,
        LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT,
        LedgerPreflightIssueReason.MISSING_DEDUCTION_INVOICE,
        LedgerPreflightIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        LedgerPreflightIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT,
        LedgerPreflightIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT,
        LedgerPreflightIssueReason.MISSING_DEDUCTION_CLASSIFICATION,
        # The share itself is stated on the movement; only the saved ratio it came from is not named.
        LedgerPreflightIssueReason.MISSING_PROPORTIONALITY_REFERENCE,
        LedgerPreflightIssueReason.UNSUPPORTED_CURRENCY,
        LedgerPreflightIssueReason.MISSING_HOME_OFFICE_AFECTACION,
        LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_IVA_CATEGORY,
        LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA,
    },
)


#: The catalogue root of the sentence each preflight issue is served in.
_DETAIL_LOCALE_ROOT: Final[str] = "application.ledger.preflight_detail"
#: The clause that lists the fields an invoice-side issue says the record does not state yet.
_MISSING_FACTS_LOCALE_KEY: Final[str] = "application.modelo.errors.ledger_preflight_missing_facts"
_MISSING_FACT_LOCALE_ROOT: Final[str] = "application.modelo.errors.ledger_preflight_missing_fact"
_DERIVED_MODIFICATION_LOCALE_KEY: Final[str] = "application.modelo.errors.ledger_preflight_derived_modification"
_DERIVED_RECARGO_LOCALE_KEY: Final[str] = "application.modelo.errors.ledger_preflight_derived_recargo"


def served_preflight_language() -> OutputLanguage:
    """The language the person reads the preflight in."""
    return OutputLanguage(normalise_supported_language(output_language()) or OutputLanguage.EN.value)


#: Every sentence a preflight issue is served in: the closed vocabulary of ``_DETAIL_LOCALE_ROOT``.
PREFLIGHT_DETAIL_SENTENCES: Final[frozenset[str]] = frozenset(
    {
        "anomaly_non_declarable_iva_category_erroneous_invoice",
        "censo_ratio_share",
        "anomaly_non_declarable_iva_category_unknown",
        "anomaly_non_declarable_recargo_equivalencia",
        "anomaly_non_declarable_recargo_equivalencia_purchase",
        "anomaly_non_declarable_recargo_equivalencia_sale",
        "censo_ratio_mismatch",
        "censo_ratio_unapplied",
        "invoice_cash_accounting_regime_unmodelled",
        "invoice_category_contradicted",
        "invoice_deduction_family_unresolved",
        "invoice_iva_category_unresolved",
        "invoice_recargo_not_declarable",
        "invoice_recargo_split_unresolved",
        "invoice_rectificativa_deduction_row_undeclarable",
        "invoice_rectificativa_issued_row_undeclarable",
        "invoice_rectificativa_modification_unmodelled",
        "invoice_rectificativa_period_needs_fact",
        "invoice_used_goods_margin_unmodelled",
        "linked_movement_contradicts_invoice",
        "missing_business_classification",
        "missing_category",
        "missing_eur_tax_substrate",
        "missing_home_office_afectacion",
        "missing_iva_amount",
        "missing_iva_rate",
        "missing_proportionality_reference",
        "missing_taxable_base",
        "movement_invoice_double_count",
        "uncategorised_iva_movement",
        "unsupported_currency",
        "unsupported_period",
    }
)


def _words(sentence: str, **values: object) -> str:
    """One preflight sentence from the catalogue, in the person's language; the reason stays a stable token."""
    if sentence not in PREFLIGHT_DETAIL_SENTENCES:
        raise InternalInvariantError(
            "ledger preflight serves a sentence outside its vocabulary", context={"sentence": sentence}
        )
    return tr(f"{_DETAIL_LOCALE_ROOT}.{sentence}", locale=served_preflight_language().value, **values)


def _refusal_words(refusal: str) -> str:
    """The clause naming why a rectificativa's modification or period cannot be placed."""
    return tr(f"{_DETAIL_LOCALE_ROOT}.refusal.{refusal}", locale=served_preflight_language().value)


class LedgerPreflightIssue(BaseModel):
    """One model-readiness issue attached to a bucket-local transaction.

    ``detail`` is served words in the person's language, without field names
    or flags; ``reason`` is the stable token a surface keys on.
    """

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: LedgerIssueAnchor
    reason: LedgerPreflightIssueReason
    detail: IssueDetail
    #: The invoice an invoice-side issue is about, so a hold can name it and
    #: open it. ``None`` on every movement issue and on an invoice-side issue
    #: about the whole period.
    invoice_id: InvoiceId | None = None
    #: Stable untranslated field names the issue says the record is missing, in
    #: the order the owning finding reported them. Empty on every reason that
    #: names no specific absent fact. It is what lets a served sentence list
    #: the fields the person opens, rather than the detail prose above being
    #: the only place they appear.
    missing_facts: tuple[str, ...] = ()
    #: The signed modification a factura rectificativa makes, as the document's
    #: own method reads it (RD 1619/2012 art. 15.5). Carried so a hold on a
    #: complete rectificativa shows the person the figures rather than only the
    #: fact that it is held. ``None`` on every other reason, and on a
    #: rectificativa whose record supports no modification at all. The sign is
    #: the modification's; the invoice keeps its non-negative magnitudes.
    derived_modification_base: Decimal | None = None
    derived_modification_cuota: Decimal | None = None
    #: The recargo de equivalencia the same modification carries, ``None`` when
    #: neither the document nor the invoice it replaces states one.
    derived_modification_recargo: Decimal | None = None


class LedgerPreflightReport(BaseModel):
    """Readiness report for ledger facts consumed by modelo calculation."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    period: Period
    checked_transaction_count: NonNegativeInt
    issues: Sequence[LedgerPreflightIssue] = Field(default_factory=tuple)

    @field_validator("issues")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_issues(cls, value: Sequence[LedgerPreflightIssue]) -> tuple[LedgerPreflightIssue, ...]:
        return tuple(value)

    @field_serializer("issues")
    def _serialize_issues(self, value: Sequence[LedgerPreflightIssue]) -> tuple[LedgerPreflightIssue, ...]:
        return tuple(value)

    @computed_field
    @property
    def ready(self) -> bool:
        """Whether the report contains no modelo-readiness issues."""
        return not self.issues


def preflight_ledger_tax_readiness(
    *,
    bucket_id: str,
    period: Period,
    usage_ratio_profile_loader: UsageRatioProfileLoader,
    invoice_reader: InvoiceCatalogueReader,
    operation: PinnedAuthorityOperation,
    transaction_repository: TransactionCatalogueRepositoryProtocol | None = None,
    raw_afectacion_ratio: Decimal | None = None,
    catalogue: TransactionCatalogue | None = None,
    held: HeldLedgerPreflight | None = None,
) -> LedgerPreflightReport:
    """Read a bucket-local catalogue and report modelo-readiness gaps.

    Args:
        bucket_id: Bucket whose ledger catalogue is being checked.
        period: Filing period used to decide whether each transaction belongs in
            the readiness window.
        usage_ratio_profile_loader: Required application-owned read capability
            for resolving declared usage-ratio profiles.
        invoice_reader: The same bucket's invoice catalogue. The invoice is the
            IVA source, so readiness reads it exactly as calculation does.
        operation: Generation-pinned authority for governed ratio and IVA vocabulary.
        transaction_repository: Optional transaction-catalogue port used to
            load the bucket-local catalogue; the outward-composed repository
            is resolved when ``None``.
        raw_afectacion_ratio: Optional home-office usage ratio from censo data,
            used only to surface proportionality mismatches.
        catalogue: The bucket's rows as a :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`
            when the caller already holds them,
            either the whole catalogue or any superset of the period's rows;
            otherwise the period's rows are read through
            :func:`load_period_preflight_catalogue`.
        held: The session's kept reports and its store's epoch: a report kept
            under the same store state, period, authority and day is served
            again. A supplied ``catalogue`` is read as given, never from them.

    Returns:
        A :class:`LedgerPreflightReport` describing blocking or advisory ledger
        facts for modelo-readiness projection.
    """
    if held is None or catalogue is not None:
        return _preflight_ledger_tax_readiness(
            bucket_id=bucket_id,
            period=period,
            usage_ratio_profile_loader=usage_ratio_profile_loader,
            invoice_reader=invoice_reader,
            operation=operation,
            transaction_repository=transaction_repository,
            raw_afectacion_ratio=raw_afectacion_ratio,
            catalogue=catalogue,
        )
    key = LedgerPreflightMemoKey(
        bucket_id=bucket_id,
        period=period,
        raw_afectacion_ratio=raw_afectacion_ratio,
        logical_generation=operation.generation.logical_generation,
        checked_on=today_madrid(),
        store_epoch=held.store_epoch(),
    )
    return held.reports.report(
        key,
        lambda: _preflight_ledger_tax_readiness(
            bucket_id=bucket_id,
            period=period,
            usage_ratio_profile_loader=usage_ratio_profile_loader,
            invoice_reader=invoice_reader,
            operation=operation,
            transaction_repository=transaction_repository,
            raw_afectacion_ratio=raw_afectacion_ratio,
            catalogue=None,
        ),
        store_epoch=held.store_epoch,
    )


def _preflight_ledger_tax_readiness(
    *,
    bucket_id: str,
    period: Period,
    usage_ratio_profile_loader: UsageRatioProfileLoader,
    invoice_reader: InvoiceCatalogueReader,
    operation: PinnedAuthorityOperation,
    transaction_repository: TransactionCatalogueRepositoryProtocol | None,
    raw_afectacion_ratio: Decimal | None,
    catalogue: TransactionCatalogue | None,
) -> LedgerPreflightReport:
    repository = (
        transaction_repository
        if transaction_repository is not None
        else transaction_catalogue_repository(bucket_id=bucket_id)
    )
    if repository.bucket_id != bucket_id:
        raise TransactionValidationError(
            "transaction repository bucket_id does not match the ledger preflight bucket",
            context={"bucket_id": bucket_id, "repository_bucket_id": repository.bucket_id},
        )
    from .preflight_row_months import kept_period_preflight

    censo_ratio_mismatch_detail = None
    missing_home_office_afectacion_detail = None
    invoices = tuple(invoice_reader.load(operation=operation).values())
    home_office = HomeOfficeRatioScreen(operation)
    # A bucket that keeps what was found on its months' rows answers from them. The reading of
    # every row is what that answer equals, and what answers for a bucket that keeps nothing.
    kept = (
        kept_period_preflight(repository, period, invoices=invoices, home_office=home_office, operation=operation)
        if catalogue is None and period.has_date_span()
        else None
    )
    if kept is None:
        transactions = (
            catalogue
            if catalogue is not None
            else load_period_preflight_catalogue(repository, period, operation=operation)
        )
        uses_home_office_ratio = _catalogue_uses_home_office_usage_ratio(
            period=period, transactions=transactions, screen=home_office
        )
        has_issued_rows = _catalogue_has_issued_rows(transactions)
    else:
        transactions = kept.window
        uses_home_office_ratio = kept.uses_home_office_ratio
        has_issued_rows = kept.has_issued_rows
    # The profile is decrypted at most once and handed to every check that reads it.
    profile_record = (
        bucket_profile_record(bucket_id, operation=operation)
        if invoices or uses_home_office_ratio or has_issued_rows
        else None
    )
    if uses_home_office_ratio:
        if raw_afectacion_ratio is None and profile_record is not None:
            raw_afectacion_ratio = raw_afectacion_ratio_for_record(profile_record)
        censo_ratio_mismatch_detail = _censo_ratio_mismatch_detail(
            bucket_id=bucket_id,
            raw_afectacion_ratio=raw_afectacion_ratio,
            year=period.filing_year,
            operation=operation,
        )
        missing_home_office_afectacion_detail = _missing_home_office_afectacion_detail(
            bucket_id=bucket_id,
            year=period.filing_year,
            usage_ratio_profile_loader=usage_ratio_profile_loader,
            operation=operation,
            profile_record=profile_record,
        )
    cash_accounting_enrolled = _cash_accounting_enrolled(profile_record, period=period)
    unregistered_on = profile_one_stop_shop_unregistered_on(profile_record)
    if kept is None:
        return preflight_transaction_catalogue(
            bucket_id=bucket_id,
            period=period,
            transactions=transactions,
            invoices=invoices,
            movement_reader=repository,
            cash_accounting_enrolled=cash_accounting_enrolled,
            one_stop_shop_unregistered_on=unregistered_on,
            operation=operation,
            censo_ratio_mismatch_detail=censo_ratio_mismatch_detail,
            missing_home_office_afectacion_detail=missing_home_office_afectacion_detail,
            home_office=home_office,
        )
    invoice_side = period_invoice_iva_side(
        invoices, bucket_id=bucket_id, period=period, window=kept.window, repository=repository, operation=operation
    )
    linked_invoices = {invoice.invoice_id: invoice for invoice in invoices}
    paid_transaction_ids = invoice_side.payments.paid_transaction_ids
    admissions = iva_admissions_of(repository)

    def check(transaction: Transaction) -> tuple[LedgerPreflightIssue, ...]:
        return issues_for_transaction(
            transaction,
            period=period,
            operation=operation,
            censo_ratio_mismatch_detail=censo_ratio_mismatch_detail,
            missing_home_office_afectacion_detail=missing_home_office_afectacion_detail,
            linked_invoices=linked_invoices,
            paid_by_invoice=transaction.transaction_id in paid_transaction_ids,
            one_stop_shop_unregistered_on=unregistered_on,
            home_office=home_office,
            admissions=admissions,
        )

    checked_transaction_count, issues = kept.row_issues(check)
    issues.extend(invoice_side_preflight_issues(invoice_side, cash_accounting_enrolled=cash_accounting_enrolled))
    return LedgerPreflightReport(
        bucket_id=bucket_id,
        period=period,
        checked_transaction_count=checked_transaction_count,
        issues=tuple(issues),
    )


def load_period_preflight_catalogue(
    repository: TransactionCatalogueRepositoryProtocol, period: Period, *, operation: PinnedAuthorityOperation
) -> TransactionCatalogue:
    """Read only the stored rows a preflight of ``period`` can inspect.

    The preflight keys every row on its ledger filing date (value date, else
    booked date), which is the date the plaintext routing index records. The
    period's date partition therefore holds every row the preflight can check,
    without decrypting the rest of the bucket. The partition runs its own
    completeness gate and falls back to a full scan when the index is stale
    or partial, so the report can be slower but never short of a row.

    The in-window half is a superset chosen by each row's eligible date span;
    :func:`preflight_transaction_catalogue` still narrows it to the filing
    date. A period without a date span reads the whole catalogue, as before,
    and the preflight reports it as unsupported.
    """
    if not period.has_date_span():
        # Such a period files no row, so nothing is read for it; the preflight reports it as unsupported.
        return TransactionCatalogue()
    return repository.partition_by_date_range(period.start_date, period.end_date, operation=operation).in_window


def preflight_transaction_catalogue(
    *,
    bucket_id: str,
    period: Period,
    transactions: TransactionCatalogue,
    invoices: Sequence[Invoice],
    movement_reader: TransactionCatalogueByIdReader,
    cash_accounting_enrolled: bool,
    operation: PinnedAuthorityOperation,
    one_stop_shop_unregistered_on: OneStopShopUnregisteredOn | None = None,
    censo_ratio_mismatch_detail: str | None = None,
    missing_home_office_afectacion_detail: str | None = None,
    home_office: HomeOfficeRatioScreen | None = None,
) -> LedgerPreflightReport:
    """Report missing ledger facts without mutating the transaction catalogue.

    The invoice side is read through the same shared check calculation runs:
    a movement an invoice names is that invoice's payment, so its own IVA
    facts are not required, and what blocks the invoice side is reported here
    so the ledger never calls a period ready that calculation then refuses.

    Args:
        bucket_id: Stable bucket identifier for the ledger being checked.
        period: Filing period as a typed :class:`Period` instance.
        transactions: The :class:`TransactionCatalogue` to inspect for missing facts.
        invoices: The bucket's invoices.
        movement_reader: Reads by id the movements an in-period invoice names
            outside ``transactions``.
        cash_accounting_enrolled: Whether the profile declares the criterio de caja.
        operation: Generation-pinned authority for governed IVA and category facts.
        one_stop_shop_unregistered_on: Whether the profile states, on a date,
            that the taxpayer is registered in no one-stop-shop scheme; omitted,
            nothing is stated, as in calculation.
        censo_ratio_mismatch_detail: Optional censo mismatch detail previously
            resolved from the secure ratio profile. When supplied, active
            HOME_OFFICE ratio rows surface it as a preflight issue.
        missing_home_office_afectacion_detail: Optional detail reporting that no
            afectación proportion resolves at all. When supplied, active
            HOME_OFFICE ratio rows surface it, so a row that will deduct nothing
            says so instead of passing as though the expense were absent.
        home_office: The call's home-office ratio screen, when the caller
            already screened the catalogue with one; otherwise one is made.

    Returns a :class:`LedgerPreflightReport`.
    """
    resolved_period = period
    if not resolved_period.has_date_span():
        return LedgerPreflightReport(
            bucket_id=bucket_id,
            period=resolved_period,
            checked_transaction_count=0,
            issues=(_unsupported_period_issue(resolved_period),),
        )
    invoice_side = period_invoice_iva_side(
        invoices,
        bucket_id=bucket_id,
        period=resolved_period,
        window=transactions,
        repository=movement_reader,
        operation=operation,
    )
    checked = period_row_issues(
        transactions,
        period=resolved_period,
        operation=operation,
        linked_invoices={invoice.invoice_id: invoice for invoice in invoices},
        paid_transaction_ids=invoice_side.payments.paid_transaction_ids,
        one_stop_shop_unregistered_on=one_stop_shop_unregistered_on,
        censo_ratio_mismatch_detail=censo_ratio_mismatch_detail,
        missing_home_office_afectacion_detail=missing_home_office_afectacion_detail,
        home_office=home_office,
        admissions=iva_admissions_of(movement_reader),
    )
    issues = [issue for _transaction, found in checked for issue in found]
    issues.extend(invoice_side_preflight_issues(invoice_side, cash_accounting_enrolled=cash_accounting_enrolled))
    return LedgerPreflightReport(
        bucket_id=bucket_id,
        period=resolved_period,
        checked_transaction_count=len(checked),
        issues=tuple(issues),
    )


def period_row_issues(
    transactions: TransactionCatalogue,
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
    linked_invoices: InvoiceLookup,
    paid_transaction_ids: Collection[str],
    one_stop_shop_unregistered_on: OneStopShopUnregisteredOn | None = None,
    censo_ratio_mismatch_detail: str | None = None,
    missing_home_office_afectacion_detail: str | None = None,
    home_office: HomeOfficeRatioScreen | None = None,
    admissions: IvaTransactionAdmissions | None = None,
) -> tuple[tuple[Transaction, tuple[LedgerPreflightIssue, ...]], ...]:
    """Return each active row of ``transactions`` filed in ``period`` with the issues found on it, in report order.

    ``transactions`` is a :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    ``paid_transaction_ids`` are the movements an invoice names as its
    payment. A row that names no invoice and is named by none reads neither
    ``linked_invoices`` nor ``paid_transaction_ids``, so what is found on it
    depends on nothing but the row, the period, the authority and the
    one-stop-shop registration. ``home_office`` is the call's screen when the
    caller holds one; otherwise one is made for these rows. ``admissions``
    are the enclosing operation's kept IVA admissions, when it keeps them.
    """
    unregistered_on = (
        one_stop_shop_unregistered_on
        if one_stop_shop_unregistered_on is not None
        else profile_one_stop_shop_unregistered_on(None)
    )
    screen = home_office if home_office is not None else HomeOfficeRatioScreen(operation)
    return tuple(
        (
            transaction,
            issues_for_transaction(
                transaction,
                period=period,
                operation=operation,
                censo_ratio_mismatch_detail=censo_ratio_mismatch_detail,
                missing_home_office_afectacion_detail=missing_home_office_afectacion_detail,
                linked_invoices=linked_invoices,
                paid_by_invoice=transaction.transaction_id in paid_transaction_ids,
                one_stop_shop_unregistered_on=unregistered_on,
                home_office=screen,
                admissions=admissions,
            ),
        )
        for transaction in _period_transactions(period=period, transactions=transactions)
    )


def _catalogue_has_issued_rows(transactions: TransactionCatalogue) -> bool:
    """Whether any row is money in, the only side the one-stop-shop registration gate reads."""
    return any(transaction.direction is TransactionDirection.INCOMING for transaction in transactions.values())


def _cash_accounting_enrolled(record: UserProfileRecord | None, *, period: Period) -> bool:
    from ..aggregation.invoice_iva_source import cash_accounting_enrolled

    as_of = period.end_date if period.has_date_span() else None
    return as_of is not None and cash_accounting_enrolled(record, as_of=as_of)


def _invoice_issue(
    reason: LedgerPreflightIssueReason,
    *,
    invoice: Invoice | None,
    transaction_id: str | None,
    missing_facts: tuple[str, ...] = (),
    rectification_refusal: str | None = None,
    modification: RectificationModification | None = None,
) -> LedgerPreflightIssue:
    """Key an invoice-side issue on the movement the person can open, else on the period."""
    anchor = transaction_id
    if anchor is None and invoice is not None and invoice.linked_transaction_ids:
        anchor = sorted(invoice.linked_transaction_ids)[0]
    return LedgerPreflightIssue(
        transaction_id=anchor if anchor is not None else PERIOD_ISSUE_ANCHOR,
        reason=reason,
        invoice_id=None if invoice is None else invoice.invoice_id,
        detail=_invoice_issue_words(
            reason,
            invoice=invoice,
            missing_facts=missing_facts,
            refusal=rectification_refusal,
            modification=modification,
        ),
        missing_facts=missing_facts,
        derived_modification_base=None if modification is None else modification.base,
        derived_modification_cuota=None if modification is None else modification.cuota,
        derived_modification_recargo=None if modification is None else modification.recargo,
    )


def _invoice_issue_words(
    reason: LedgerPreflightIssueReason,
    *,
    invoice: Invoice | None,
    missing_facts: tuple[str, ...],
    refusal: str | None,
    modification: RectificationModification | None,
) -> str:
    """The served sentence of an invoice-side issue, with the fields it lacks and the modification it derives."""
    language = served_preflight_language()
    sentence = _words(reason.value, number=invoice.invoice_number if invoice is not None else "")
    clauses: list[str] = []
    if modification is not None:
        derived = tr(
            _DERIVED_MODIFICATION_LOCALE_KEY,
            locale=language.value,
            base=format_casilla_value(modification.base, data_type="money", language=language),
            cuota=format_casilla_value(modification.cuota, data_type="money", language=language),
        )
        if modification.recargo is not None:
            recargo = format_casilla_value(modification.recargo, data_type="money", language=language)
            derived = f"{derived} {tr(_DERIVED_RECARGO_LOCALE_KEY, locale=language.value, recargo=recargo)}"
        clauses.append(derived)
    if refusal is not None:
        clauses.append(_refusal_words(refusal))
    if missing_facts:
        facts = ", ".join(tr(f"{_MISSING_FACT_LOCALE_ROOT}.{fact}", locale=language.value) for fact in missing_facts)
        clauses.append(tr(_MISSING_FACTS_LOCALE_KEY, locale=language.value, facts=facts))
    if not clauses:
        return sentence
    return f"{sentence} {_capitalised('; '.join(clauses))}."


def _capitalised(text: str) -> str:
    return text[:1].upper() + text[1:]


def _missing_facts_of(finding: InvoiceIvaFinding) -> tuple[str, ...]:
    """The fields one invoice finding says the record does not state.

    A rectificativa can be held for two different absences: the facts its side
    needs before any modification is derived, and the election its side and
    cause need before any period holds it. Both are invoice fields the person
    opens, so both reach the served sentence through one channel.
    """
    if finding.missing_rectification_facts:
        return tuple(fact.value for fact in finding.missing_rectification_facts)
    if finding.rectification_period_need is not None:
        return (finding.rectification_period_need.value,)
    return ()


def _rectification_refusal_of(finding: InvoiceIvaFinding) -> str | None:
    """The stable refusal token one rectificativa finding carries, when any."""
    if finding.rectification_refusal is not None:
        return finding.rectification_refusal.value
    if finding.rectification_period_refusal is not None:
        return finding.rectification_period_refusal.value
    return None


def invoice_side_preflight_issues(
    invoice_side: PeriodInvoiceIvaSide,
    *,
    cash_accounting_enrolled: bool,
) -> tuple[LedgerPreflightIssue, ...]:
    """Project the shared invoice-side findings into ledger readiness issues."""
    by_id = {invoice.invoice_id: invoice for invoice in invoice_side.payments.source_invoices}
    findings: tuple[InvoiceIvaFinding, ...] = period_invoice_iva_findings(
        invoice_side.source.findings,
        invoice_ids=invoice_side.source.screen.invoice_ids,
        cash_accounting_enrolled=cash_accounting_enrolled,
    )
    issues = [
        _invoice_issue(
            LedgerPreflightIssueReason(finding.reason.value),
            invoice=by_id.get(finding.invoice_id) if finding.invoice_id is not None else None,
            transaction_id=None,
            missing_facts=_missing_facts_of(finding),
            rectification_refusal=_rectification_refusal_of(finding),
            modification=finding.rectification_modification,
        )
        for finding in findings
    ]
    issues.extend(
        _invoice_issue(
            LedgerPreflightIssueReason.LINKED_MOVEMENT_CONTRADICTS_INVOICE,
            invoice=by_id.get(invoice.invoice_id),
            transaction_id=None,
        )
        for payment in invoice_side.contradicted
        for invoice in payment.invoices
    )
    issues.extend(
        _invoice_issue(
            LedgerPreflightIssueReason.MOVEMENT_INVOICE_DOUBLE_COUNT,
            invoice=by_id.get(counted.invoice_id),
            transaction_id=counted.transaction_id,
        )
        for counted in invoice_side.double_counted
    )
    return tuple(issues)


def _unsupported_period_issue(period: Period) -> LedgerPreflightIssue:
    return LedgerPreflightIssue(
        transaction_id=PERIOD_ISSUE_ANCHOR,
        reason=LedgerPreflightIssueReason.UNSUPPORTED_PERIOD,
        detail=_words(LedgerPreflightIssueReason.UNSUPPORTED_PERIOD.value),
    )


def _period_transactions(*, period: Period, transactions: TransactionCatalogue) -> tuple[Transaction, ...]:
    """Return the active rows filed in ``period``, ordered by filing date then id.

    Filtering before sorting orders only the period's rows instead of the
    whole bucket. The key is unique per row, so the order is the one a sort of
    every row followed by the same filter would give.
    """
    if not period.has_date_span():
        return ()
    return tuple(
        sorted(
            _filed_in_period(period=period, transactions=transactions),
            key=lambda transaction: (
                transaction.raw.value_date or transaction.raw.booked_date,
                transaction.transaction_id,
            ),
        )
    )


def _filed_in_period(*, period: Period, transactions: TransactionCatalogue) -> Iterator[Transaction]:
    """Yield the active rows of ``transactions`` filed in ``period``, a period with a date span, in catalogue order."""
    return (
        transaction
        for transaction in transactions.values()
        if transaction.lifecycle_state is TransactionLifecycleState.ACTIVE
        and period.contains(transaction.raw.value_date or transaction.raw.booked_date)
    )


def bucket_profile_record(bucket_id: str, *, operation: PinnedAuthorityOperation) -> UserProfileRecord | None:
    """Decrypt the bucket's own profile record, or return ``None`` when it has none."""
    from ...domain.user_profile.errors import ProfileNotFoundError
    from ..user_profile.profile_record_repository import ProfileRecordRepository

    try:
        return ProfileRecordRepository.for_current_session(
            bucket_id,
            profile_decode_context=operation.profile_decode_context(),
        ).load(bucket_id)
    except ProfileNotFoundError:
        return None


def _missing_home_office_afectacion_detail(
    *,
    bucket_id: str,
    year: int,
    usage_ratio_profile_loader: UsageRatioProfileLoader,
    operation: PinnedAuthorityOperation,
    profile_record: UserProfileRecord | None,
) -> str | None:
    """Report the absence of any proportion a home-office row could deduct on.

    Asked through the same resolver the calculation uses, so the question is
    exactly "will this row deduct anything" rather than a second opinion about
    the profile. Returns ``None`` when a ratio resolves from either source --
    a stored override, or the censo m2 the resolver derives from.

    The absence used to be silent. A home-office row with no proportion is
    ineligible and contributes nothing, which on a return looks identical to
    having had no such expense at all, so the filer under-deducts with no signal.
    """
    from ..user_profile.usage_ratio_resolution import resolve_effective_usage_ratios

    ratios = resolve_effective_usage_ratios(
        bucket_id=bucket_id,
        year=year,
        usage_ratio_profile_loader=usage_ratio_profile_loader,
        operation=operation,
        profile_record=profile_record,
    )
    if any(category in ratios for category in home_office_categories(authority=operation)):
        return None
    return _words(LedgerPreflightIssueReason.MISSING_HOME_OFFICE_AFECTACION.value)


def _censo_ratio_mismatch_detail(
    *,
    bucket_id: str,
    raw_afectacion_ratio: Decimal | None,
    year: int,
    operation: PinnedAuthorityOperation,
) -> str | None:
    resolved_raw = raw_afectacion_ratio
    try:
        usage_ratio_profile_with_censo_guard(
            bucket_id=bucket_id,
            raw_afectacion_ratio=resolved_raw,
            year=year,
            operation=operation,
        )
    except CensoRatioMismatchError as exc:
        # Without the censo's dwelling facts nothing can confirm the stored share; with them it disagrees.
        if resolved_raw is None or not exc.disagreements:
            return _words("censo_ratio_unapplied")
        language = served_preflight_language()
        shares = "; ".join(
            _words(
                "censo_ratio_share",
                category=tr(f"desktop.ledger.category.{disagreement.category.value}", locale=language.value),
                stored=_share_words(disagreement.stored, language),
                censo=_share_words(disagreement.censo, language),
            )
            for disagreement in exc.disagreements
        )
        return _words("censo_ratio_mismatch", shares=shares)
    return None


def _share_words(share: Decimal, language: OutputLanguage) -> str:
    """A usage share, stored as a fraction, as the percentage the person reads."""
    return format_casilla_value(share, data_type="ratio", language=language, ratio_unit=ModeloEditRatioUnit.FRACTION)


def _is_home_office_usage_ratio_id(value: str | None, *, authority: GovernedFactSource) -> bool:
    if value is None:
        return False
    try:
        category = require_spending_category(value.strip(), authority=authority)
    except (TypeError, ValueError):
        return False
    return family_for(category, authority=authority) in HOME_OFFICE_FAMILIES


class HomeOfficeRatioScreen:
    """One call's home-office usage-ratio screen, answering each distinct id once.

    The answer for an id depends only on the id and the authority's spending
    catalogue, so a period whose rows repeat a handful of category ids asks the
    catalogue once per id rather than twice per row. It lives for one call.
    """

    __slots__ = ("_answers", "_authority")

    def __init__(self, authority: GovernedFactSource) -> None:
        """Bind the screen to the call's authority."""
        self._authority = authority
        self._answers: dict[str | None, bool] = {}

    def _is_home_office_id(self, value: str | None) -> bool:
        answers = self._answers
        found = answers.get(value)
        if found is None:
            found = _is_home_office_usage_ratio_id(value, authority=self._authority)
            answers[value] = found
        return found

    def takes(self, transaction: Transaction) -> bool:
        """Return whether a home-office usage ratio would actually apply to this row.

        Screens the row's CATEGORY, because that is the field the expense
        aggregation keys the override on -- ``usage_ratios.get(fact.category, ...)``
        in the Renta first-slice resolver. ``usage_ratio_id`` does not select the
        ratio at all.

        Screening the id alone let a real over-claim through. The operator may
        persist a censo-divergent ratio deliberately (the write is advisory by
        design, to model a planned change of afectación), and the refusal that is
        meant to catch it at filing time sat on the wrong field: classify utility
        bills into a home-office category, leave ``--usage-ratio-id`` unset -- the
        CLI default -- and the aggregation still applies the override while this
        screen sees nothing. LIRPF art. 30.2.5.b caps the suministros deduction at
        30% of the afectación proportion; the divergent override deducted the full
        amount, unrefused at every step.

        The id remains part of the test rather than being replaced by it. A row
        naming a home-office ratio is an operator declaration of intent, and the
        screen gates only a non-blocking advisory, so a superset that occasionally
        speaks up where nothing applies is the safe direction to be wrong in.
        """
        return self._is_home_office_id(transaction.usage_ratio_id) or self._is_home_office_id(transaction.category_id)


def _catalogue_uses_home_office_usage_ratio(
    *, period: Period, transactions: TransactionCatalogue, screen: HomeOfficeRatioScreen
) -> bool:
    """Whether any active row filed in ``period`` takes a home-office ratio; the order of rows is immaterial."""
    return period.has_date_span() and any(
        screen.takes(transaction) for transaction in _filed_in_period(period=period, transactions=transactions)
    )


def _transaction_needs_expense_category(transaction: Transaction, linked_invoices: InvoiceLookup) -> bool:
    # A rental expense is routed to its casilla by its property and expense concept, never by a category.
    if transaction.inmueble_ref is not None and transaction.gasto_capital_inmobiliario is not None:
        return False
    return movement_takes_expense_category(transaction, linked_invoices)


def _preflight_issue(
    transaction: Transaction,
    reason: LedgerPreflightIssueReason,
    detail: str,
) -> LedgerPreflightIssue:
    return LedgerPreflightIssue(
        transaction_id=transaction.transaction_id,
        reason=reason,
        detail=detail,
    )


def _missing_business_classification_issue(transaction: Transaction) -> LedgerPreflightIssue | None:
    if is_classified(transaction.business_classification):
        return None
    return _preflight_issue(
        transaction,
        LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION,
        _words(LedgerPreflightIssueReason.MISSING_BUSINESS_CLASSIFICATION.value),
    )


def _non_declarable_iva_issue(
    transaction: Transaction, *, authority: GovernedFactSource
) -> LedgerPreflightIssue | None:
    iva_category = transaction.iva_category
    effective_date = transaction_operation_date(transaction)
    if iva_category is not None:
        if iva_category == require_iva_category("unknown", effective_date=effective_date, authority=authority):
            return _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_IVA_CATEGORY,
                _words("anomaly_non_declarable_iva_category_unknown"),
            )
        if iva_category == require_iva_category(
            "erroneous_invoice", effective_date=effective_date, authority=authority
        ):
            return _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_IVA_CATEGORY,
                _words("anomaly_non_declarable_iva_category_erroneous_invoice"),
            )
    if iva_category == require_iva_category("recargo_equivalencia", effective_date=effective_date, authority=authority):
        return _preflight_issue(
            transaction,
            LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA,
            _recargo_equivalencia_preflight_detail(transaction),
        )
    return None


def _currency_preflight_issues(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerPreflightIssue, ...]:
    if transaction.raw.currency == DEFAULT_CURRENCY:
        return ()
    if transaction.value_in_eur is None:
        return (
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.UNSUPPORTED_CURRENCY,
                _words(LedgerPreflightIssueReason.UNSUPPORTED_CURRENCY.value, currency=transaction.raw.currency),
            ),
        )
    # A payment for an operation outside the IVA taxable event reaches no Modelo 303 or 390 box, whatever
    # figures it states (LIVA art. 79.Once converts a base imponible a return declares), so its euro value
    # alone is all it carries, as the IVA ledger reads it.
    if not lacks_eur_tax_substrate(transaction) or is_received_outside_iva_scope(transaction, operation=operation):
        return ()
    # A movement stating no IVA treatment is named once as uncategorised, not asked for euro figures.
    if is_uncategorised_iva_candidate(transaction):
        return ()
    return (
        _preflight_issue(
            transaction,
            LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE,
            _words(LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE.value),
        ),
    )


def _ordinary_preflight_issues(
    transaction: Transaction, linked_invoices: InvoiceLookup
) -> tuple[LedgerPreflightIssue, ...]:
    issues: list[LedgerPreflightIssue] = []
    if _transaction_needs_expense_category(transaction, linked_invoices) and transaction.category_id is None:
        issues.append(
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.MISSING_CATEGORY,
                _words(LedgerPreflightIssueReason.MISSING_CATEGORY.value),
            ),
        )
    if transaction.business_classification is BusinessClassification.MIXED and transaction.usage_ratio_id is None:
        issues.append(
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.MISSING_PROPORTIONALITY_REFERENCE,
                _words(LedgerPreflightIssueReason.MISSING_PROPORTIONALITY_REFERENCE.value),
            ),
        )
    return tuple(issues)


def _home_office_preflight_issues(
    transaction: Transaction,
    *,
    censo_ratio_mismatch_detail: str | None,
    missing_home_office_afectacion_detail: str | None,
    home_office: HomeOfficeRatioScreen,
) -> tuple[LedgerPreflightIssue, ...]:
    if not home_office.takes(transaction):
        return ()
    issues: list[LedgerPreflightIssue] = []
    # Same screen as the catalogue-level gate above: the detail is computed
    # from the category the aggregation keys on, so it must attach on the same
    # test or it would be raised for the period and land on no row.
    if censo_ratio_mismatch_detail is not None:
        issues.append(
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.CENSO_RATIO_MISMATCH,
                censo_ratio_mismatch_detail,
            ),
        )
    if missing_home_office_afectacion_detail is not None:
        issues.append(
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.MISSING_HOME_OFFICE_AFECTACION,
                missing_home_office_afectacion_detail,
            ),
        )
    return tuple(issues)


def _iva_preflight_issues(
    transaction: Transaction,
    *,
    period: Period,
    one_stop_shop_unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
    admissions: IvaTransactionAdmissions | None,
) -> tuple[LedgerPreflightIssue, ...]:
    # Trabajo (nómina) incoming rows are IVA-exempt by definition: an
    # employer-paid wage/salary carries no taxable_base / iva_rate / iva_amount
    # because the IRPF retenciones flow consumes the row, not the IVA
    # aggregation. Skip the IVA-fact preflight on these rows so a payroll-
    # receipt entry does not surface as three false-positive missing_iva_*
    # findings every period.
    if _transaction_is_trabajo_income(transaction, operation=operation):
        return ()
    missing_reasons = iva_ledger_missing_fact_reasons(transaction, operation=operation)
    if missing_reasons and is_uncategorised_iva_candidate(transaction):
        # Nothing is guessed for a movement stating no IVA treatment: it is named once, as uncategorised.
        missing_reasons = (IvaLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT,)
    issues = [
        _preflight_issue(
            transaction,
            preflight_reason_for_iva_issue(reason),
            preflight_detail_for_iva_issue(reason),
        )
        for reason in missing_reasons
    ]
    d5_issue = validate_iva_ledger_counterparty_category(transaction, operation=operation)
    if d5_issue is not None:
        issues.append(
            _preflight_issue(
                transaction,
                preflight_reason_for_iva_issue(d5_issue.reason),
                d5_issue.detail,
            ),
        )
    deduction_issue = validate_iva_ledger_deduction_classification(
        transaction,
        period=period,
        operation=operation,
        admissions=admissions,
    )
    if deduction_issue is not None:
        issues.append(
            _preflight_issue(
                transaction,
                preflight_reason_for_iva_issue(deduction_issue.reason),
                deduction_issue.detail,
            ),
        )
    registration_issue = one_stop_shop_registration_issue(
        transaction, unregistered_on=one_stop_shop_unregistered_on, operation=operation
    )
    if registration_issue is not None:
        issues.append(
            _preflight_issue(
                transaction,
                preflight_reason_for_iva_issue(registration_issue.reason),
                registration_issue.detail,
            ),
        )
    return tuple(issues)


def issues_for_transaction(
    transaction: Transaction,
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
    censo_ratio_mismatch_detail: str | None = None,
    missing_home_office_afectacion_detail: str | None = None,
    linked_invoices: InvoiceLookup,
    paid_by_invoice: bool = False,
    one_stop_shop_unregistered_on: OneStopShopUnregisteredOn | None = None,
    home_office: HomeOfficeRatioScreen | None = None,
    admissions: IvaTransactionAdmissions | None = None,
) -> tuple[LedgerPreflightIssue, ...]:
    """Return the preflight issues found on one transaction for a period.

    A movement an invoice names is that invoice's payment: the invoice carries
    the IVA, so the movement's own IVA facts and their currency are not asked for.
    ``linked_invoices`` finds the invoice the movement is linked to, whose kind
    decides whether the document it holds makes it a purchase. ``home_office``
    is the call's home-office ratio screen; omitted, one is made for this row.
    ``admissions`` are the enclosing operation's kept IVA admissions, when it
    keeps them.
    """
    if transaction.direction not in {
        TransactionDirection.INCOMING,
        TransactionDirection.OUTGOING,
    }:
        return ()
    if transaction.business_classification in {
        BusinessClassification.PERSONAL,
        BusinessClassification.REVIEWED_EXCLUDED,
    }:
        return ()

    classification_issue = _missing_business_classification_issue(transaction)
    if classification_issue is not None:
        return (classification_issue,)

    if not paid_by_invoice:
        anomaly_issue = _non_declarable_iva_issue(transaction, authority=operation)
        if anomaly_issue is not None:
            return (anomaly_issue,)

        currency_issues = _currency_preflight_issues(transaction, operation=operation)
        if currency_issues:
            return currency_issues

    issues = list(_ordinary_preflight_issues(transaction, linked_invoices))
    inconsistency = amount_inconsistency(transaction, authority=operation)
    if inconsistency is not None:
        issues.append(
            _preflight_issue(
                transaction,
                LedgerPreflightIssueReason.INCONSISTENT_AMOUNTS,
                tr(inconsistency.locale_key, **inconsistency.context),
            )
        )
    issues.extend(
        _home_office_preflight_issues(
            transaction,
            censo_ratio_mismatch_detail=censo_ratio_mismatch_detail,
            missing_home_office_afectacion_detail=missing_home_office_afectacion_detail,
            home_office=home_office if home_office is not None else HomeOfficeRatioScreen(operation),
        ),
    )
    if not paid_by_invoice:
        issues.extend(
            _iva_preflight_issues(
                transaction,
                period=period,
                one_stop_shop_unregistered_on=(
                    one_stop_shop_unregistered_on
                    if one_stop_shop_unregistered_on is not None
                    else profile_one_stop_shop_unregistered_on(None)
                ),
                operation=operation,
                admissions=admissions,
            )
        )
    return tuple(issues)


def _recargo_equivalencia_preflight_detail(transaction: Transaction) -> str:
    if transaction.direction is TransactionDirection.OUTGOING:
        return _words("anomaly_non_declarable_recargo_equivalencia_purchase")
    if transaction.direction is TransactionDirection.INCOMING:
        return _words("anomaly_non_declarable_recargo_equivalencia_sale")
    return _words(LedgerPreflightIssueReason.ANOMALY_NON_DECLARABLE_RECARGO_EQUIVALENCIA.value)


def _transaction_is_trabajo_income(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether the transaction is a nómina (trabajo) income row.

    AEAT classifies an IRPF rendimiento del trabajo (wage/salary)
    received from an employer as an income flow that never carries an
    IVA component; the row's IRPF-side retenciones binding consumes
    the gross amount and the IVA aggregation never reads it. The
    preflight must therefore skip the IVA-fact checks on these rows.

    Resolved through the closed catalogue so this reader and the gross
    invariant agree on what a token names. Comparing the stripped, lowercased
    string to a local ``"trabajo"`` literal here meant ``TRABAJO`` classified
    as employment in the preflight while naming no descriptor at all in the
    gross invariant.
    """
    return has_employment_irpf_category(
        transaction.irpf_category,
        direction=transaction.direction,
        authority=operation,
    )


#: The preflight counterpart of every aggregation reason that reaches preflight.
#:
#: Preflight consumes exactly four aggregation screens --
#: :func:`~cadrumo.application.aggregation.iva_ledger_classification.iva_ledger_missing_fact_reasons`,
#: :func:`~cadrumo.application.aggregation.iva_ledger_classification.validate_iva_ledger_counterparty_category`,
#: :func:`~cadrumo.application.aggregation.iva_ledger_classification.validate_iva_ledger_deduction_classification`
#: and
#: :func:`~cadrumo.application.aggregation.iva_one_stop_shop_gate.one_stop_shop_registration_issue`
#: -- so this mapping's domain is their union, not the whole enum. The lookup is
#: a bare subscript and therefore total by construction: an arriving reason that
#: is absent here raises rather than resolving to a wrong operator message.
#: What keeps that safe is the partition below, gated so a new enum member
#: cannot ship without being classified into one side or the other.
PREFLIGHT_REASON_BY_IVA_ISSUE: Final[Mapping[IvaLedgerAggregationIssueReason, LedgerPreflightIssueReason]] = {
    IvaLedgerAggregationIssueReason.MISSING_TAXABLE_BASE: LedgerPreflightIssueReason.MISSING_TAXABLE_BASE,
    IvaLedgerAggregationIssueReason.MISSING_IVA_AMOUNT: LedgerPreflightIssueReason.MISSING_IVA_AMOUNT,
    IvaLedgerAggregationIssueReason.MISSING_IVA_RATE: LedgerPreflightIssueReason.MISSING_IVA_RATE,
    IvaLedgerAggregationIssueReason.MISSING_EUR_TAX_SUBSTRATE: (LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE),
    IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE: (
        LedgerPreflightIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE
    ),
    IvaLedgerAggregationIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION: (
        LedgerPreflightIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION
    ),
    IvaLedgerAggregationIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION: (
        LedgerPreflightIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION
    ),
    IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT: (
        LedgerPreflightIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT
    ),
    IvaLedgerAggregationIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED: (
        LedgerPreflightIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED
    ),
    IvaLedgerAggregationIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION: (
        LedgerPreflightIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION
    ),
    IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE: LedgerPreflightIssueReason.MISSING_DEDUCTION_INVOICE,
    IvaLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT: LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT,
    IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT: (
        LedgerPreflightIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT
    ),
    IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT: (
        LedgerPreflightIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT
    ),
    IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT: (
        LedgerPreflightIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT
    ),
    IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_CLASSIFICATION: (
        LedgerPreflightIssueReason.MISSING_DEDUCTION_CLASSIFICATION
    ),
}

#: The catalogue sentence preflight serves for each missing-fact reason.
#:
#: A narrower domain than the mapping above, deliberately: the counterparty and
#: deduction-admissibility gates already compose their own localised detail,
#: which preflight carries through verbatim rather than re-authoring. Only the
#: missing-fact screen arrives here with no sentence of its own.
PREFLIGHT_DETAIL_BY_IVA_ISSUE: Final[Mapping[IvaLedgerAggregationIssueReason, str]] = {
    IvaLedgerAggregationIssueReason.MISSING_TAXABLE_BASE: LedgerPreflightIssueReason.MISSING_TAXABLE_BASE.value,
    IvaLedgerAggregationIssueReason.MISSING_IVA_AMOUNT: LedgerPreflightIssueReason.MISSING_IVA_AMOUNT.value,
    IvaLedgerAggregationIssueReason.MISSING_IVA_RATE: LedgerPreflightIssueReason.MISSING_IVA_RATE.value,
    IvaLedgerAggregationIssueReason.MISSING_EUR_TAX_SUBSTRATE: (
        LedgerPreflightIssueReason.MISSING_EUR_TAX_SUBSTRATE.value
    ),
    IvaLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT: LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT.value,
}

#: Aggregation reasons that cannot reach preflight, each with why it cannot.
#:
#: The counterpart half of the partition. Preflight runs the three screens named
#: above and nothing else; every other member of the enum is raised on the
#: classification path those screens do not report from.
#: Recording them by hand is the point -- a member added to the enum belongs on
#: exactly one side, and the gate refuses to let a new one ship on neither.
#:
#: Mapping one of these onto a preflight reason would be worse than leaving it
#: out: it would ship an operator-facing message for a condition the readiness
#: layer has no way to detect, and the nearest-looking counterpart is usually
#: the wrong sentence. ``UNSUPPORTED_IVA_RATE`` onto ``MISSING_IVA_RATE`` is the
#: worked example -- it would tell a filer their rate is absent when the rate is
#: present and it is the tier lookup that found no match.
_IVA_ISSUE_REASONS_NOT_REACHING_PREFLIGHT: Final[Mapping[IvaLedgerAggregationIssueReason, str]] = {
    IvaLedgerAggregationIssueReason.UNSUPPORTED_DIRECTION: "upstream candidate filter, before any preflight screen",
    IvaLedgerAggregationIssueReason.UNSUPPORTED_CURRENCY: (
        "upstream candidate filter; preflight screens currency itself"
    ),
    IvaLedgerAggregationIssueReason.UNCLASSIFIED_BUSINESS_STATE: (
        "upstream candidate filter; preflight screens business classification itself"
    ),
    IvaLedgerAggregationIssueReason.PERSONAL_TRANSACTION: "upstream candidate filter, not a readiness gap",
    IvaLedgerAggregationIssueReason.NON_DEDUCTIBLE_MIXED_USE: (
        "classification-path category rule: the law grants no deduction for mixed use, not a readiness gap"
    ),
    IvaLedgerAggregationIssueReason.UNDETERMINED_MIXED_USE_TREATMENT: (
        "classification-path category rule; preflight screens the missing category itself"
    ),
    IvaLedgerAggregationIssueReason.OUTSIDE_PERIOD: "upstream candidate filter; preflight is already period-scoped",
    IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_RATE: (
        "projection-path rate-tier lookup; preflight does not classify rates against the tier table"
    ),
    IvaLedgerAggregationIssueReason.IVA_RATE_DATE_OUTSIDE_TABLE_COVERAGE: (
        "projection-path rate-tier lookup; preflight does not read the rate table's coverage window"
    ),
    IvaLedgerAggregationIssueReason.CUOTA_ON_ZERO_RATED_ROW: (
        "projection-path arithmetic contradiction screen between rate and cuota"
    ),
    IvaLedgerAggregationIssueReason.INCONSISTENT_AMOUNTS: (
        "projection-path screen of the row's own amounts; preflight screens them itself"
    ),
    IvaLedgerAggregationIssueReason.RECARGO_DEPARTS_FROM_PUBLISHED_RATE: (
        "projection-path screen of a charged recargo against the registry's dated art. 161 rate"
    ),
    IvaLedgerAggregationIssueReason.RECARGO_RATE_UNMODELLED: (
        "projection-path screen of a charged recargo against the registry's dated art. 161 rate"
    ),
    IvaLedgerAggregationIssueReason.RECARGO_TOBACCO_RUNG_UNSUPPORTED: (
        "projection-path screen of a charged recargo against the registry's dated art. 161 rate"
    ),
    IvaLedgerAggregationIssueReason.NON_ZERO_RATE_ON_ZERO_CUOTA_CATEGORY: (
        "projection-path screen reading the Axis-A component table for the declared category"
    ),
    IvaLedgerAggregationIssueReason.NON_ARISING_CATEGORY_FOR_INVOICE_SIDE: (
        "projection-path screen reading the Axis-A component table for the declared category"
    ),
    IvaLedgerAggregationIssueReason.INVALID_PRORRATA_REFERENCE: (
        "projection-path prorrata attachment; preflight screens the usage-ratio reference instead"
    ),
    IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_CATEGORY: (
        "projection-path category resolution; preflight screens non-declarable categories itself"
    ),
    IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EXCLUDED_CATEGORY: (
        "projection-path regime screen requiring the bucket's cash-accounting treatment"
    ),
    IvaLedgerAggregationIssueReason.UNACCEPTED_REGISTRY_VALUE: (
        "classification-path check of stored registry values against the calculation's pinned authority; "
        "preflight reads no pinned calculation authority to judge them against"
    ),
    IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EVIDENCE_INCOHERENT: (
        "classification-path re-check of the criterio-de-caja coupling the settlement split reads"
    ),
}


OPERATOR_ACTION_BY_IVA_LEDGER_AGGREGATION_ISSUE: Mapping[
    IvaLedgerAggregationIssueReason,
    OperatorActionAxis,
] = MappingProxyType(
    {
        IvaLedgerAggregationIssueReason.UNSUPPORTED_DIRECTION: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
        IvaLedgerAggregationIssueReason.UNSUPPORTED_CURRENCY: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.UNCLASSIFIED_BUSINESS_STATE: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.PERSONAL_TRANSACTION: OperatorActionAxis.REVIEW_ADVISORY,
        IvaLedgerAggregationIssueReason.NON_DEDUCTIBLE_MIXED_USE: OperatorActionAxis.REVIEW_ADVISORY,
        IvaLedgerAggregationIssueReason.UNDETERMINED_MIXED_USE_TREATMENT: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
        IvaLedgerAggregationIssueReason.OUTSIDE_PERIOD: OperatorActionAxis.REVIEW_ADVISORY,
        IvaLedgerAggregationIssueReason.MISSING_TAXABLE_BASE: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.MISSING_IVA_AMOUNT: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.MISSING_IVA_RATE: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_RATE: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
        IvaLedgerAggregationIssueReason.IVA_RATE_DATE_OUTSIDE_TABLE_COVERAGE: (
            OperatorActionAxis.RESOLVE_REVISION_MISMATCH
        ),
        IvaLedgerAggregationIssueReason.CUOTA_ON_ZERO_RATED_ROW: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
        IvaLedgerAggregationIssueReason.INCONSISTENT_AMOUNTS: OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE,
        IvaLedgerAggregationIssueReason.RECARGO_DEPARTS_FROM_PUBLISHED_RATE: (
            OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE
        ),
        IvaLedgerAggregationIssueReason.RECARGO_RATE_UNMODELLED: OperatorActionAxis.RESOLVE_REVISION_MISMATCH,
        IvaLedgerAggregationIssueReason.RECARGO_TOBACCO_RUNG_UNSUPPORTED: OperatorActionAxis.REVIEW_ADVISORY,
        IvaLedgerAggregationIssueReason.NON_ZERO_RATE_ON_ZERO_CUOTA_CATEGORY: (
            OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE
        ),
        IvaLedgerAggregationIssueReason.NON_ARISING_CATEGORY_FOR_INVOICE_SIDE: (
            OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE
        ),
        IvaLedgerAggregationIssueReason.MISSING_EUR_TAX_SUBSTRATE: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.INVALID_PRORRATA_REFERENCE: OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE,
        IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_CATEGORY: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
        IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE: (
            OperatorActionAxis.RESOLVE_IDENTITY
        ),
        IvaLedgerAggregationIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION: (
            OperatorActionAxis.RESOLVE_IDENTITY
        ),
        IvaLedgerAggregationIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION: OperatorActionAxis.RESOLVE_IDENTITY,
        IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT: (
            OperatorActionAxis.RESOLVE_IDENTITY
        ),
        IvaLedgerAggregationIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
        IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EXCLUDED_CATEGORY: OperatorActionAxis.SUPPLY_MANUAL_INPUT,
        IvaLedgerAggregationIssueReason.UNACCEPTED_REGISTRY_VALUE: OperatorActionAxis.RESOLVE_REVISION_MISMATCH,
        IvaLedgerAggregationIssueReason.CASH_ACCOUNTING_EVIDENCE_INCOHERENT: (
            OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE
        ),
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_CLASSIFICATION: (
            OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE
        ),
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE: OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE,
        IvaLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT: OperatorActionAxis.IMPORT_LEDGER_DATA,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT: (
            OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE
        ),
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT: OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT: (
            OperatorActionAxis.COMPLETE_DOCUMENT_EVIDENCE
        ),
        # Not COMPLETE_DOCUMENT_EVIDENCE like its absent sibling: the evidence
        # is already attached and it is one of the declared facts that is wrong,
        # so the operator resolves a disagreement rather than supplying a
        # missing document.
        IvaLedgerAggregationIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION: (
            OperatorActionAxis.RESOLVE_VALUE_DIVERGENCE
        ),
    },
)
"""Total operator-action projection for every native IVA ledger issue."""

if set(OPERATOR_ACTION_BY_IVA_LEDGER_AGGREGATION_ISSUE) != set(IvaLedgerAggregationIssueReason):
    missing = sorted(
        reason.value
        for reason in set(IvaLedgerAggregationIssueReason) - set(OPERATOR_ACTION_BY_IVA_LEDGER_AGGREGATION_ISSUE)
    )
    stale = sorted(
        str(reason)
        for reason in set(OPERATOR_ACTION_BY_IVA_LEDGER_AGGREGATION_ISSUE) - set(IvaLedgerAggregationIssueReason)
    )
    raise InternalInvariantError(
        f"every IvaLedgerAggregationIssueReason must declare an OperatorActionAxis; missing={missing}; stale={stale}",
    )

# Fails the import, not a test run, so an unclassified member cannot reach a
# run at all. The same placement and message shape as the discrepancy-kind
# guard in ``_confirmation_gate``, deliberately: that axis absorbed two
# independent misses in one week and both reached a test run rather than an
# import failure.
#
# What differs is the SHAPE of the classification, and only because the axes
# differ. That guard maps one enum onto one target and needs no second side,
# because every DraftDiscrepancyKind is a real defect its single consumer acts
# on. This enum has TWO consumers with different reach: calculation raises every
# member, and preflight runs a subset of the screens. The members outside that
# subset have no preflight counterpart to map onto, and inventing one would ship
# an operator-facing message for a condition this layer does not report -- the
# failure this guard was written against.
# The partition records that reachability fact per member instead. Its sibling
# is right that an exemption ROW would be the worse shape on an axis where
# severity is a product choice; here the second side is a structural fact about
# which code path can emit what, which is not expressible by omission.
#
# The honest structural alternative is splitting the enum so preflight's
# consumer sees only its own reach. That is a cross-surface refactor of the
# aggregation package, and the shared members are deliberately shared with the
# renta ledger enum for cross-ledger reporting, so it is not this module's to
# make.
_reaching_preflight = (
    IVA_LEDGER_MISSING_FACT_REASONS | IVA_LEDGER_COUNTERPARTY_GATE_REASONS | IVA_LEDGER_DEDUCTION_GATE_REASONS
)
_classified = set(PREFLIGHT_REASON_BY_IVA_ISSUE) | set(_IVA_ISSUE_REASONS_NOT_REACHING_PREFLIGHT)

if _classified != set(IvaLedgerAggregationIssueReason):
    _unclassified = ", ".join(sorted(r.value for r in set(IvaLedgerAggregationIssueReason) - _classified))
    _stale = ", ".join(sorted(str(r) for r in _classified - set(IvaLedgerAggregationIssueReason)))
    raise InternalInvariantError(
        "every IvaLedgerAggregationIssueReason must be classified for the ledger preflight: map it in "
        "PREFLIGHT_REASON_BY_IVA_ISSUE if preflight can receive it, or record why it cannot in "
        f"_IVA_ISSUE_REASONS_NOT_REACHING_PREFLIGHT; unclassified: {_unclassified or 'none'}; "
        f"stale: {_stale or 'none'}",
    )

if _both := set(PREFLIGHT_REASON_BY_IVA_ISSUE) & set(_IVA_ISSUE_REASONS_NOT_REACHING_PREFLIGHT):
    raise InternalInvariantError(
        "an IvaLedgerAggregationIssueReason cannot be both mapped into preflight and declared unable to "
        f"reach it; on both sides: {', '.join(sorted(r.value for r in _both))}",
    )

if _unmapped := _reaching_preflight - set(PREFLIGHT_REASON_BY_IVA_ISSUE):
    raise InternalInvariantError(
        "a preflight-facing screen emits an IvaLedgerAggregationIssueReason with no preflight counterpart; "
        f"unmapped: {', '.join(sorted(r.value for r in _unmapped))}",
    )

if _detailless := IVA_LEDGER_MISSING_FACT_REASONS - set(PREFLIGHT_DETAIL_BY_IVA_ISSUE):
    raise InternalInvariantError(
        "a missing-fact reason reaches preflight with no detail sentence; "
        f"missing: {', '.join(sorted(r.value for r in _detailless))}",
    )


def preflight_reason_for_iva_issue(reason: IvaLedgerAggregationIssueReason) -> LedgerPreflightIssueReason:
    """Map an IVA aggregation issue reason to its ledger preflight reason."""
    return PREFLIGHT_REASON_BY_IVA_ISSUE[reason]


def preflight_detail_for_iva_issue(reason: IvaLedgerAggregationIssueReason) -> str:
    """Return the served preflight sentence for an IVA aggregation issue reason."""
    return _words(PREFLIGHT_DETAIL_BY_IVA_ISSUE[reason])


__all__ = [
    "CALCULATION_NON_HOLDING_PREFLIGHT_REASONS",
    "OPERATOR_ACTION_BY_IVA_LEDGER_AGGREGATION_ISSUE",
    "HomeOfficeRatioScreen",
    "LedgerPreflightIssue",
    "LedgerPreflightIssueReason",
    "LedgerPreflightReport",
    "bucket_profile_record",
    "issues_for_transaction",
    "load_period_preflight_catalogue",
    "period_row_issues",
    "preflight_ledger_tax_readiness",
    "preflight_transaction_catalogue",
    "served_preflight_language",
]
