"""Classify IVA ledger evidence and calculate annual deductible totals."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final, Protocol

from ...core.i18n.render import tr as render_tr
from ...core.period import Period
from ...domain.bienes_inversion.register import (
    BienesInversionIvaRegister,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.facts.resolution import (
    MappingFactQuery,
    ResolvedMappingFact,
    ResolvedScalarFact,
    ScalarFactQuery,
)
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.iva_category_catalogue import (
    registry_category_projection,
    require_iva_category,
    resolve_iva_category_catalogue,
)
from ...domain.calculations.registry.ledger_iva_bindings import (
    IvaLedgerObservation,
)
from ...domain.calculations.registry.prorrata_register_catalogue import (
    especial_prorrata_register_regime,
    general_prorrata_register_regime,
)
from ...domain.calculations.registry.schema import ModeloRevision
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.categories.proportionality import IvaMixedUseRule, IvaMixedUseShare
from ...domain.categories.registry import resolve_category_profile
from ...domain.categories.spending_category_catalogue import require_spending_category
from ...domain.iva.classification import territorial_scope_alias
from ...domain.iva.errors import ProrrataInputError
from ...domain.iva.establishment import (
    StatedCountryCodeStatus,
    stated_country_code_status,
    territorial_scope_for_country,
)
from ...domain.iva.lookup import unique_rate_kind_for_declared_rate
from ...domain.iva.prorrata import (
    ProrrataReference,
    validate_prorrata_reference,
)
from ...domain.iva.schema import (
    EUMemberState,
    IvaCategory,
    IvaRateKind,
    is_iva_cash_accounting_none,
    spanish_eu_member_state,
)
from ...domain.iva.vehicle_use import IvaVehicleUse
from ...domain.prorrata_register.protocols import ProrrataRegisterRepositoryProtocol
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import BusinessClassification, TransactionDirection
from ...domain.transactions.models import Transaction
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..invoices.catalogue_reads_ports import InvoiceCatalogueReader
from .business_proportion import business_proportion
from .currency_predicates import effective_eur_taxable_base, lacks_eur_tax_substrate
from .iva_ledger import (
    AnnualDeducibleTotalsByRegime,
    IvaLedgerAggregationIssue,
    IvaLedgerAggregationIssueReason,
    aggregate_iva_ledger_observations_from_repositories,
)
from .iva_ledger_apportionment import deducible_cuota_binding_ids, resolve_iva_ledger_binding_values


def _unclassified_deducible_soportado_count(observations: Sequence[IvaLedgerObservation]) -> int:
    """Count deducible soportado observations that carry no ``input_classification``.

    A deducible soportado observation is one bearing deduction authority, the
    same criterion the especial apportionment partitions on. An observation with
    no declared ``input_classification`` is one the art. 106 especial total
    cannot honestly route, so the filer must classify it before the
    art. 103.Dos.2.º check can run. The signal drives the CHECK-vs-PROMPT branch
    in the settlement collector.
    """
    return sum(
        1
        for observation in observations
        if observation.deduction_fact_kind is not None and observation.input_classification is None
    )


def compute_annual_deducible_totals_by_regime(
    *,
    bucket_id: str,
    ejercicio: int,
    revision: ModeloRevision,
    prorrata_register_repository: ProrrataRegisterRepositoryProtocol,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    invoice_reader: InvoiceCatalogueReader,
    investment_asset_register: BienesInversionIvaRegister,
    investment_asset_profile_id: str,
    operation: PinnedAuthorityOperation,
) -> AnnualDeducibleTotalsByRegime | None:
    """Compute the ejercicio's deducible IVA cuota under both prorrata regimes.

    The plumbing for the LIVA art. 103.Dos.2.º mandatory-especial settlement
    check. Aggregates the ejercicio's annual IVA observations ONCE
    (:func:`aggregate_iva_ledger_observations_from_repositories` over the
    canonical ``0A`` annual :class:`~core.period.Period`), then resolves
    :func:`resolve_iva_ledger_binding_values` TWICE over the same observations —
    once with a GENERAL-stamped and once with an ESPECIAL-stamped
    :class:`IvaLedgerProrrataApportionment` at the register's resolved percentage
    — and sums the deducible-cuota binding ids under each. The especial pass
    runs only once every deducible row is classified: art. 106 has no
    percentage for an input whose use is undeclared, so the especial total is
    then ``None`` rather than a total built on an assumed use. One aggregation, two
    apportionment passes through the one canonical resolver
    (``aeat-calculation-aggregation``); no second aggregation
    implementation is introduced.

    Returns ``None`` when no register apportionment resolves for the ejercicio
    (prorrata inapplicable), when the register is sectorized (LIVA arts. 9.1.c /
    101 — the art-103.Dos.2.º comparison composes per sector, a named v1 deferral),
    or when the revision declares no deducible cuota bindings. A negative
    deducible total (an adjustment-heavy degenerate case the art-103.Dos.2
    comparison is undefined over) also returns ``None`` so the check stays silent
    rather than crashing on a non-comparable input.

    Args:
        bucket_id: Active bucket whose annual ledger and prorrata register are
            read.
        ejercicio: The filing year whose annual deducible totals are computed.
        revision: The target :class:`ModeloRevision` whose deducible cuota
            bindings are summed.
        transaction_repository: Required bucket-bound catalogue capability.
        invoice_reader: The same bucket's invoice catalogue, the IVA source
            of every invoiced operation.
        prorrata_register_repository: Canonical register repository for the
            same bucket as the transaction catalogue.
        investment_asset_register: Bienes-inversion authority the year's
            investment acquisitions are reciprocal to; a year that acquired a
            bien de inversión cannot aggregate without it.
        investment_asset_profile_id: Profile that owns that register.
        operation: Caller-owned pinned authority operation retained through the
            annual aggregation.

    See Also:
        :class:`AnnualDeducibleTotalsByRegime`
            The frozen record returned.
        :func:`~application.calculations.prorrata_especial_advisory.build_prorrata_especial_mandatory_advisory`
            Consumes the two totals to build the mandatory-especial advisory.
    """
    period = Period.from_year_and_code(ejercicio, "0A")
    aggregation = aggregate_iva_ledger_observations_from_repositories(
        bucket_id=bucket_id,
        period=period,
        transaction_repository=transaction_repository,
        invoice_reader=invoice_reader,
        investment_asset_register=investment_asset_register,
        investment_asset_profile_id=investment_asset_profile_id,
        operation=operation,
        prorrata_register_repository=prorrata_register_repository,
    )
    apportionment = aggregation.prorrata_apportionment
    if apportionment is None:
        return None
    if apportionment.sector_apportionments:
        # Sectorized register: the art-103.Dos.2.º comparison composes per sector,
        # a named v1 deferral (LIVA arts. 9.1.c / 101). No branch in v1.
        return None
    deducible_binding_ids = deducible_cuota_binding_ids(revision)
    if not deducible_binding_ids:
        return None
    observations = tuple(aggregation.observations)
    general_apportionment = apportionment.model_copy(
        update={"regime": general_prorrata_register_regime(authority=operation)},
    )
    general_values = resolve_iva_ledger_binding_values(
        revision,
        observations,
        prorrata_apportionment=general_apportionment,
        operation=operation,
    )
    deduction_under_general = sum(
        (general_values.get(binding_id, Decimal("0")) for binding_id in deducible_binding_ids),
        Decimal("0"),
    )
    unclassified_deducible_count = _unclassified_deducible_soportado_count(observations)
    deduction_under_especial: Decimal | None = None
    if unclassified_deducible_count == 0:
        especial_values = resolve_iva_ledger_binding_values(
            revision,
            observations,
            prorrata_apportionment=apportionment.model_copy(
                update={"regime": especial_prorrata_register_regime(authority=operation)},
            ),
            operation=operation,
        )
        deduction_under_especial = sum(
            (especial_values.get(binding_id, Decimal("0")) for binding_id in deducible_binding_ids),
            Decimal("0"),
        )
    if deduction_under_general < Decimal("0") or (
        deduction_under_especial is not None and deduction_under_especial < Decimal("0")
    ):
        return None
    return AnnualDeducibleTotalsByRegime(
        deduction_under_general=deduction_under_general,
        deduction_under_especial=deduction_under_especial,
        unclassified_deducible_count=unclassified_deducible_count,
        regime=apportionment.regime,
    )


#: The registry-declared categories whose exemption rests on the operation
#: leaving the Union.  The category membership is filing law, not aggregation
#: mechanics, so the ledger reads the dated classification catalogue rather
#: than maintaining a second Python list beside the invoice classifier.
def _registry_export_categories(
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> frozenset[IvaCategory]:
    resolved = operation.resolve_governed_fact(
        MappingFactQuery(
            fact_id="iva-invoice-classification-catalogue",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=effective_date,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise TypeError("IVA classification catalogue must resolve as a mapping fact")
    entries = _unique_iva_classification_entries(resolved)
    raw_categories = entries.get("counterparty.export_categories")
    if raw_categories is None:
        raise ValueError("IVA classification catalogue is missing counterparty.export_categories")
    return _parse_export_categories(raw_categories, effective_date=effective_date, operation=operation)


def _unique_iva_classification_entries(resolved: ResolvedMappingFact) -> dict[str, str]:
    entries: dict[str, str] = {}
    for entry in resolved.payload.entries:
        if not isinstance(entry.key, str) or not isinstance(entry.value, str):
            raise TypeError("IVA classification entries must be string-to-string")
        if entry.key in entries:
            raise ValueError(f"duplicate IVA classification entry {entry.key!r}")
        entries[entry.key] = entry.value

    return entries


def _parse_export_categories(
    raw_categories: str,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> frozenset[IvaCategory]:
    try:
        categories = frozenset(
            require_iva_category(token.strip(), effective_date=effective_date, authority=operation)
            for token in raw_categories.split(",")
            if token.strip()
        )
    except ValueError as exc:
        raise ValueError("IVA classification catalogue contains an unknown export category") from exc
    if not categories:
        raise ValueError("IVA classification catalogue declares no export categories")
    return categories


def _export_establishment_is_answerable(
    counterparty_country: str | None,
    *,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether this country evidence may carry an export exemption.

    Two different situations are allowed through, and collapsing them would be
    wrong in opposite directions.

    A code the vocabulary places in a third country answers the question
    outright -- that is the exemption's actual premise.

    A code the vocabulary does NOT carry is also allowed through, and that
    carve-out is what separates a guard from a trap. The scope resolver answers
    from a closed table, so a well-formed code naming a real jurisdiction it
    does not list resolves to nothing, and such jurisdictions exist at any
    moment because the table is a bounded subset that grows. The establishment
    is then a gap in OUR data rather than in the operator's, and refusing there
    would reject a legitimate export over a row nobody has written. A refusal an
    operator cannot act on is how they learn to skip refusals, which costs more
    than the case it catches. The ingestion path's
    declared-relief guard spares the same status on the same authority, so the
    two surfaces cannot disagree about what evidence an export needs.

    Everything else is refused: an absent code, a malformed one, and an
    ISO-unassigned pair, each of which genuinely establishes nothing about
    where the party is.
    """
    if territorial_scope_for_country(
        counterparty_country, effective_date=effective_date, operation=operation
    ) == territorial_scope_alias(
        "third_country",
        effective_date=effective_date,
        operation=operation,
    ):
        return True
    return stated_country_code_status(counterparty_country, operation=operation) is StatedCountryCodeStatus.UNCATALOGUED


def validate_intracom_export_counterparty(
    *,
    transaction_id: str,
    category: IvaCategory,
    counterparty_country: str | None,
    eu_member_state: EUMemberState | None,
    identification_state: EUMemberState | None,
    effective_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Return a gate issue when the counterparty/category coupling is violated.

    Rules:

    - ``INTRA_COMMUNITY_SUPPLY`` requires a non-ES ``identification_state``.
    - Export and export-assimilated categories require the counterparty to be
      POSITIVELY established in a third country, and must carry no
      ``EUMemberState``.

    The two rules read DIFFERENT facts, deliberately. Ley 37/1992 art. 25
    exempts on the acquirer holding an IVA identification assigned by another
    Member State and says nothing about where it has its sede, so the
    intra-community rule reads identification and establishment does not enter
    it at all. The export rule is the one genuinely about place -- an export
    leaves the Union -- so it keeps reading establishment.

    Absent identification refuses rather than falling back to
    ``eu_member_state``. That fallback is precisely the defect this shape
    replaced: it read an address fact as a registration fact, over-declaring a
    Spanish-established acquirer holding a German IVA number and silently
    under-declaring a German-established acquirer purchasing under a Spanish
    NIF-IVA.
    """
    if category == require_iva_category("intra_community_supply", effective_date=effective_date, authority=operation):
        if identification_state is None:
            return IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE,
                detail=render_tr(
                    "aggregation.iva_ledger.errors.missing_counterparty_identification_state",
                ),
            )
        if identification_state == spanish_eu_member_state(authority=operation):
            return IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION,
                detail=render_tr(
                    "aggregation.iva_ledger.errors.domestic_identification_on_intra_community_transaction",
                ),
            )
    if category in _registry_export_categories(
        effective_date=effective_date,
        operation=operation,
    ):
        if eu_member_state is not None:
            return IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION,
                detail=render_tr(
                    "aggregation.iva_ledger.errors.eu_member_state_on_export_transaction",
                    member_state=eu_member_state.value,
                ),
            )
        # Only NOW is absence reached, and it is refused rather than read as
        # third-country establishment. That inference is the defect this branch
        # closes: an export leaves the Union, so the exemption turns on where
        # the counterparty IS, and "no country recorded" is not a place. Read
        # as one it zero-rated a supply from a fact nobody had stated, which is
        # the under-declaration direction on the issued side.
        if not _export_establishment_is_answerable(
            counterparty_country, effective_date=effective_date, operation=operation
        ):
            return IvaLedgerAggregationIssue(
                transaction_id=transaction_id,
                reason=IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT,
                detail=render_tr(
                    "aggregation.iva_ledger.errors.missing_counterparty_establishment_on_export",
                ),
            )
    return None


def validate_iva_ledger_counterparty_category(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Return the D5 counterparty/category gate :class:`IvaLedgerAggregationIssue` for a ledger transaction."""
    category = transaction.iva_category
    if category is None:
        return None
    return validate_intracom_export_counterparty(
        transaction_id=transaction.transaction_id,
        category=category,
        counterparty_country=transaction.counterparty_country,
        eu_member_state=transaction.counterparty_eu_member_state,
        identification_state=transaction.counterparty_identification_state,
        effective_date=transaction.operation_date or transaction.raw.value_date or transaction.raw.booked_date,
        operation=operation,
    )


def validate_iva_ledger_deduction_classification(
    transaction: Transaction,
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Return the deduction-admissibility gate issue for a ledger row, or ``None``.

    The readiness layer's entry into the per-transaction IVA pipeline. It runs
    the real pre-observation gates in their real order and reports only the
    deduction verdict, so a readiness finding cannot contradict what calculation
    will do with the row: a row an earlier gate excludes yields nothing here,
    exactly as it contributes nothing there. Deriving the same facts a second
    time in this layer would have produced the opposite failure -- a readiness
    report blocking a filing over a row the projection path had already
    excluded for an unrelated reason.

    Scoped to rows that carry deduction authority, and to money out: the first
    can be inadmissible; money out with no purchase-invoice evidence can have
    its cuota withheld for want of the invoice that alone mints a deduction
    provenance (LIVA art. 97.Uno), and money out that holds the invoice but no
    deduction kind is left out of the deducible total until the kind is stated.
    Any other row with neither a kind nor a provenance has nothing to report on
    this axis, and skipping it keeps the readiness pass off the classification
    pipeline for the rest of a ledger.
    """
    if (
        transaction.deduction_fact_kind is None
        and transaction.deduction_provenance is None
        and transaction.direction is not TransactionDirection.OUTGOING
    ):
        return None
    from .iva_transaction import iva_transaction_gate_issue

    issue = iva_transaction_gate_issue(transaction, resolved_period=period, operation=operation)
    if issue is None or issue.reason not in IVA_LEDGER_DEDUCTION_GATE_REASONS:
        return None
    return issue


def business_proportionality_for(transaction: Transaction) -> Decimal | None:
    """Return the transaction’s reviewed business proportion."""
    return business_proportion(transaction.business_classification, transaction.business_pct)


def iva_category_deductible_proportion(
    transaction: Transaction,
    proportion: Decimal,
    *,
    operation_date: date,
    year: int,
    operation: PinnedAuthorityOperation,
) -> Decimal | None:
    """Return the share of a received row's cuota its category lets it deduct, or ``None`` for none.

    ``proportion`` is the row's business share: ``1`` for a BUSINESS row, the
    stated degree of use for a MIXED one. The category's IVA treatment decides
    what that share is worth (LIVA art. 95):

    - ``not_deductible``: a MIXED row deducts nothing; a BUSINESS row keeps its share.
    - ``degree_of_use``: the row's share.
    - ``bien_inversion_degree_of_use``: a MIXED row deducts its share only when
      the good's value makes it a bien de inversión (LIVA art. 108.Dos.5.º).
    - ``vehicle_presumption``: what LIVA art. 95.Tres.2.ª presumes for the row's
      stated vehicle use, and otherwise the category's general presumption. It
      displaces a MIXED row's stated share and a BUSINESS row's whole one alike:
      neither the stated figure nor booking the vehicle in the activity proves a
      degree of use (art. 95.Tres.4.ª), and a proven one is regularized, not
      deducted up front (art. 95.Tres.3.ª).

    A BUSINESS row without a category, or whose category the pinned authority
    does not declare, keeps its own share. A MIXED one never reaches this
    function: :func:`iva_mixed_use_treatment_is_undetermined` refuses it first.

    Args:
        transaction: The received ledger row.
        proportion: The row's business share.
        operation_date: The date the bien de inversión threshold is read for.
        year: The filing year whose category profiles apply.
        operation: The caller-owned authority generation.

    Returns:
        The deductible share, or ``None`` when the category grants no deduction
        for the row's use.
    """
    rule = _category_iva_mixed_use_rule(transaction, year=year, operation=operation)
    if rule is None:
        return proportion
    mixed = transaction.business_classification is BusinessClassification.MIXED
    if rule.share is IvaMixedUseShare.VEHICLE_PRESUMPTION:
        stated = transaction.iva_vehicle_use
        if stated is None:
            return rule.presumed_share
        return _stated_vehicle_use_share(stated, proportion, operation_date=operation_date, operation=operation)
    if not mixed or rule.share is IvaMixedUseShare.DEGREE_OF_USE:
        return proportion
    if rule.share is IvaMixedUseShare.BIEN_INVERSION_DEGREE_OF_USE:
        base = effective_eur_taxable_base(transaction)
        threshold = bien_inversion_threshold(operation_date=operation_date, operation=operation)
        return proportion if base is not None and base >= threshold else None
    return None


def iva_mixed_use_treatment_is_undetermined(
    transaction: Transaction,
    *,
    year: int,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Return whether a MIXED received row's deduction cannot be decided from its category.

    LIVA art. 95 denies a deduction for simultaneous use unless the good is a bien
    de inversión or follows one, and the category is the typed statement of which
    it is. Without one the row's share is not a degree of use the law recognises,
    and zero is not established either.

    Args:
        transaction: The received ledger row.
        year: The filing year whose category profiles apply.
        operation: The caller-owned authority generation.

    Returns:
        ``True`` for a MIXED row whose category declares no IVA treatment under
        ``operation``; ``False`` otherwise.
    """
    if transaction.business_classification is not BusinessClassification.MIXED:
        return False
    return _category_iva_mixed_use_rule(transaction, year=year, operation=operation) is None


def _category_iva_mixed_use_rule(
    transaction: Transaction,
    *,
    year: int,
    operation: PinnedAuthorityOperation,
) -> IvaMixedUseRule | None:
    """Return the IVA treatment the row's category declares, or ``None``."""
    if transaction.category_id is None:
        return None
    try:
        category = require_spending_category(
            transaction.category_id,
            effective_date=date(year, 12, 31),
            authority=operation,
        )
    except RegistryValidationError:
        return None
    return resolve_category_profile(category, year, operation=operation).proportionality.iva_mixed_use


_VEHICLE_USE_TREATMENT_FACT_ID: Final = "liva-art-95-vehicle-use-treatment"
_VEHICLE_USE_AT_DEGREE_OF_USE: Final = "degree_of_use"


def _stated_vehicle_use_share(
    stated: IvaVehicleUse,
    proportion: Decimal,
    *,
    operation_date: date,
    operation: PinnedAuthorityOperation,
) -> Decimal:
    """Return what the registry's treatment of a stated vehicle use deducts, for the row's date."""
    resolved = operation.resolve_governed_fact(
        MappingFactQuery(
            fact_id=_VEHICLE_USE_TREATMENT_FACT_ID,
            date_axis=DateAxis.TRANSACTION_DATE,
            effective_date=operation_date,
        )
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise RegistryValidationError(f"{_VEHICLE_USE_TREATMENT_FACT_ID} must resolve to a mapping")
    treatment = next((entry.value for entry in resolved.payload.entries if entry.key == stated.value), None)
    if treatment == _VEHICLE_USE_AT_DEGREE_OF_USE:
        return proportion
    if not isinstance(treatment, str):
        raise RegistryValidationError(f"{_VEHICLE_USE_TREATMENT_FACT_ID} declares no treatment for {stated.value!r}")
    return Decimal(treatment)


_BIEN_INVERSION_THRESHOLD_FACT_ID: Final = "iva-bien-inversion-escaso-valor-threshold"


def bien_inversion_threshold(*, operation_date: date, operation: PinnedAuthorityOperation) -> Decimal:
    """Return the acquisition value below which a good is not a bien de inversión (LIVA art. 108.Dos.5.º)."""
    resolved = operation.resolve_governed_fact(
        ScalarFactQuery(
            fact_id=_BIEN_INVERSION_THRESHOLD_FACT_ID,
            date_axis=DateAxis.TRANSACTION_DATE,
            effective_date=operation_date,
        )
    )
    if not isinstance(resolved, ResolvedScalarFact) or not isinstance(resolved.payload.value, Decimal):
        raise RegistryValidationError(f"{_BIEN_INVERSION_THRESHOLD_FACT_ID} must resolve to one decimal amount")
    return resolved.payload.value


def missing_tax_fact_reason(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssueReason | None:
    """Return the first missing tax fact, if any."""
    reasons = iva_ledger_missing_fact_reasons(transaction, operation=operation)
    return reasons[0] if reasons else None


#: The required IVA tax fact behind each missing-fact reason, in report order.
#:
#: Read as the single source of both the probe and the emission set, so
#: :data:`IVA_LEDGER_MISSING_FACT_REASONS` cannot fall out of step with what
#: :func:`iva_ledger_missing_fact_reasons` actually emits. A hand-listed
#: companion set would drift the moment a fourth required fact is added, and
#: the readiness layer downstream keys its operator-facing mapping on that set.
_MISSING_FACT_REASON_BY_FIELD: Final[Mapping[str, IvaLedgerAggregationIssueReason]] = {
    "taxable_base": IvaLedgerAggregationIssueReason.MISSING_TAXABLE_BASE,
    "iva_amount": IvaLedgerAggregationIssueReason.MISSING_IVA_AMOUNT,
    "iva_rate": IvaLedgerAggregationIssueReason.MISSING_IVA_RATE,
}

#: Every reason :func:`iva_ledger_missing_fact_reasons` can emit, derived.
IVA_LEDGER_MISSING_FACT_REASONS: Final[frozenset[IvaLedgerAggregationIssueReason]] = frozenset(
    _MISSING_FACT_REASON_BY_FIELD.values(),
)

#: Every reason :func:`validate_iva_ledger_counterparty_category` can emit.
#:
#: Declared rather than derived because the three branches read three different
#: counterparty facts and collapsing them into one table would erase the legal
#: distinction between identification and establishment the gate turns on. A
#: behavioural gate exercises the real screen across the category matrix and
#: asserts the observed emissions equal this set, so the declaration is pinned
#: to behaviour rather than trusted.
IVA_LEDGER_COUNTERPARTY_GATE_REASONS: Final[frozenset[IvaLedgerAggregationIssueReason]] = frozenset(
    {
        IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_IDENTIFICATION_STATE,
        IvaLedgerAggregationIssueReason.DOMESTIC_IDENTIFICATION_ON_INTRA_COMMUNITY_TRANSACTION,
        IvaLedgerAggregationIssueReason.EU_MEMBER_STATE_ON_EXPORT_TRANSACTION,
        IvaLedgerAggregationIssueReason.MISSING_COUNTERPARTY_ESTABLISHMENT_ON_EXPORT,
    },
)

#: Every reason :func:`validate_iva_ledger_deduction_classification` can emit.
#:
#: Declared as a set for the same reason its two siblings are: the readiness
#: layer derives its own mapped domain from the union of the screens it runs,
#: so a screen that gains a reason has to move this set rather than arrive at a
#: bare subscript with no entry.
IVA_LEDGER_DEDUCTION_GATE_REASONS: Final[frozenset[IvaLedgerAggregationIssueReason]] = frozenset(
    {
        IvaLedgerAggregationIssueReason.INADMISSIBLE_DEDUCTION_CLASSIFICATION,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_REAGP_RECEIPT,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT,
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_CLASSIFICATION,
    },
)


def iva_category_by_spending_category(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> IvaCategory | None:
    """The IVA category a received row takes from its spending category, when it states none of its own.

    The registry relates some spending categories to the IVA category their
    payments fall in by nature: a RETA cuota or a tax is a compulsory levy and
    not the consideration for a supply (LIVA art. 4.Uno), so it is not subject.
    The relationship is read on the row's own date and never stored. A stated
    IVA category always prevails, and a row stating a non-zero cuota or recargo
    is read by what it states, so it is asked for its IVA category instead.
    """
    if (
        transaction.direction is not TransactionDirection.OUTGOING
        or transaction.iva_category is not None
        or transaction.category_id is None
    ):
        return None
    if any(figure is not None and figure != 0 for figure in (transaction.iva_amount, transaction.recargo_amount)):
        return None
    catalogue = resolve_iva_category_catalogue(
        effective_date=transaction_operation_date(transaction),
        authority=operation,
    )
    return catalogue.category_for_spending_category(transaction.category_id)


def is_received_outside_iva_scope(transaction: Transaction, *, operation: PinnedAuthorityOperation) -> bool:
    """Whether the row pays for an operation its IVA category places outside the IVA taxable event.

    The category is the row's own or, when it states none, the one its spending
    category takes (:func:`iva_category_by_spending_category`). Read against
    the registry's ``received_outside_iva_scope`` projection on the row's own
    date, whatever figures the row states. Such a received base reaches no box
    of Modelo 303 or 390: the returns' non-subject boxes declare only the
    operations the taxpayer performs, and no IVA soportado arises to deduct
    (:func:`~cadrumo.domain.calculations.registry.ledger_iva_bindings.declarable_ledger_iva_observations`
    drops it), so the row owes the return no euro base or cuota.
    """
    if transaction.direction is not TransactionDirection.OUTGOING:
        return False
    category = transaction.iva_category or iva_category_by_spending_category(transaction, operation=operation)
    if category is None:
        return False
    outside = registry_category_projection(
        "received_outside_iva_scope",
        effective_date=transaction_operation_date(transaction),
        authority=operation,
    )
    return category in outside


def is_payment_outside_iva_scope(transaction: Transaction, *, operation: PinnedAuthorityOperation) -> bool:
    """Whether the row pays for an operation outside the IVA taxable event and states no IVA figure.

    A RETA cuota is the plain case: the Seguridad Social contribution of an
    autónomo is no supply of goods or services, so no IVA soportado arises and
    no base imponible exists. The row says so through its IVA category, read
    against the registry's ``received_outside_iva_scope`` projection on the
    row's own date; that projection records that such a received base has no
    box to reach on Modelo 303 or 390. A row that states a base, a tipo, a
    cuota or a recargo is read by what it states, so this never overrides a
    figure the operator entered.
    """
    stated = (transaction.taxable_base, transaction.iva_rate, transaction.iva_amount, transaction.recargo_amount)
    if any(figure is not None for figure in stated):
        return False
    return is_received_outside_iva_scope(transaction, operation=operation)


def is_uncategorised_iva_candidate(transaction: Transaction) -> bool:
    """Whether the row states no IVA treatment at all: no IVA category and no IVA figure.

    The IVA treatment (its category, and the base, tipo, cuota and recargo it
    states) decides whether and where a movement counts on Modelo 303 and 390,
    so nothing is guessed for a row that states none: it is not part of those
    returns until it is categorised or excluded, and is named as incomplete.
    A row stating any figure, or a euro figure of its own, is read by what it
    states; a categorised row missing a figure is incomplete, not uncategorised.
    Callers screen a row outside the IVA taxable event by its spending category
    (:func:`is_received_outside_iva_scope`) first: it owes the returns nothing.
    """
    if transaction.iva_category is not None or transaction.eur_tax_substrate is not None:
        return False
    stated = (transaction.taxable_base, transaction.iva_amount, transaction.iva_rate, transaction.recargo_amount)
    return all(figure is None for figure in stated)


def iva_ledger_missing_fact_reasons(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaLedgerAggregationIssueReason, ...]:
    """Return missing IVA fact reasons for a transaction without projecting it.

    Each element is an :class:`IvaLedgerAggregationIssueReason` describing
    one absent required tax fact. A payment outside the IVA taxable event
    (:func:`is_received_outside_iva_scope`) owes none: its base reaches no
    box of Modelo 303 or 390, whatever it states.
    """
    if is_received_outside_iva_scope(transaction, operation=operation):
        return ()
    return _absent_tax_fact_reasons(transaction)


def _absent_tax_fact_reasons(transaction: Transaction) -> tuple[IvaLedgerAggregationIssueReason, ...]:
    return tuple(
        reason for field, reason in _MISSING_FACT_REASON_BY_FIELD.items() if getattr(transaction, field) is None
    )


#: The figures a purchase is asked for only so that a return can declare its base or cuota.
_DECLARED_FIGURE_REASONS: Final[frozenset[str]] = frozenset(
    reason.value
    for reason in (*IVA_LEDGER_MISSING_FACT_REASONS, IvaLedgerAggregationIssueReason.MISSING_EUR_TAX_SUBSTRATE)
)


def is_purchase_undeclared_on_periodic_return(transaction: Transaction, *, operation: PinnedAuthorityOperation) -> bool:
    """Whether the row is a purchase its own IVA category keeps out of every box of the periodic return.

    An exempt or 0 % purchase bears no cuota to deduct (LIVA art. 92.Uno), and
    the Modelo 303 instructions keep it out of the IVA deducible section. The
    registry's ``received_undeclared_on_periodic_return`` projection names the
    categories, read on the row's own date. The annual summary does declare
    such a purchase, so its base stays owed there.

    Only a stated category answers: a row without one may be a taxed purchase
    whose cuota the return deducts. A row stating a non-zero tipo, cuota or
    recargo contradicts the category, and one under the criterio de caja
    belongs to boxes 74 and 75, so both are still asked for their figures.
    """
    if transaction.direction is not TransactionDirection.OUTGOING or transaction.iva_category is None:
        return False
    if any((transaction.iva_rate, transaction.iva_amount, transaction.recargo_amount)):
        return False
    on_date = transaction_operation_date(transaction)
    if not is_iva_cash_accounting_none(transaction.cash_accounting_treatment, on_date, authority=operation):
        return False
    return transaction.iva_category in registry_category_projection(
        "received_undeclared_on_periodic_return",
        effective_date=on_date,
        authority=operation,
    )


class _LedgerRowIssue(Protocol):
    @property
    def transaction_id(self) -> str: ...

    @property
    def reason(self) -> StrEnum: ...


def issues_owed_to_return[IssueT: _LedgerRowIssue](
    issues: Iterable[IssueT],
    *,
    modelo: str,
    transaction_repository: TransactionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> tuple[IssueT, ...]:
    """Drop the missing figures of purchases ``modelo`` declares in no box; every other issue stays.

    Calculation and its ledger readiness check both read this, so neither
    refuses what the other admits. On any return but the periodic one nothing
    is dropped.
    """
    found = tuple(issues)
    if modelo != form_for_role("iva.periodic", authority=operation):
        return found
    asked = {issue.transaction_id for issue in found if issue.reason.value in _DECLARED_FIGURE_REASONS}
    if not asked:
        return found
    undeclared = {
        row.transaction_id
        for row in transaction_repository.load_by_ids(asked, operation=operation).values()
        if is_purchase_undeclared_on_periodic_return(row, operation=operation)
    }
    return tuple(
        issue
        for issue in found
        if issue.transaction_id not in undeclared or issue.reason.value not in _DECLARED_FIGURE_REASONS
    )


def received_outside_iva_scope_without_declarable_figures(
    transaction: Transaction,
    *,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether a received row outside the IVA taxable event lacks a figure an observation would be measured by.

    Such a row reaches no box (:func:`is_received_outside_iva_scope`), so it is
    asked for no base, tipo, cuota or euro figure, and with one of them absent
    there is nothing to observe.
    """
    if not is_received_outside_iva_scope(transaction, operation=operation):
        return False
    if transaction.iva_category is None:
        # Outside by its spending category: it states no category an observation could carry.
        return True
    return bool(_absent_tax_fact_reasons(transaction)) or lacks_eur_tax_substrate(transaction)


def missing_tax_fact_detail(reason: IvaLedgerAggregationIssueReason) -> str:
    """Describe the missing fact represented by a reason."""
    field = reason.value.removeprefix("missing_")
    return f"transaction has no {field} fact"


def prorrata_reference_for(
    reference_id: str | None, *, transaction_id: str, authority: GovernedFactSource
) -> ProrrataReference | IvaLedgerAggregationIssue | None:
    """Validate a prorrata reference or return its issue."""
    if reference_id is None:
        return None
    try:
        return validate_prorrata_reference(reference_id, authority=authority)
    except ProrrataInputError as exc:
        return IvaLedgerAggregationIssue(
            transaction_id=transaction_id,
            reason=IvaLedgerAggregationIssueReason.INVALID_PRORRATA_REFERENCE,
            detail=str(exc),
        )


def iva_rate_kind_for(
    rate: Decimal,
    *,
    on_date: date,
    operation: PinnedAuthorityOperation,
) -> IvaRateKind | None:
    """Return the tier a declared rate belongs to, or ``None`` if it is not one.

    Delegates to the domain's exact-one projection of the registry-owned
    value-to-tier direction. Multiple numeric rates can belong to one tier;
    only multiple distinct matching tiers make this declared rate ambiguous.
    Without a published discriminator that settles that ambiguity, this path
    refuses by returning ``None``.
    """
    return unique_rate_kind_for_declared_rate(
        spanish_eu_member_state(effective_date=on_date, authority=operation),
        rate,
        on_date,
        operation=operation,
    )
