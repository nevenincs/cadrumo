"""Persisted calculation source provenance and unresolved source conditions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal, Self

from pydantic import BaseModel, Field, model_validator

from ...core.aggregation import BindingSourceKind, BindingValueOutcome, CalculationSourceLineageRole
from ...core.authority_grade import BindingGradeCapReason
from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ..calculations.registry.ids import BindingId
from .errors import ModeloValidatedRecord, ModeloValidationError
from .source_disagreement import SourceDisagreementFact


class CalculationSourceRef(BaseModel):
    """One resolver-level source-object trace persisted on a calculation revision.

    The calculation source mesh (``cadrumo.application.aggregation``) resolves each
    registry binding source through an enrolled resolver and produces a typed
    ``CalculationSourceProvenance`` row per contributing source object. This is
    the DOMAIN-side, persistence-shaped projection of that provenance: it carries
    exactly the resolverâ†’source-objectâ†’fingerprint trace that lets an audit reader
    reconstruct which resolver mesh and which upstream source objects produced a
    revision, and whether those objects have since drifted.

    It deliberately does NOT carry ``legal_refs`` / ``source_refs`` â€” those are the
    per-casilla regulatory grounding already carried by
    :class:`~cadrumo.domain.calculations.registry.bindings.CasillaObservation` on the same
    revision; duplicating them here would fragment the grounding across two
    surfaces.

    ``source_casilla_ids`` is NOT grounding and the rationale above does
    not extend to it. It is a subject IDENTITY -- which casilla(s), if any,
    this source object's resolution feeds -- and nothing else on the revision
    carries it for the general (non-row-materialized) case; dropping it here
    was an omission the application-side
    :class:`~cadrumo.application.aggregation.source_mesh.CalculationSourceProvenance` did
    not itself make (it already carries the field). An empty tuple is honest
    when the originating resolver call site did not associate this row with a
    casilla â€” it is not fabricated as a claim of "no subject", only carried as
    "not linked at resolution time".

    Attributes:
        resolver_id: Exact canonical resolver identity that produced this row.
        resolved_binding_source: Canonical binding source owned by the resolver.
        contributor_source_kind: Upstream taxonomy token for this source node.
        contributor_binding_source: Canonical :class:`BindingSourceKind` when
            ``contributor_source_kind`` belongs to the binding taxonomy; ``None``
            for an external or non-binding contributor.
        lineage_role: Whether this row is the resolver-owned primary or supporting contributor.
        source_ref: Stable reference to the contributing source object
            (e.g. ``collectible_invoice:{invoice_id}``).
        fingerprint: Data-dependent digest of the contributing source object when
            the resolver produced one; ``None`` when the resolver emits a
            reference without a content digest.
        source_casilla_ids: Casilla identities this source object's resolution
            feeds, when the originating resolver associated one; empty when it
            did not. Carried straight from
    :attr:`~cadrumo.application.aggregation.source_mesh.CalculationSourceProvenance.source_casilla_ids`.
        dependency_treatment: The registry's declared dependency treatment for
            this carry, empty when the revision declares none. Unlike
            ``legal_refs`` / ``source_refs`` this carries no grounding duplicated
            elsewhere on the revision â€” it is the sole persisted trace of whether
            a carry is a ``factual_evidence`` fact to reconcile against or a
            ``direct_annual_settlement`` figure that settles the return, and an
            audit reader has no other way to recover that distinction after the
            fact. Carried here rather than gated here: the value is NOT withheld
            on the basis of its treatment.
        source_filing_year: The filing year of the source this node rests on,
            when the resolver recorded one: the source modelo's year for a
            relation carry, and the accrual year for a Modelo 193 disclosure
            phase row, which tells a pending row from a settled prior-accrual
            one. ``None`` means the year is unknown, including on every revision
            persisted before the field existed; it never means "the current
            year". It joins the revision identity only when present, so those
            revisions keep their content-addressed ids.
    """

    model_config = STRICT_FROZEN_CONFIG

    resolver_id: str = Field(min_length=1, max_length=128)
    resolved_binding_source: BindingSourceKind
    contributor_source_kind: str = Field(min_length=1, max_length=64)
    contributor_binding_source: BindingSourceKind | None
    lineage_role: CalculationSourceLineageRole
    source_ref: str = Field(min_length=1, max_length=256)
    parent_source_ref: str | None = Field(min_length=1, max_length=256)
    fingerprint: str | None = Field(default=None, min_length=1, max_length=256)
    source_casilla_ids: tuple[CasillaId, ...] = ()
    dependency_treatment: str = ""
    source_filing_year: FilingYear | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_coherent_lineage(self) -> CalculationSourceRef:
        try:
            contributor_kind = BindingSourceKind(self.contributor_source_kind)
        except ValueError:
            contributor_kind = None
        if self.contributor_binding_source is None:
            if contributor_kind is not None:
                raise ModeloValidationError(
                    "source provenance contributor_binding_source is required when contributor_source_kind "
                    "is a binding source kind",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
        elif contributor_kind is not self.contributor_binding_source:
            raise ModeloValidationError(
                "source provenance contributor_binding_source must equal contributor_source_kind",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if self.lineage_role is CalculationSourceLineageRole.PRIMARY:
            if self.parent_source_ref is not None:
                raise ModeloValidationError(
                    "primary source provenance cannot have a parent",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
        elif self.parent_source_ref is None:
            raise ModeloValidationError(
                "contributor source provenance requires a parent",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self


BOUND_INPUT_SOURCE_REF_PREFIX: Final[str] = "bound_input:"
"""Marks a source node that names one casilla value a resolver supplied directly rather than through a binding."""


def bound_input_source_ref(casilla_id: CasillaId) -> str:
    """Return the source reference of the node recording that a resolver supplied ``casilla_id``."""
    return f"{BOUND_INPUT_SOURCE_REF_PREFIX}{casilla_id}"


def bound_input_source_refs(rows: Iterable[CalculationSourceRef]) -> Mapping[CasillaId, CalculationSourceRef]:
    """Index the nodes recording a resolver-supplied casilla value by that casilla, without reading any value."""
    return MappingProxyType(
        {
            casilla_id: row
            for row in rows
            if row.lineage_role is CalculationSourceLineageRole.PRIMARY
            and row.source_ref.startswith(BOUND_INPUT_SOURCE_REF_PREFIX)
            for casilla_id in row.source_casilla_ids
        }
    )


BOUND_BINDING_SOURCE_REF_PREFIX: Final[str] = "bound_binding:"
"""Marks a source node that names one binding value a resolver supplied where the registry leaves it to the filer."""


IMPUTATION_DEFAULT_SOURCE_REF_PREFIX: Final[str] = "imputation_default:"
"""Marks a source node saying accrual placed a source's rows in an ejercicio because no election is recorded for it."""


def bound_binding_source_ref(binding_id: BindingId) -> str:
    """Return the source reference of the node recording that a resolver supplied ``binding_id``."""
    return f"{BOUND_BINDING_SOURCE_REF_PREFIX}{binding_id}"


def bound_binding_source_refs(rows: Iterable[CalculationSourceRef]) -> Mapping[BindingId, CalculationSourceRef]:
    """Index the nodes recording a resolver-supplied binding value by that binding, without reading any value.

    The binding-keyed sibling of :func:`bound_input_source_refs`: a value the
    registry leaves to the filer that a resolver supplied from the filer's own
    records is derived, and the node is the only evidence of it on a stored
    revision. Absence is not evidence of the opposite.
    """
    return MappingProxyType(
        {
            row.source_ref.removeprefix(BOUND_BINDING_SOURCE_REF_PREFIX): row
            for row in rows
            if row.lineage_role is CalculationSourceLineageRole.PRIMARY
            and row.source_ref.startswith(BOUND_BINDING_SOURCE_REF_PREFIX)
        }
    )


CALCULATION_SOURCE_ISSUE_MESSAGE_LIMIT: Final[int] = 512
"""A durable issue's technical account stops here, so a long one cannot fail the calculation it describes."""


class CalculationNoteSentence(StrEnum):
    """The catalogue sentence that states one note's facts."""

    CLAIM_GAP_ACCRUED = "claim_gap_accrued"
    CLAIM_GAP_FREE_METHOD = "claim_gap_free_method"
    INSTALMENT_FREE_GAP = "instalment_free_gap"
    ACCRUAL_UNAVAILABLE = "accrual_unavailable"
    ACCRUAL_CLASS_OUTSIDE_TABLE = "accrual_class_outside_table"
    """An element keeps a class of the other modality's amortization table, so no charge can be worked out."""
    AMORTIZATION_BOX_UNBOUND = "amortization_box_unbound"
    ACTIVITY_UNDECLARED = "activity_undeclared"
    AGRARIAN_EXCLUDED = "agrarian_excluded"
    RESIDENCE_PERIOD_UNKNOWN = "residence_period_unknown"
    ROW_UNREGISTERED = "row_unregistered"
    ROW_UNREGISTERED_UNDATED = "row_unregistered_undated"
    REGISTER_OWNED_ACQUISITION = "register_owned_acquisition"
    REGISTER_OWNED_ACQUISITION_UNDATED = "register_owned_acquisition_undated"
    BOOK_CLAIMED_PURCHASE = "book_claimed_purchase"
    BOOK_CLAIMED_PURCHASE_UNDATED = "book_claimed_purchase_undated"
    POSSIBLY_DURABLE_EXPENSE = "possibly_durable_expense"
    LEDGER_ROWS_OUTSIDE_PERIOD = "ledger_rows_outside_period"
    LEDGER_ROWS_UNPLACED = "ledger_rows_unplaced"
    LEDGER_ROWS_UNPLACED_NAMED = "ledger_rows_unplaced_named"
    """Movements no ejercicio takes hold the box, and the note names one of them by date, description and amount."""
    LEDGER_MOVEMENT_LEFT_OUT = "ledger_movement_left_out"
    """One movement left out because it is incomplete, by its date, description and amount and what it lacks."""
    ZERO_RATE_PURCHASE_WITHOUT_BOX = "zero_rate_purchase_without_box"
    """A 0 % purchase whose edition's instructions name exempt purchases only, by its date and amount."""
    INSURANCE_PREMIUM_DECLARED = "insurance_premium_declared"
    """An insurance purchase whose premium nothing separates from its surcharges, named the same way."""
    EXEMPT_PURCHASE_UNDER_ANOTHER_CATEGORY = "exempt_purchase_under_another_category"
    """A usually exempt purchase recorded under another IVA category, named the same way."""
    LEDGER_INVOICE_LEFT_OUT = "ledger_invoice_left_out"
    """One invoice left out beside the movement that contradicts it, by its number, counterparty, date and total."""
    INVOICE_NOT_SUBJECT_CUSTOMER_ABROAD = "invoice_not_subject_customer_abroad"
    """A sale recorded as not subject within Spain although its customer is abroad, by number, customer and total."""
    INVOICE_REVERSE_CHARGE_RATE_MISSING = "invoice_reverse_charge_rate_missing"
    """A reverse-charge purchase that states no IVA rate, by its number, supplier, date and total."""
    RECEIVED_INVOICE_LEFT_OUT = "received_invoice_left_out"
    """A received invoice left out because no counted movement names it, by its number, counterparty, date and total."""
    RECEIVED_INVOICE_PART_LEFT_OUT = "received_invoice_part_left_out"
    """A received invoice counted only for what its movements state, named the same way."""
    COLLECTION_EXCHANGE_DIFFERENCE = "collection_exchange_difference"
    """Collecting a foreign-currency invoice gained or lost EUR on its devengo value, and no box takes it."""
    COLLECTION_EXCHANGE_GAIN = "collection_exchange_gain"
    """Collecting a foreign-currency invoice brought more EUR than its devengo value, counted as income."""
    COLLECTION_EXCHANGE_LOSS = "collection_exchange_loss"
    """Collecting a foreign-currency invoice brought less EUR than its devengo value, counted as an expense."""
    ISSUED_INVOICE_BEFORE_ACTIVITY_START = "issued_invoice_before_activity_start"
    """An unpaid issued invoice left out because it accrued before the activity started."""
    RECEIVED_INVOICES_UNCLASSIFIED = "received_invoices_unclassified"
    EXPENSE_ITEMS_UNPLACED = "expense_items_unplaced"
    """Ledger movements that RIRPF art. 7 places in no ejercicio hold the box they would reach."""
    REGISTER_ROW_MISSING = "register_row_missing"
    REGISTER_COST_EXCEEDS_PAID = "register_cost_exceeds_paid"
    REGISTER_PRICE_EXCEEDS_BASE = "register_price_exceeds_base"
    REGISTER_PARTLY_ACCOUNTED = "register_partly_accounted"
    DISPOSAL_UNRESOLVED_INCOME = "disposal_unresolved_income"
    DISPOSAL_UNRESOLVED_NO_BOX = "disposal_unresolved_no_box"
    DISPOSAL_INSTALMENT_EXCESS_UNRESOLVED = "disposal_instalment_excess_unresolved"
    DISPOSAL_INSTALMENT_AGRARIAN_EXCESS = "disposal_instalment_agrarian_excess"
    DISPOSAL_MODULES_AGRARIAN_EXCESS = "disposal_modules_agrarian_excess"
    DISPOSAL_M131_EXCESS = "disposal_m131_excess"
    DISPOSAL_M131_EXCESS_UNRESOLVED = "disposal_m131_excess_unresolved"
    DISPOSAL_LATER_AFFECTATION = "disposal_later_affectation"
    DISPOSAL_ZERO_RESULT = "disposal_zero_result"
    DISPOSAL_FIGURE_NO_BOX = "disposal_figure_no_box"
    DISPOSAL_FIGURE_IN_BOX = "disposal_figure_in_box"
    DISPOSAL_FIGURE_ELEMENT_ROW = "disposal_figure_element_row"
    DISPOSAL_FIGURE_PROPERTY_ROW = "disposal_figure_property_row"
    DISPOSAL_SHARED_ROW = "disposal_shared_row"
    DISPOSAL_CLAIM_GAP = "disposal_claim_gap"
    DISPOSAL_MINIMUM_EXCEEDED_DEDUCTION = "disposal_minimum_exceeded_deduction"
    DISPOSAL_NO_MINIMUM_AUTHORITY = "disposal_no_minimum_authority"
    DISPOSAL_MINIMUM_UNRESOLVED = "disposal_minimum_unresolved"
    DISPOSAL_EXEMPTION_NOT_COMPUTED = "disposal_exemption_not_computed"
    ADVISORY_IMPUTATION_PERIOD_UNGROUNDED = "advisory_imputation_period_ungrounded"
    ADVISORY_VALUE_PROVEN_ZERO = "advisory_value_proven_zero"
    RETENCION_SOPORTADA_EVIDENCE_REQUIRED = "retencion_soportada_evidence_required"
    """A suffered-withholding class that may have income has neither a payer record nor an absence attestation."""
    RETENCION_SOPORTADA_ABSENCE_CONTRADICTED = "retencion_soportada_absence_contradicted"
    """A suffered-withholding class holds payer records and an operator's attestation that it has none."""
    RETENCION_SOPORTADA_INCOME_RECORD_REQUIRED = "retencion_soportada_income_record_required"
    """An absence attestation zeroes a credit but not the income of its class, which only a record states."""
    RETENCION_SOPORTADA_RECORD_FIGURE_MISSING = "retencion_soportada_record_figure_missing"
    """A stored payer record predates a figure an income casilla draws and does not state it."""
    CAPITAL_MOBILIARIO_POSITION_NOT_HELD = "capital_mobiliario_position_not_held"
    """Ledger rows name a savings position the profile does not hold on their date."""
    CAPITAL_MOBILIARIO_ROW_NOT_READABLE = "capital_mobiliario_row_not_readable"
    """Ledger rows of a savings position carry a concept, currency or sum the calculation cannot read."""
    CAPITAL_MOBILIARIO_FOREIGN_SOURCE = "capital_mobiliario_foreign_source"
    """A savings position's income comes from another state, whose double taxation is not computed."""
    CAPITAL_MOBILIARIO_INCOME_IN_KIND = "capital_mobiliario_income_in_kind"
    """A payer record states capital-mobiliario income in kind, which is not computed."""
    CAPITAL_MOBILIARIO_PAYER_EVIDENCE_MISSING = "capital_mobiliario_payer_evidence_missing"
    """A payer's linked rows have neither the payer's record nor an attestation that nothing was withheld."""
    CAPITAL_MOBILIARIO_PAYER_CHECK_MISMATCH = "capital_mobiliario_payer_check_mismatch"
    """The gross rebuilt from a payer's linked rows differs from the gross the payer's record states."""
    CAPITAL_MOBILIARIO_WITHHOLDING_SUM_MISMATCH = "capital_mobiliario_withholding_sum_mismatch"
    """The withholding rebuilt at the governed rate differs from the withholding the payer's record states."""
    CAPITAL_MOBILIARIO_PAYER_WITHOUT_ROWS = "capital_mobiliario_payer_without_rows"
    """A payer record states capital-mobiliario income that no linked ledger row shows."""
    PREVISION_SOCIAL_CONTRIBUTION_NOT_PLACED = "prevision_social_contribution_not_placed"
    """Contribution records of the ejercicio reach no box, and the filer has entered no contribution box."""
    PREVISION_SOCIAL_CONTRIBUTION_NOT_CERTIFIED = "prevision_social_contribution_not_certified"
    """No contribution certificate is recorded for the ejercicio, so the contribution boxes are not computed."""
    PREVISION_SOCIAL_PLACEMENT_INHERITED = "prevision_social_placement_inherited"
    """A box holds contributions placed by the official texts of an earlier ejercicio only."""
    CREDIT_SOURCE_DISAGREEMENT = "credit_source_disagreement"
    """A credit casilla's value and one of its declared cross-check sources state different amounts."""
    CREDIT_CROSS_CHECK_ABSENT = "credit_cross_check_absent"
    """A declared cross-check source of a credit casilla holds nothing to compare."""
    CREDIT_RESOLUTION_STALE = "credit_resolution_stale"
    """A figure the operator accepted is now disputed in another way than the one accepted."""
    CREDIT_RESOLUTION_APPLIED = "credit_resolution_applied"
    """The operator accepted the value in use for a disagreement this calculation persisted."""
    HOUSEHOLD_ROWS_INCOMPLETE = "household_rows_incomplete"
    """A household group states more people than the profile records."""
    HOUSEHOLD_ROW_FACT_UNSTATED = "household_row_fact_unstated"
    """A household row omits a fact the official design requires of every row of its group."""
    ASCENDANT_DISABILITY_MINIMUM_NOT_COMPUTED = "ascendant_disability_minimum_not_computed"
    """An ascendant the mínimo reaches has a disability, and its disability minimum is not computed."""
    PROFILE_FACT_UNRECORDED = "profile_fact_unrecorded"
    """A profile fact a calculation compares is unrecorded, so the box built on it stays open."""
    PROFILE_FACT_UNRECORDED_FOR_EJERCICIO = "profile_fact_unrecorded_for_ejercicio"
    """A profile fact stated per ejercicio states nothing for the ejercicio a box needs, so the box stays open."""
    INCOME_FAMILY_ROWS_CHANGED_SINCE_ENTRY = "income_family_rows_changed_since_entry"
    """An income family's ledger rows changed after the operator entered its figures by hand."""
    PRIOR_FILING_UNRECORDED = "prior_filing_unrecorded"
    """A box is built on a figure of an earlier filing, and that filing is not recorded, so the box stays open."""
    PRIOR_PERIOD_READ_FROM_CALCULATION = "prior_period_read_from_calculation"
    """An earlier period is not filed, so this calculation reads its figures from that period's own calculation."""
    PRIOR_VALUE_UNSTATED = "prior_value_unstated"
    """A box is built on a figure of an earlier filing the filer may state, and neither it nor the filing is held."""
    PRIOR_VALUE_NOT_APPLIED = "prior_value_not_applied"
    """An amount applied only when a figure of an earlier filing holds is left out, since the filer has not
    stated it.
    """
    WITHHOLDING_INVOICE_KIND_UNDECLARED = "withholding_invoice_kind_undeclared"
    """A received invoice states a retención and its payment says neither rent nor an activity's fee."""
    WITHHOLDING_INVOICE_ENTITY_PROFESSIONAL_FEE = "withholding_invoice_entity_professional_fee"
    """A received invoice states a retención on a company's professional fee, which bears none."""
    WITHHOLDING_INVOICE_RECIPIENT_UNKNOWN = "withholding_invoice_recipient_unknown"
    """A received invoice states a retención and its supplier's NIF does not say which income tax it pays."""
    WITHHOLDING_INVOICE_NON_RESIDENT = "withholding_invoice_non_resident"
    """A received invoice states a retención and its supplier is not resident in Spain."""
    WITHHOLDING_INVOICE_RATE_UNRECOGNISED = "withholding_invoice_rate_unrecognised"
    """A received invoice states a retención at a rate no activity rate matches."""
    WITHHOLDING_INVOICE_RENT_RATE_UNRECOGNISED = "withholding_invoice_rent_rate_unrecognised"
    """A received invoice states a retención on rent at a rate matching neither art. 100.2 rate."""
    WITHHOLDING_INVOICE_INCOMPLETE = "withholding_invoice_incomplete"
    """A received invoice states a retención and lacks the supplier's NIF or a euro value."""
    WITHHOLDING_INVOICE_PARTLY_PAID = "withholding_invoice_partly_paid"
    """A received invoice's linked payments cover part of it, so part of its retención is declared."""
    WITHHOLDING_INVOICE_SUBCLAVE_UNSTATED = "withholding_invoice_subclave_unstated"
    """A received invoice's retención rate belongs to several Modelo 190 subclaves, so its row states none."""
    WITHHOLDING_PERIOD_ATTESTED_EMPTY = "withholding_period_attested_empty"
    """The profile states the period paid nothing subject to retención: its figures are zero and no return is due."""
    WITHHOLDING_PERIOD_UNSTATED_EMPTY = "withholding_period_unstated_empty"
    """The period holds no retención and the profile question naming periods without one does not list it."""
    PRIZE_PAYMENT_WITHHOLDING_UNCAPTURED = "prize_payment_withholding_uncaptured"
    """A paid prize the ledger records bears retención, and no captured allocation declares it."""
    M347_PROVINCIA_UNRECORDED = "m347_provincia_unrecorded"
    """Modelo 347 records of Spanish counterparts whose provincia code no record states, listed together.

    Read only from revisions calculated before each counterpart was named on its own.
    """
    M347_PROVINCIA_UNSTATED = "m347_provincia_unstated"
    """One Spanish Modelo 347 declarado whose provincia the person has not stated for the counterparty."""
    DECLARED_PARTY_NAME_MISSING = "declared_party_name_missing"
    """One party a record names, for which the person has declared no filing name."""
    DECLARED_PARTY_NAME_SINGLE_SURNAME = "declared_party_name_single_surname"
    """One party declared as a natural person with one surname, which the record design gives no rule for."""
    DECLARED_PARTY_NAME_TOO_WIDE = "declared_party_name_too_wide"
    """One party whose declared filing name is wider than its field, with no rendering stated for that width."""
    M349_OPERATION_UNCLASSIFIED = "m349_operation_unclassified"
    """One invoice with a party in another member state and no cuota whose Modelo 349 operation no record states."""
    UNROUTED_IVA_BASE = "unrouted_iva_base"
    """One IVA record's base imponible that no box of the declaration draws for its category."""
    UNROUTED_IVA_CUOTA = "unrouted_iva_cuota"
    """One IVA record's cuota that no box of the declaration draws for its category."""
    UNROUTED_IVA_RECARGO = "unrouted_iva_recargo"
    """One IVA record's recargo de equivalencia that no box of the declaration draws for its category."""
    INVENTORY_PURCHASE_LEDGER_ROW_UNSTATED = "inventory_purchase_ledger_row_unstated"
    """Purchases of an inventory book state nothing about the ledger entry that books them."""
    INVENTORY_PURCHASE_CLAIM_REFUSED = "inventory_purchase_claim_refused"
    """Purchases of an inventory book name a ledger entry that cannot stand as the one that books them."""
    INVENTORY_BOOK_MISSING = "inventory_book_missing"
    """An activity in estimacion directa keeps no inventory book for the ejercicio, so its stock rows are unknown."""
    INVENTORY_CLOSING_UNRECORDED = "inventory_closing_unrecorded"
    """An inventory book of the ejercicio has no closing value recorded, so its stock variation is unknown."""
    INVENTORY_RETIRED_BOOK_HOLDS_STOCK = "inventory_retired_book_holds_stock"
    """A retired inventory book of the ejercicio still holds stock, which the rows cannot drop."""
    INVENTORY_BOOKS_DO_NOT_MATCH_ACTIVITIES = "inventory_books_do_not_match_activities"
    """The ejercicio's inventory books are not one for each activity in estimacion directa."""
    INVENTORY_ESTIMATION_REGIME_UNSTATED = "inventory_estimation_regime_unstated"
    """Inventory books are kept and the profile states no estimation regime on a day an activity is in force."""
    RECEIVED_INVOICE_NO_MOVEMENT = "received_invoice_no_movement"
    """A received invoice accrues in the period and no movement names it; ``invoice`` is its number."""
    RECEIVED_INVOICE_PART_COVERED = "received_invoice_part_covered"
    """A received invoice accrues in the period and its movements fall short of its base; ``invoice`` is its number."""
    # A let property's finding, one sentence per cause; ``record`` is the property or lease it names.
    RENTA_INMUEBLE_RECORD_UNREADABLE = "renta_inmueble_record_unreadable"
    RENTA_INMUEBLE_TITULARIDAD_UNSTATED = "renta_inmueble_titularidad_unstated"
    RENTA_INMUEBLE_ACQUISITION_DATE_UNSTATED = "renta_inmueble_acquisition_date_unstated"
    RENTA_INMUEBLE_NATURALEZA_UNSTATED = "renta_inmueble_naturaleza_unstated"
    RENTA_INMUEBLE_LEASE_NAMES_NO_PROPERTY = "renta_inmueble_lease_names_no_property"
    RENTA_INMUEBLE_ROW_NAMES_NO_LEASE = "renta_inmueble_row_names_no_lease"
    RENTA_INMUEBLE_ROW_NAMES_NO_PROPERTY = "renta_inmueble_row_names_no_property"
    RENTA_INMUEBLE_INCOME_ROW_ON_PROPERTY = "renta_inmueble_income_row_on_property"
    RENTA_INMUEBLE_EXPENSE_ROW_ON_LEASE = "renta_inmueble_expense_row_on_lease"
    RENTA_INMUEBLE_EXPENSE_ROW_WITHOUT_CONCEPT = "renta_inmueble_expense_row_without_concept"
    RENTA_INMUEBLE_CONCEPT_UNDECLARED = "renta_inmueble_concept_undeclared"
    RENTA_INMUEBLE_INCOME_OUTSIDE_LEASE = "renta_inmueble_income_outside_lease"
    RENTA_INMUEBLE_LEASE_WITHOUT_INCOME = "renta_inmueble_lease_without_income"
    RENTA_INMUEBLE_RELATIVE_FACT_UNSTATED = "renta_inmueble_relative_fact_unstated"
    RENTA_INMUEBLE_CURRENCY_UNCONVERTED = "renta_inmueble_currency_unconverted"
    RENTA_INMUEBLE_REGIME_NOT_PLENO_DOMINIO = "renta_inmueble_regime_not_pleno_dominio"
    RENTA_INMUEBLE_TITULAR_NOT_DECLARANT = "renta_inmueble_titular_not_declarant"
    RENTA_INMUEBLE_PROPERTY_ABROAD_LET = "renta_inmueble_property_abroad_let"
    RENTA_INMUEBLE_ACCESSORY_PROPERTY = "renta_inmueble_accessory_property"
    RENTA_INMUEBLE_CONCURRENT_LEASES = "renta_inmueble_concurrent_leases"
    RENTA_INMUEBLE_SEVERAL_LEASES = "renta_inmueble_several_leases"
    RENTA_INMUEBLE_TENANTS_BEYOND_NUMBERED = "renta_inmueble_tenants_beyond_numbered"
    RENTA_INMUEBLE_RELATIVE_TENANT = "renta_inmueble_relative_tenant"
    RENTA_INMUEBLE_IMPROVEMENT_IN_EJERCICIO = "renta_inmueble_improvement_in_ejercicio"
    RENTA_INMUEBLE_HELD_PART_OF_EJERCICIO = "renta_inmueble_held_part_of_ejercicio"
    RENTA_INMUEBLE_DAYS_UNACCOUNTED = "renta_inmueble_days_unaccounted"
    RENTA_INMUEBLE_IMPUTACION_VALOR_CATASTRAL_UNSTATED = "renta_inmueble_imputacion_valor_catastral_unstated"
    RENTA_INMUEBLE_IMPUTACION_VIGOR_UNSTATED = "renta_inmueble_imputacion_vigor_unstated"
    RENTA_INMUEBLE_IMPUTACION_USO_SIMULTANEO = "renta_inmueble_imputacion_uso_simultaneo"
    RENTA_INMUEBLE_IMPUTACION_RUSTICA = "renta_inmueble_imputacion_rustica"
    RENTA_INMUEBLE_ACQUISITION_COST_UNSTATED = "renta_inmueble_acquisition_cost_unstated"
    RENTA_INMUEBLE_CADASTRAL_VALUES_UNSTATED = "renta_inmueble_cadastral_values_unstated"
    RENTA_INMUEBLE_CUMULATIVE_AMORTISATION_UNSTATED = "renta_inmueble_cumulative_amortisation_unstated"
    RENTA_INMUEBLE_LETTING_START_UNSTATED = "renta_inmueble_letting_start_unstated"
    RENTA_INMUEBLE_PENDING_EXPENSES_UNSTATED = "renta_inmueble_pending_expenses_unstated"
    RENTA_INMUEBLE_PENDING_EXPENSES_HELD_RETURN_UNSTATED = "renta_inmueble_pending_expenses_held_return_unstated"
    RENTA_INMUEBLE_PENDING_EXPENSES_TOTAL_UNSPLIT = "renta_inmueble_pending_expenses_total_unsplit"
    RENTA_INMUEBLE_REDUCTION_FACT_UNSTATED = "renta_inmueble_reduction_fact_unstated"
    RENTA_INMUEBLE_REDUCTION_TENANTS_MIXED = "renta_inmueble_reduction_tenants_mixed"
    RENTA_INMUEBLE_WITHHOLDING_PAYER_NO_TENANT = "renta_inmueble_withholding_payer_no_tenant"
    RENTA_INMUEBLE_WITHHOLDING_PAYER_SEVERAL_PROPERTIES = "renta_inmueble_withholding_payer_several_properties"
    RENTA_INMUEBLE_BOXES_NOT_OFFERED = "renta_inmueble_boxes_not_offered"


GRADE_CAP_NOTE_SENTENCES: Final[Mapping[BindingGradeCapReason, CalculationNoteSentence]] = MappingProxyType(
    {BindingGradeCapReason.IMPUTATION_PERIOD_UNGROUNDED: CalculationNoteSentence.ADVISORY_IMPUTATION_PERIOD_UNGROUNDED}
)
"""The one sentence that states a capped value's facts, by the reason its binding is capped."""

if set(GRADE_CAP_NOTE_SENTENCES) != set(BindingGradeCapReason):
    raise ValueError("every binding grade-cap reason is worded by exactly one calculation note sentence")


class CalculationNoteFact(BaseModel):
    """What one note says about its own subject: a catalogue sentence and the values it names.

    A note's reason says what kind of thing was noticed, and several notes can share
    a reason. This says which row, element, interval and amount this one is about, so
    what was known at calculation stays readable in every language after the process
    that calculated it has gone. Values are the sentence's dates, amounts and box.

    A fact is part of its revision's identity, and an element's name is not a tax
    fact, so ``element_refs`` holds which elements it speaks of and the name is
    read when the note is shown: renaming an element moves no revision. ``row_refs``
    keeps two rows of one date and amount apart; neither is ever shown.
    """

    model_config = STRICT_FROZEN_CONFIG

    sentence: CalculationNoteSentence
    values: tuple[tuple[str, str], ...] = ()
    element_refs: tuple[str, ...] = ()
    row_refs: tuple[str, ...] = ()

    @classmethod
    def of(
        cls,
        sentence: CalculationNoteSentence,
        /,
        *,
        elements: Iterable[str] = (),
        rows: Iterable[str] = (),
        **values: object,
    ) -> Self:
        """Build the fact from the elements and rows it speaks of and its named values, in a stable order."""
        return cls(
            sentence=sentence,
            values=tuple(sorted((name, str(value)) for name, value in values.items())),
            element_refs=tuple(elements),
            row_refs=tuple(rows),
        )

    def identity(self) -> tuple[str, ...]:
        """Flatten the fact for a revision's content identity and for telling two notes apart."""
        return (
            self.sentence.value,
            *(part for pair in self.values for part in pair),
            *self.element_refs,
            *self.row_refs,
        )


class RecordedCalculationNote(BaseModel):
    """A note kept with a calculation, as verification and export restate it."""

    model_config = STRICT_FROZEN_CONFIG

    reason: str = Field(min_length=1, max_length=64)
    fact: CalculationNoteFact
    element_names: tuple[tuple[str, str], ...] = ()
    """The current name of each element the fact speaks of that still has one, read for this showing."""
    message: str = ""
    """The fact in words, in the language of this showing, for a reader that draws it as it stands."""
    detail: str = ""
    """What kind of note this is, in the same language."""


DISAGREEMENT_REASONS: Final[frozenset[str]] = frozenset({"credit_source_disagreement", "precedence_tier_divergence"})
"""The persisted reasons that carry a source disagreement, and only those."""

#: The reason a persisted :class:`CalculationSourceIssue` may carry.
CalculationSourceIssueReason = Literal[
    "unrouted_observation",
    "unrouted_declarable_quantity",
    "zero_rate_purchase_without_box",
    "insurance_premium_declared",
    "exempt_purchase_under_another_category",
    "iva_selected_scope_evidence_failure",
    "iva_deduction_withheld_without_invoice",
    "iva_movement_uncategorised",
    "ledger_movement_incomplete",
    "iva_deduction_withheld_without_document",
    "iva_compensation_annual_source_evidence_failure",
    "withholding_detail_absent",
    "unresolved_binding",
    "terminal_origin_mismatch",
    "unhandled_binding_source",
    "source_domain_not_ready",
    "invoice_reverse_charge_cuota_not_derivable",
    "m349_operation_unclassified",
    "ledger_amortization_row_unregistered",
    "activity_asset_foral_territory",
    "activity_asset_residence_unresolved",
    "activity_asset_claim_gap",
    "activity_asset_accrual_unavailable",
    "activity_asset_activity_undeclared",
    "activity_asset_agrarian_excluded",
    "activity_asset_residence_period_unknown",
    "activity_asset_disposal_finding",
    "register_acquisition_exceeds_ledger",
    "register_acquisition_partly_accounted",
    "register_acquisition_row_missing",
    "register_owned_capital_acquisition",
    "inventory_book_claimed_purchase",
    "ledger_expense_may_be_durable",
    "household_rows_incomplete",
    "household_row_fact_unstated",
    "ascendant_disability_minimum_not_computed",
    "descendant_minimum_not_computed",
    "income_family_not_computed",
    "prior_value_not_applied",
    "prior_period_unfiled",
    "withholding_invoice_partly_paid",
    "withholding_period_attested_empty",
    "withholding_period_unstated_empty",
    "advisory_binding_value",
    "credit_source_disagreement",
    "credit_cross_check_absent",
    "credit_resolution_stale",
    "precedence_tier_divergence",
]


class CalculationSourceIssue(BaseModel):
    """One durable unresolved source condition found while calculating a revision.

    Resolver diagnostics are useful calculate-time operator feedback, but a
    filing-grade verification runs later against the persisted calculation
    revision.  This narrow envelope carries a source condition that reached no
    binding, without misrepresenting it as source provenance for a computed
    output.

    Every reason below must survive to the persisted revision, because each
    describes a condition the filing cannot treat as complete.
    ``unrouted_observation`` is a row no binding consumes at all.
    ``unrouted_declarable_quantity`` is an independent quantity that consumed
    rows carry and no binding drawing that quantity reaches â€” the row-keyed
    screens are silent on it by construction, so a verify or export gate that
    saw only the row condition would read their silence as confirmation.
    ``iva_selected_scope_evidence_failure`` is a ledger IVA row whose selected
    filing scope cannot be completed from its recorded tax evidence.
    ``iva_deduction_withheld_without_invoice`` is a received ledger row whose
    cuota stays out of the deducible total because no purchase invoice is
    attached or linked; it warns rather than withholds filing.
    ``iva_movement_uncategorised`` is an in-period business movement that
    states no IVA category or figure, so it is not part of the return and
    reaches no box; it warns and names the movement rather than withholds.
    ``ledger_movement_incomplete`` is a movement any ledger leaves out because
    it lacks a fact the declaration reads or its own amounts disagree; its
    ``fact`` names it and what it lacks, and it warns rather than withholds.
    ``iva_deduction_withheld_without_document`` is the same for a row whose
    deduction rests on another document (LIVA art. 97.Uno.3.º and 5.º, art.
    97.Dos): the import's liquidation document, the REAGP receipt or the
    rectifying document. Verification refuses it under that document.
    ``iva_compensation_annual_source_evidence_failure`` is a required Modelo
    390 annual partition whose filed Modelo 303 source set is incomplete or
    stale. ``withholding_detail_absent`` is an annual withholding summary whose
    per-perceptor-clave detail store held no observation for the year, so its
    percepciones count rests on a zero the store cannot support. A contradictory
    source is refused during calculation before a revision can be persisted.

    The remaining reasons each mean a filed figure is missing or cannot be
    trusted. ``unresolved_binding`` is a box printed on the form whose declared
    source produced no value, named by ``casilla_id``, which must never read as
    a zero. ``unhandled_binding_source`` is a declared source with no
    executable route. ``source_domain_not_ready`` is a source store that could
    not be read yet.
    ``m349_operation_unclassified`` is an invoice with a party in another member
    state and no cuota whose Modelo 349 operation no record states, so the
    recapitulativa leaves it out.
    These block filing until a recalculation clears them.
    ``invoice_reverse_charge_cuota_not_derivable`` is a reverse-charge purchase
    left out because no record states its rate; it is named and withholds
    nothing.
    ``terminal_origin_mismatch`` is a value that reached the declaration by an
    undeclared route; it persists so a reopened declaration still shows it, but
    withholds nothing, because the route it reports may lack a terminal origin by
    design. ``ledger_amortization_row_unregistered`` is a ledger row in an
    amortization category no registered element owns.
    ``activity_asset_foral_territory`` is a period in a foral territory, whose
    amortization is determined under foral rules.
    ``activity_asset_residence_unresolved`` is a tax residence that could not be
    read while the register holds elements. These three persist in the same way:
    the amortization is left out and the rest of the declaration stands.
    The other activity-asset reasons persist as durable notes for the same cause:
    what was known about the register at calculation stays with the filed record.
    None of them withholds anything. ``advisory_binding_value`` is a value a
    binding produced whose declared grade cap stops it at calculation: it names
    the box the value reaches and the binding, and withholds filing until a
    recalculation under an uncapped binding clears it. ``value_outcome`` is
    what the resolver stated beside that value: a proven zero persists too, so a
    reopened declaration still shows the zero was proven, and withholds nothing;
    a capped note without a stated outcome withholds. Only that reason carries an
    outcome. ``credit_source_disagreement`` is a credit casilla whose value
    source and a declared cross-check source differ by any amount; it carries
    the whole :class:`~.source_disagreement.SourceDisagreementFact` in
    ``disagreement`` and withholds filing. ``credit_cross_check_absent`` is a
    declared cross-check source with nothing to compare, which reads "not
    cross-checked", never agreement, and withholds nothing.
    ``credit_resolution_stale`` is a figure the operator accepted that is now
    disputed in another way than the one accepted: the resolution no longer
    covers it, the disagreement it restates still withholds filing, and the note
    itself withholds nothing. ``fact`` states such a note's own row, element, interval and
    amount. ``binding_source`` is ``None`` only where the condition names no
    binding source kind.
    outcome. ``household_rows_incomplete`` is a household group whose stated
    count is larger than the rows the profile records: the recorded rows are
    used and the group is not proven complete; it withholds nothing.
    ``household_row_fact_unstated`` is a stored household row that omits a fact
    the official design requires of every row, such as an ascendant's NIF: it
    withholds checking, exporting and filing until the profile states the fact.
    ``ascendant_disability_minimum_not_computed`` is an ascendant the mínimo por
    ascendientes reaches whose grade reaches the disability threshold: the
    disability minimum for that ascendant is not computed, so it withholds checking,
    exporting and filing rather than leave the minimum silently out.
    ``descendant_minimum_not_computed`` is a profile that neither records a
    descendant nor states that there are none: the mínimo por descendientes is
    left unworked rather than read as zero, the result does not include it, and
    it withholds nothing.
    ``prior_value_not_applied`` is an amount the official text applies only when a
    figure of an earlier return holds, left out of the result while the filer has
    not stated that figure; it withholds nothing, since leaving a reduction out
    cannot lower the tax.
    ``prior_period_unfiled`` is an earlier period of this ejercicio that is not
    filed, whose figures were read from its own latest calculation: it withholds
    checking, exporting and filing until that period is filed and this
    declaration is calculated again.
    ``withholding_invoice_partly_paid`` is a received invoice whose retención is
    declared in proportion to the payments linked to it, and
    ``withholding_period_attested_empty`` a withholding period whose zero rests on
    the profile's statement that it paid nothing subject to retención; neither
    withholds anything. ``withholding_period_unstated_empty`` is a withholding
    period that holds no retención while the profile does not state that it paid
    nothing subject to one: its figures are zero, and it withholds checking,
    exporting and filing until the profile states the period.
    ``zero_rate_purchase_without_box`` is a 0 % purchase in an edition whose
    box names exempt purchases only, ``insurance_premium_declared`` an insurance
    purchase whose premium nothing separates from its surcharges, and
    ``exempt_purchase_under_another_category`` a usually exempt purchase recorded
    under another IVA category; none withholds anything.
    ``income_family_not_computed`` is an income family the taxpayer has, by
    classified ledger rows or a profile declaration, and the application has no
    calculator for: it withholds checking, exporting and filing until the
    family's casillas are entered by hand.
    ``fact`` states such a note's own row, element, interval and amount.
    ``binding_source`` is ``None`` only where the condition names no binding
    source kind. ``precedence_tier_divergence`` is a filed figure for
    which a higher source tier replaced a different value a lower tier held;
    ``disagreement`` states every tier's value and which one the calculation
    used, and it withholds filing until the sources agree. ``disagreement`` is
    carried by exactly the reasons in :data:`DISAGREEMENT_REASONS`.
    """

    model_config = STRICT_FROZEN_CONFIG

    reason: CalculationSourceIssueReason
    binding_source: BindingSourceKind | None
    message: str = Field(min_length=1, max_length=CALCULATION_SOURCE_ISSUE_MESSAGE_LIMIT)
    resolver_id: str | None = Field(default=None, min_length=1, max_length=128)
    source_ref: str | None = Field(default=None, min_length=1, max_length=256)
    casilla_id: CasillaId | None = None
    fact: CalculationNoteFact | None = None
    value_outcome: BindingValueOutcome | None = None
    disagreement: SourceDisagreementFact | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_outcome_on_capped_value_only(self) -> Self:
        if self.value_outcome is not None and self.reason != "advisory_binding_value":
            raise ModeloValidationError(
                "only a capped binding value carries a resolver-stated value outcome",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_disagreement_on_disagreement_reasons_only(self) -> Self:
        if (self.disagreement is not None) != (self.reason in DISAGREEMENT_REASONS):
            raise ModeloValidationError(
                "a source disagreement is carried by exactly the reasons that state one",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self


CAPITAL_MOBILIARIO_POSITION_REF_PREFIX: Final = "capital-mobiliario-position:"
"""Prefix of the source reference naming one savings occurrence, in the form ``{position_ref}:{detail_record}``."""


ACTIVITY_ASSET_CLAIM_REF_PREFIX: Final = "activity-asset-claim:"
"""Prefix of the source reference naming one effective amortization claim."""

ACTIVITY_ASSET_SCHEDULE_REF_PREFIX: Final = "activity-asset-schedule:"
"""Prefix of the source reference naming one element schedule by its fingerprint."""


ACTIVITY_ASSET_DISPOSAL_REF_PREFIX: Final = "activity-asset-disposal:"
"""Prefix of the source reference naming one baja by the revision that records it."""

ACTIVITY_ASSET_DISPOSAL_FIGURES_REF_PREFIX: Final = "activity-asset-disposal-figures:"
"""Prefix of the source reference naming what one baja's figures rested on and came to, by digest."""


class ActivityAssetConsumption(BaseModel):
    """The activity-asset register state one calculation rested on.

    Claim identity hashes the claim's content, so a claim cannot name the
    calculation that consumed it. The calculation records the claims and
    schedules instead, and any difference between that record and what the
    register yields now means the calculation no longer reflects the register.

    Attributes:
        claim_ids: Sorted identities of the effective claims consumed.
        schedule_fingerprints: Sorted fingerprints of the element schedules
            consumed where no claim stood behind the amount (Modelo 130 accrual).
        disposal_revision_ids: Sorted identities of the revisions recording a baja
            the calculation's period reaches, so a late baja reads as drift even
            where it changed no claim.
        disposal_digests: Sorted digests of those bajas' inputs and results, so a
            claim of an earlier year that moves a baja's figures reads as drift even
            where the revision and the year's claims stand as they were.
    """

    model_config = STRICT_FROZEN_CONFIG

    claim_ids: tuple[str, ...] = ()
    schedule_fingerprints: tuple[str, ...] = ()
    disposal_revision_ids: tuple[str, ...] = ()
    disposal_digests: tuple[str, ...] = ()

    @classmethod
    def from_source_refs(cls, source_refs: Iterable[str]) -> ActivityAssetConsumption:
        """Read the consumption out of source references, ignoring every other kind."""
        claims: set[str] = set()
        schedules: set[str] = set()
        disposals: set[str] = set()
        digests: set[str] = set()
        for source_ref in source_refs:
            if source_ref.startswith(ACTIVITY_ASSET_CLAIM_REF_PREFIX):
                claims.add(source_ref.removeprefix(ACTIVITY_ASSET_CLAIM_REF_PREFIX))
            elif source_ref.startswith(ACTIVITY_ASSET_SCHEDULE_REF_PREFIX):
                schedules.add(source_ref.removeprefix(ACTIVITY_ASSET_SCHEDULE_REF_PREFIX))
            elif source_ref.startswith(ACTIVITY_ASSET_DISPOSAL_REF_PREFIX):
                disposals.add(source_ref.removeprefix(ACTIVITY_ASSET_DISPOSAL_REF_PREFIX))
            elif source_ref.startswith(ACTIVITY_ASSET_DISPOSAL_FIGURES_REF_PREFIX):
                digests.add(source_ref.removeprefix(ACTIVITY_ASSET_DISPOSAL_FIGURES_REF_PREFIX))
        return cls(
            claim_ids=tuple(sorted(claims)),
            schedule_fingerprints=tuple(sorted(schedules)),
            disposal_revision_ids=tuple(sorted(disposals)),
            disposal_digests=tuple(sorted(digests)),
        )

    @property
    def is_empty(self) -> bool:
        """Whether the calculation rested on no register state."""
        return (
            not self.claim_ids
            and not self.schedule_fingerprints
            and not self.disposal_revision_ids
            and not self.disposal_digests
        )

    def disposals_changed_from(self, other: ActivityAssetConsumption) -> int:
        """How many bajas differ from ``other``: recorded or dropped, or standing with other figures."""
        ours, theirs = set(self.disposal_digests), set(other.disposal_digests)
        return max(
            len(set(self.disposal_revision_ids) ^ set(other.disposal_revision_ids)),
            len(ours - theirs),
            len(theirs - ours),
        )


def validate_revision_source_provenance(rows: Sequence[CalculationSourceRef]) -> None:
    """Require unique primary identities and a declared primary parent for each contributor."""
    primary_refs = tuple(row.source_ref for row in rows if row.lineage_role is CalculationSourceLineageRole.PRIMARY)
    if len(primary_refs) != len(set(primary_refs)):
        raise ModeloValidationError(
            "source provenance primary reference is ambiguous",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    primary_ref_set = frozenset(primary_refs)
    if any(
        row.parent_source_ref not in primary_ref_set
        for row in rows
        if row.lineage_role is CalculationSourceLineageRole.CONTRIBUTOR
    ):
        raise ModeloValidationError(
            "source provenance contributor parent does not resolve to a primary",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def element_names_of(fact: CalculationNoteFact | None, names: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Pick out the names a fact's elements go by now; an element that no longer has one is simply absent."""
    if fact is None:
        return ()
    return tuple((ref, names[ref]) for ref in fact.element_refs if ref in names)


def recorded_calculation_notes(
    issues: Iterable[CalculationSourceIssue], *, names: Mapping[str, str] | None = None
) -> tuple[RecordedCalculationNote, ...]:
    """The notes a calculation kept that state their own facts, once each and in the order they were raised."""
    return tuple(
        dict.fromkeys(
            RecordedCalculationNote(
                reason=issue.reason, fact=issue.fact, element_names=element_names_of(issue.fact, names or {})
            )
            for issue in issues
            if issue.fact is not None
        )
    )
