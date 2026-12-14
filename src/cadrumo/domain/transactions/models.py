"""Strict immutable transaction-catalogue boundary models."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated, Self, override
from weakref import WeakValueDictionary

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    SkipValidation,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import core_schema

from ...core.concepto_capital_mobiliario import ConceptoCapitalMobiliario
from ...core.concepto_ingreso import ConceptoIngreso
from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.external_constants import CLASSIFIED_BY_AUTO, DEFAULT_CURRENCY
from ...core.filing_year import FourDigitYear
from ...core.gasto_capital_inmobiliario import GastoCapitalInmobiliario
from ...core.hashing import content_hash_hex
from ...core.identity.bucket import BucketId
from ...core.identity.transaction_ids import TransactionId
from ...core.iva_deduction_fact import IvaDeductionFactKind
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.codes import normalise_iso_3166_alpha2_jurisdiction
from ...core.prorrata_exclusions import Art104TresExclusion
from ...core.registry_token import RegistryToken
from ...core.time.clock import now
from ...core.tipos_actividad import TipoActividad
from ...core.type_adapters import OBJECT_TUPLE_ADAPTER
from ...core.type_guards import is_object_mapping
from ..calculations.registry.capital_mobiliario_facts import require_concepto_capital_mobiliario
from ..calculations.registry.concepto_ingreso import require_concepto_ingreso
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.eu_member_state_catalogue import (
    require_eu_member_state,
    resolve_eu_member_state_catalogue,
)
from ..calculations.registry.facts.resolution import reading_dated_facts_below_support
from ..calculations.registry.gasto_capital_inmobiliario import require_gasto_capital_inmobiliario
from ..calculations.registry.governed_fact_boundary import (
    authority_context,
    authority_from_context,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.iva_category_catalogue import require_iva_category
from ..calculations.registry.iva_deduction_catalogue import require_iva_deduction_fact_kind
from ..calculations.registry.iva_legal_vocabulary import require_iva_exemption_article
from ..calculations.registry.prorrata_exclusions import resolve_art104_tres_exclusion_catalogue
from ..calculations.registry.prorrata_vocabulary import require_input_classification
from ..identifiers import canonical_decimal_string
from ..iva.deduction_facts import IvaDeductionClassificationProvenance
from ..iva.prorrata import InputClassification
from ..iva.schema import (
    EUMemberState,
    IvaCashAccountingPaymentEvidence,
    IvaCashAccountingTreatment,
    IvaCategory,
    IvaExemptionArticle,
    default_iva_cash_accounting_treatment,
)
from ..iva.vehicle_use import IvaVehicleUse
from .cash_accounting_validation import validate_cash_accounting_axis
from .classification_origin import ClassificationOrigin
from .dates import transaction_operation_date
from .enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from .errors import TransactionValidationError
from .eur_tax_substrate import EurTaxSubstrate
from .gross_validation import validate_gross_reconstitution
from .ledger_links import validate_ledger_links
from .lineage_models import (
    ClassificationHistoryEntry,
    DecisionProvenance,
    SplitLineage,
    TransactionEditLineageEntry,
    TransactionEvidenceProvenanceEntry,
    TransactionLifecycleLineageEntry,
    derive_split_group_id,
    string_keyed_mapping,
)
from .m210_income_classification import M210IncomeClassification, default_m210_payer_mode
from .model_validation import (
    normalize_identifier_tuple,
    refusable_figures_of,
    require_aware_datetime,
    validate_business_pct_coupling,
    validate_classified_by_shape,
    validate_confidence_range,
    validate_figures_without_business,
    validate_iva_rate_is_fraction,
    validate_non_negative_decimal,
)
from .own_accounts import OwnAccountId
from .raw_transaction import RawTransaction
from .retencion_facts import retencion_effective_date

__all__ = ["DecisionProvenance", "derive_split_group_id"]


def derive_transaction_id(raw: RawTransaction, *, own_account_id: str | None = None) -> str:
    """Return the stable transaction hash for one raw transaction.

    This content hash is the single authority for storage, audit, and
    machine consumers, and it intentionally **changes when an
    id-affecting fact is edited** (an ``update`` re-derives it and records
    the superseded id as a ``previous_transaction_id`` on the heir's
    :class:`TransactionEditLineageEntry` chain). The operator-facing
    *lineage* convenience that lets an old, written-down handle still
    resolve to the current row through ``ledger history`` / ``view`` /
    ``track`` (see
    :func:`application.ledger.id_resolution.resolve_lineage_transaction_id`) is a
    **read-side lookup layer over this authoritative id**; it never
    freezes or re-mints the id, so the content-addressing invariant import
    dedup relies on is untouched.

    The taxpayer's own account enters the hash only when the row is bound to
    one, so an account-unassigned row keeps the id it has always had while
    the same movement on two own accounts yields two ids.

    Args:
        raw: The upstream immutable raw transaction emitted by a provider.
        own_account_id: The own bank account the movement belongs to, if bound.

    Returns:
        A lowercase SHA-256 digest derived from the provider identity,
        effective value date, amount, narrative fields and, when bound, the
        own account.
    """
    effective_value_date = raw.value_date or raw.booked_date
    payload: dict[str, str] = {
        "amount": canonical_decimal_string(raw.amount),
        "narrative": raw.description,
        "provider_id": raw.provider_transaction_id,
        "value_date": effective_value_date.isoformat(),
    }
    if own_account_id is not None:
        payload["own_account_id"] = own_account_id
    return content_hash_hex(payload)


def _derive_transaction_id_from_validated_data(data: dict[str, object]) -> str:
    raw = data.get("raw")
    if not isinstance(raw, RawTransaction):
        raise TransactionValidationError("raw is required before transaction_id can be derived")
    own_account_id = data.get("own_account_id")
    return derive_transaction_id(raw, own_account_id=own_account_id if isinstance(own_account_id, str) else None)


class _StoredRow:
    """Validation context for a row read back from the secure store.

    It names the admission checks such a row may skip. Validators recognise the
    context by identity of this private class, so no dictionary, flag or
    ambient state reaches it: the instances below are passed only by
    :func:`validate_authenticated_stored_transaction_json` and
    :func:`validate_stored_transaction_json`.
    """

    __slots__ = ("authority", "skipped_checks")

    def __init__(
        self,
        skipped_checks: frozenset[str],
        *,
        authority: GovernedFactSource | None = None,
    ) -> None:
        self.skipped_checks = skipped_checks
        self.authority = authority


_DERIVED_TRANSACTION_ID_CHECK = "derived_transaction_id"

_FIGURES_WITHOUT_BUSINESS_CHECK = "figures_without_business"

_IVA_RATE_FRACTION_CHECK = "iva_rate_fraction"

#: A row written before personal rows were refused business figures may still
#: hold them. Reading it never refuses: the reader withholds those figures
#: (:func:`~.withheld_figures.withhold_figures_without_business`) and the row's next write drops
#: them, so only a new write meets the refusal.
#:
#: A row written before an IVA rate above one was refused may hold a percentage
#: such as ``21``. Reading it never refuses either: the row loads as stored, the
#: IVA aggregation gate refuses that rate as unsupported and names the row, and
#: the operator corrects it through the ledger edit, whose patch states a fraction.
_STORED_ROW = _StoredRow(frozenset({_FIGURES_WITHOUT_BUSINESS_CHECK, _IVA_RATE_FRACTION_CHECK}))

#: The derived-id re-hash re-proves what the store's binding already proves:
#: the transaction id is the object key the AEAD authenticates, and the
#: repository asserts the decoded id equals the addressed key. Every dated
#: registry rule stays, because a stored row does not record the authority
#: generation it was admitted under.
_AUTHENTICATED_STORED_ROW = _StoredRow(
    frozenset({_DERIVED_TRANSACTION_ID_CHECK, _FIGURES_WITHOUT_BUSINESS_CHECK, _IVA_RATE_FRACTION_CHECK})
)


def _skips_admission_check(info: ValidationInfo, check: str) -> bool:
    context = info.context
    return isinstance(context, _StoredRow) and check in context.skipped_checks


def _authority_from_info(info: ValidationInfo) -> GovernedFactSource | None:
    context = info.context
    if isinstance(context, _StoredRow):
        return context.authority
    return authority_from_context(context)


def validate_authenticated_stored_transaction_json[ModelT: BaseModel](
    model: type[ModelT],
    payload: bytes,
    *,
    authority: GovernedFactSource,
) -> ModelT:
    """Validate one stored transaction row the secure store authenticated in this call.

    Only the transaction repository's read paths call this, after the store
    decrypted the row under the AEAD binding of its namespace, object key,
    schema version and revision, and only for rows of the current schema
    version. Every structural, field and registry check runs against
    ``authority``; only the checks named by the authenticated-row context
    are skipped. Writes, imports, edits and every other decode validate in
    full through the ordinary boundaries.

    Args:
        model: The model the stored bytes encode, such as the storage envelope
            parameterised with :class:`Transaction`.
        payload: The authenticated plaintext row bytes.
        authority: Explicit governed-fact source pinning this stored-row read.

    Returns:
        The validated model.
    """
    selected = require_explicit_authority(authority, subject="validate_authenticated_stored_transaction_json")
    loaded = model.model_validate_json(
        payload,
        context=_StoredRow(_AUTHENTICATED_STORED_ROW.skipped_checks, authority=selected),
    )
    return validate_governed_model(loaded, authority=selected)


def validate_stored_transaction_json[ModelT: BaseModel](
    model: type[ModelT],
    payload: bytes,
    *,
    authority: GovernedFactSource,
) -> ModelT:
    """Validate one stored transaction row in full, as a row the store holds rather than a new write.

    Every admission check runs against ``authority``, including the derived-id
    re-hash, except the refusal of business figures on a personal row: a stored
    row may predate it, and reading it must not fail. A reader passes the
    decoded row through :func:`~.withheld_figures.withhold_figures_without_business`
    before anyone consumes it.

    Args:
        model: The model the stored bytes encode.
        payload: The stored plaintext row bytes.
        authority: Explicit governed-fact source pinning this stored-row read.

    Returns:
        The validated model.
    """
    selected = require_explicit_authority(authority, subject="validate_stored_transaction_json")
    loaded = model.model_validate_json(
        payload,
        context=_StoredRow(_STORED_ROW.skipped_checks, authority=selected),
    )
    return validate_governed_model(loaded, authority=selected)


def require_no_figures_without_business(transaction: Transaction) -> None:
    """Refuse to write ``transaction`` when its classification refuses a figure it carries.

    The row's own validation refuses the same thing when it is built; this is
    the write boundary's check, for a row copied rather than built.
    """
    validate_figures_without_business(
        transaction.business_classification, refusable_figures_of(transaction.business_classification, transaction)
    )


def _effective_date_for_enum_projection(info: ValidationInfo) -> date | None:
    raw = info.data.get("raw")
    if isinstance(raw, RawTransaction):
        return raw.value_date or raw.booked_date
    return None


def _translate_registry_enum_error(resolve: Callable[[], object]) -> object:
    try:
        return resolve()
    except RegistryValidationError as exc:
        raise TransactionValidationError(str(exc)) from exc


def _structural_token_coercer(
    field: str, token_type: type[RegistryToken]
) -> Callable[[object, ValidationInfo], object]:
    def coerce(value: object, _info: ValidationInfo) -> object:
        if value is None or isinstance(value, token_type):
            return value
        if isinstance(value, str):
            try:
                return token_type.from_registry(value)
            except (RegistryValidationError, ValueError) as exc:
                raise TransactionValidationError(str(exc)) from exc
        raise TransactionValidationError(f"{field} must be a {token_type.__name__} token")

    return coerce


def _dated_token_coercer(
    field: str, token_type: type[RegistryToken], require: Callable[..., object]
) -> Callable[[object, ValidationInfo], object]:
    """Return the projection of ``field`` through ``require`` on the row's effective date."""
    structural = _structural_token_coercer(field, token_type)

    def coerce(value: object, info: ValidationInfo) -> object:
        if value is None or isinstance(value, token_type):
            return value
        authority = _authority_from_info(info)
        if authority is None:
            return structural(value, info)
        effective_date = _effective_date_for_enum_projection(info)
        if effective_date is None:
            raise TransactionValidationError(
                f"{field} requires the transaction's effective date for registry resolution",
            )
        return _translate_registry_enum_error(
            lambda: require(value, effective_date=effective_date, authority=authority),
        )

    return coerce


def _coerce_deduction_fact_kind_field(value: object, info: ValidationInfo) -> object:
    if value is None or isinstance(value, IvaDeductionFactKind):
        return value
    authority = _authority_from_info(info)
    if authority is None:
        return _structural_token_coercer("deduction_fact_kind", IvaDeductionFactKind)(value, info)
    effective_date = _effective_date_for_enum_projection(info)
    return _translate_registry_enum_error(
        lambda: require_iva_deduction_fact_kind(value, effective_date=effective_date, authority=authority),
    )


def _coerce_counterparty_identification_state_field(value: object, info: ValidationInfo) -> object:
    if value is None or isinstance(value, EUMemberState):
        return value
    authority = _authority_from_info(info)
    if authority is None:
        return _structural_token_coercer("counterparty_identification_state", EUMemberState)(value, info)
    effective_date = _effective_date_for_enum_projection(info)
    return _translate_registry_enum_error(
        lambda: require_eu_member_state(value, effective_date=effective_date, authority=authority),
    )


_REGISTRY_TOKEN_PROJECTION_BY_FIELD: Mapping[str, Callable[[object, ValidationInfo], object]] = MappingProxyType(
    {
        "concepto_ingreso": _dated_token_coercer("concepto_ingreso", ConceptoIngreso, require_concepto_ingreso),
        "deduction_fact_kind": _coerce_deduction_fact_kind_field,
        "input_classification": _dated_token_coercer(
            "input_classification", InputClassification, require_input_classification
        ),
        "gasto_capital_inmobiliario": _dated_token_coercer(
            "gasto_capital_inmobiliario", GastoCapitalInmobiliario, require_gasto_capital_inmobiliario
        ),
        "concepto_capital_mobiliario": _dated_token_coercer(
            "concepto_capital_mobiliario", ConceptoCapitalMobiliario, require_concepto_capital_mobiliario
        ),
        "counterparty_identification_state": _coerce_counterparty_identification_state_field,
    },
)


def _project_registry_token_field(value: object, info: ValidationInfo) -> object:
    # A loaded row carries ``None`` in most of these fields, and every
    # projection returns it unchanged, so it is answered before the dispatch.
    if value is None:
        return None
    return _REGISTRY_TOKEN_PROJECTION_BY_FIELD[info.field_name or ""](value, info)


def _raw_effective_date_from_input(raw: object) -> date | None:
    if isinstance(raw, RawTransaction):
        return raw.value_date or raw.booked_date
    if is_object_mapping(raw):
        candidate = raw.get("value_date")
        if candidate is None:
            candidate = raw.get("booked_date")
        if isinstance(candidate, date):
            return candidate
        if isinstance(candidate, str):
            try:
                return date.fromisoformat(candidate.strip())
            except ValueError:
                return None
    return None


def default_cash_accounting_treatment_for(
    raw: object,
    *,
    authority: GovernedFactSource,
) -> IvaCashAccountingTreatment:
    """Return the ordinary cash-accounting token in force on ``raw``'s ledger date under ``authority``."""
    selected = require_explicit_authority(authority, subject="cash accounting default")
    effective_date = _raw_effective_date_from_input(raw)
    if effective_date is None:
        raise TransactionValidationError(
            "cash_accounting_treatment default requires the transaction's raw movement date",
        )
    with reading_dated_facts_below_support():
        return default_iva_cash_accounting_treatment(effective_date, authority=selected)


#: A UTC lifecycle instant. JSON text is parsed natively; the one check that
#: follows is the UTC rule, raised as a transaction error.
_TransactionInstant = Annotated[datetime, AfterValidator(pydantic_validation_boundary(require_aware_datetime))]


#: Every row instance that passed the whole-row rules, by identity, for as long as it lives.
_VALIDATED_ROWS: WeakValueDictionary[int, Transaction] = WeakValueDictionary()


class Transaction(BaseModel):
    """Immutable transaction wrapper that preserves raw provenance verbatim.

    Attributes:
        transaction_id: Lowercase 64-char SHA-256 derived deterministically
            from the wrapped raw record (and ``own_account_id`` when bound) by
            :func:`derive_transaction_id`. Re-validated on every parse except
            an authenticated stored-row read, whose id the store's binding
            already proves.
        raw: The verbatim
            :class:`domain.transactions.raw_transaction.RawTransaction`.
        own_account_id: The taxpayer's own bank account the movement belongs
            to, or ``None`` when the row is account-unassigned.
        direction: Closed :class:`TransactionDirection`.
        business_classification: Current :class:`BusinessClassification`
            decision; defaults to
            :attr:`BusinessClassification.NOT_YET_PROCESSED`.
        business_pct: Required when ``business_classification`` is
            :attr:`BusinessClassification.MIXED`; ``None`` otherwise.
        invoice_id: Optional invoice foreign key.
        category_id: Optional :class:`domain.categories.spending_category.SpendingCategory`
            foreign key.
        taxable_base: Optional IVA-exclusive base amount.
        iva_rate: Optional IVA rate expressed as a decimal fraction.
        iva_amount: Optional IVA amount on the row.
        irpf_category: Optional IRPF-specific category key.
        usage_ratio_id: Optional proportionality reference.
        prorrata_reference: Optional IVA prorrata substrate reference.
        art_104_tres_exclusion: Operator-declared LIVA art. 104.Tres
            denominator-exclusion tag. Set ONLY for the two judgment
            exclusions the ledger cannot infer -- foreign permanent
            establishment (1.º) and non-habitual inmobiliario/financiero
            operations (4.º); the transaction boundary rejects any
            auto-derived member (art. 7 no-sujeta, art. 9.1.d autoconsumo,
            bienes-inversión disposal, direct cuotas) since those are
            recognised from the category / register / structure. When set,
            the annual prorrata volume rollup excludes this operation from
            both terms of the art. 104.Dos ratio; the operation's own IVA
            cuota treatment is unaffected. ``None`` for every operation that
            is not an art. 104.Tres judgment exclusion.
        input_classification: Operator-declared LIVA art. 106 prorrata-especial
            per-input use classification (:class:`~domain.iva.prorrata.InputClassification`):
            ``EXCLUSIVELY_DEDUCTIBLE`` (regla 1.ª, deducted in full),
            ``EXCLUSIVELY_NON_DEDUCTIBLE`` (regla 2.ª, no deduction), or
            ``COMMON`` (regla 3.ª, deducted at the general percentage). Meaningful
            only for a purchase row in a bucket whose prorrata register regime is
            especial; the regime-aware aggregation routes the deducible cuota by
            this classification. ``None`` for rows that are not under especial or
            carry no per-input use declaration.
        arrendamiento_ref: Optional reference to the lease an income row belongs to;
            through the lease it reaches one property. Mutually exclusive with
            ``inmueble_ref``.
        inmueble_ref: Optional reference to the property an expense row belongs
            to. Mutually exclusive with ``arrendamiento_ref``.
        gasto_capital_inmobiliario: Registry-declared rental-expense concept
            (:class:`~core.gasto_capital_inmobiliario.GastoCapitalInmobiliario`)
            routing an expense row to a casilla of its property. Requires
            ``inmueble_ref``; ``None`` for every row that is not a rental expense.
        posicion_ref: Optional reference to the ``inversiones.posicion`` profile row
            a savings row belongs to. At most one of ``arrendamiento_ref``,
            ``inmueble_ref`` and ``posicion_ref`` is set.
        concepto_capital_mobiliario: Registry-declared capital-mobiliario concept
            (:class:`~core.concepto_capital_mobiliario.ConceptoCapitalMobiliario`)
            routing a savings row to its Modelo 100 detail record. Set exactly when
            ``posicion_ref`` is; whether the position's kind admits it is checked
            against the profile elsewhere.
        concepto_ingreso: Operator-declared income concept
            (:class:`~core.concepto_ingreso.ConceptoIngreso`) for base-inclusion purposes. RD
            439/2007 art. 110.1.c) fixes the agrarian pago fraccionado on the
            *volumen de ingresos ... excluidas las subvenciones de capital y las
            indemnizaciones*, and the distinction runs INSIDE subsidies -- a
            subvención corriente counts and a subvención de capital does not --
            so no amount, category or counterparty on the row can settle it.
            ``None`` means ordinary income and is INCLUDED, because an unmarked
            receipt is far more likely to be ordinary than exceptional and
            defaulting the other way would drop real income out of a declared
            volume.
        tipo_actividad: Operator-declared Modelo 036 tipo de actividad
            (:class:`~core.tipos_actividad.TipoActividad`) the row's activity income belongs to.
            Present so a return that splits casillas by activity can route each
            row to the right one -- Modelo 131 carries the estimación-objetiva
            volume in casilla 01 and the agrarian volume in casilla 08, and
            without this axis the same rows would feed both and double-count. It
            also selects the RIRPF art. 95 retención partition through the
            registry correspondence in
            :mod:`~domain.transactions.tipo_actividad_partitions`. ``None`` for a
            row whose activity is undeclared or that carries no activity income at
            all; an aggregation that needs the split must treat ``None`` as
            unknown rather than as any particular activity.
        prorrata_sector_id: Operator-declared LIVA arts. 9.1.c / 101 differentiated
            sector this input belongs to. References a ``sector_id`` declared in
            the bucket's prorrata register sector definitions; the sector-aware
            aggregation applies THAT sector's provisional percentage to the row's
            deducible cuota. ``None`` means common-use (usable across sectors),
            apportioned by the art. 104.Dos common percentage in a sectorized
            bucket; in a non-sectorized bucket ``None`` is the whole-entity
            default (today's behaviour), so an unsectored taxpayer is unaffected.
        purchase_invoice_evidence_id: Canonical purchase-invoice evidence
            reference attached to the row.
        attachment_ids: Supplementary attachment references.
        created_by: Actor that first created the manual row when known.
        source_command: Backend/CLI command source that created the row.
        created_event_id: Bucket event id for the create event when available.
        evidence_provenance: Actor/source lineage for attached evidence.
        edit_lineage: Durable edit chain for manual corrections.
        lifecycle_state: Current active/archive/stash/split state.
        lifecycle_lineage: Durable lifecycle transition chain.
        split_lineage: Optional :class:`SplitLineage` recording this row's
            role within an N-way split cohort. ``None`` for transactions
            that have never been split.
        notes: Free-text notes.
        import_fingerprint: Stable cross-format dedup fingerprint stamped
            at import time (see :func:`derive_import_fingerprint`) and
            carried verbatim through every later edit so re-imports of
            the same statement — or the same movements in a different
            file format — are recognised as already present. ``None``
            for hand-entered rows that never came from an import.
        classified_at: Timezone-aware timestamp of the active decision
            (``None`` when never classified).
        classified_by: Classifier source string for the active decision.
        classification_origin: Whose decision the active classification and
            tax figures are (:class:`~domain.transactions.classification_origin.ClassificationOrigin`).
            ``classified_by`` is stamped again by every write to a classified
            row, so it names the last writer's mechanism and not the party who
            decided; this field changes only when a write sets or changes the
            classification, its share or a tax figure. ``None`` on an
            unprocessed row and on a row stored before the origin was
            recorded, which
            :func:`~domain.transactions.classification_origin.resolved_classification_origin`
            reads from the stamp.
        classification_reason: Free-text reason for the active decision.
        classification_confidence: Optional confidence in ``[0, 1]`` for
            the active decision.
        classification_history: Tuple of historical
            :class:`ClassificationHistoryEntry` records, oldest first.
        iva_category: Explicit IVA category override.  When set the
            aggregation layer uses this value in place of the
            rate-kind-derived domestic category, enabling non-domestic
            categories (intra-community, export, non-subject) to be
            expressed without a synthetic rate.  ``None`` for
            transactions where the standard domestic rate derivation
            is sufficient.
        exemption_article: Optional Ley 37/1992 Art. 20 sub-article
            discriminator. Valid only when ``iva_category`` is
            the registry-declared domestic-exempt category; ``None`` preserves
            the broad exempt category with no sub-article distinction.
        counterparty_country: Where the counterparty is ESTABLISHED --
            an address fact, ISO 3166-1 alpha-2. It answers
            establishment-flavoured questions only and is barred from
            identification-keyed gates. ``None`` means establishment
            was not recorded, never that the party is established
            nowhere and above all never that it is outside the Union.

            Stored as the raw code rather than as a Member State enum,
            which is the whole point of the field: an enum closed over
            the Member States can say "established in Germany" and
            cannot say "established in the United States", so absence
            was the only representation a third country had. A gate
            reading that absence as third-country establishment was
            reading "not recorded" as "outside the Union" -- and on the
            issued side outside the Union is export treatment,
            zero-rated, so an unrecorded establishment silently
            exempted a supply. The code is handed to
            :func:`~domain.iva.establishment.territorial_scope_for_country`, which
            answers from the closed vocabulary and refuses a code that
            names no country, so ``XX`` establishes nothing rather than
            establishing an export.

            This mirrors :class:`~domain.invoices.models.Invoice`, which has
            always stored the country and derived the Member State.
            The two models disagreeing about how one fact is held is
            what let the ledger path lose a distinction the invoice
            path kept.
        counterparty_eu_member_state: The Member State the counterparty
            is established in, DERIVED from ``counterparty_country``
            and ``None`` for every country outside the Union. Not a
            stored fact: one establishment cannot be recorded twice
            without the two copies eventually disagreeing.
        counterparty_identification_state: Which Member State
            IVA-IDENTIFIES the counterparty, read from the prefix of
            the IVA number it trades under. A different fact from
            establishment and never derived from it: a Spanish-established
            acquirer can hold a German IVA number, and a German-established
            one can purchase under a Spanish NIF-IVA. This is the operative
            fact for the Ley 37/1992 art. 25 exemption, so the aggregation
            gate requires it non-ES when ``iva_category`` is
            the registry-declared intra-community-supply category.

            ``None`` means the identification was not established, never
            that the party is identified nowhere and above all never that
            it is identified in Spain -- a decision needing it refuses
            with a review item rather than falling back to the country.
        cash_accounting_treatment: Independent criterio-de-caja axis.
            It never replaces ``iva_category``: the operation remains
            domestic/export/intracom/etc. and this field only records
            whether the taxpayer's special regime or a supplier's
            special regime changes IVA timing.
        operation_date: The LIVA art. 75 devengo date -- when the
            operation legally occurred, as distinct from when the bank
            moved. Optional on every regime and REQUIRED whenever
            ``cash_accounting_treatment`` is not ``NONE``, so the
            aggregator never silently reuses a bank movement date as the
            legal devengo projection.

            Available to the general regime, not only to criterio de
            caja. Under art. 75 the cuota is devengada when the
            operation occurs regardless of collection, so for a
            general-regime row the operation date is the legally
            CONTROLLING one and the movement date is the proxy; the
            criterio-de-caja regime is the one where collection timing
            governs and this date is the informational counterpart.
            Restricting the field to cash accounting therefore withheld
            it from the only regime the law binds to it, leaving an
            invoice issued in one quarter and paid in another to declare
            its IVA in the quarter of payment.

            ``None`` means the row makes no distinction, and the
            movement date stands as the operation date -- correct
            whenever an operation is settled on the day it occurs, which
            is the ordinary case.
        accrual_date: The LIRPF art. 14 / RIRPF art. 7 date on which the
            row's income or expense accrues for Renta, exactly as the
            operator states it. It is never derived from the bank date,
            an invoice or ``operation_date``. It is distinct from
            ``operation_date``, the LIVA art. 75 IVA devengo, because the
            two can differ: an advance moves IVA at payment while the
            income accrues on delivery. It does not move any IVA period.
            ``None`` means the operator has stated no accrual date.
        cash_accounting_payment_evidence: Total or partial
            collection/payment events that settle affected base/cuota
            under LIVA arts. 163 terdecies / quinquiesdecies.
        fx_rate: ECB reference rate applied at import time to convert
            ``raw.amount`` from ``raw.currency`` to EUR.  The rate is
            expressed as a multiplier: ``raw.amount * fx_rate =
            value_in_eur``.  ``None`` when the native currency is EUR
            or when the rate was unavailable at import time.
        value_in_eur: Pre-converted EUR-equivalent of ``raw.amount``
            computed at import time as ``raw.amount * fx_rate``,
            rounded to two decimal places.  Aggregation layers use
            this field in place of ``raw.amount`` for non-EUR
            transactions, making casilla sums deterministic and
            independent of rate changes after the import date.
            ``None`` when the native currency is EUR or when no rate
            was available.
        source_jurisdiction: ISO 3166-1 alpha-2 uppercase code identifying
            the regulatory source jurisdiction of the income or expense
            (``"ES"`` for Spanish-source, foreign two-letter codes for
            foreign-source). Drives the IRNR scope filter (non-resident
            profiles only emit Spanish-source rows into AEAT bases) and
            the Art. 93 LIRPF Beckham filter (impatriado IRPF base
            excludes foreign-source rows). ``None`` records an explicitly
            unknown jurisdiction.
        created_at: UTC-aware timestamp stamped once at construction and
            carried verbatim through every later edit.
        modified_at: UTC-aware timestamp re-stamped on every mutating edit.
    """

    model_config = STRICT_FROZEN_CONFIG

    raw: RawTransaction
    own_account_id: OwnAccountId | None = None
    transaction_id: TransactionId = Field(default_factory=_derive_transaction_id_from_validated_data)
    cash_accounting_treatment: IvaCashAccountingTreatment = IvaCashAccountingTreatment("none")
    direction: TransactionDirection
    business_classification: BusinessClassification = BusinessClassification.NOT_YET_PROCESSED
    business_pct: Decimal | None = None
    invoice_id: str | None = None
    category_id: str | None = None
    taxable_base: Decimal | None = None
    iva_rate: Decimal | None = None
    iva_amount: Decimal | None = None
    recargo_amount: Decimal | None = None
    irpf_category: str | None = None
    usage_ratio_id: str | None = None
    prorrata_reference: str | None = None
    art_104_tres_exclusion: Art104TresExclusion | None = None
    input_classification: InputClassification | None = None
    tipo_actividad: TipoActividad | None = None
    concepto_ingreso: ConceptoIngreso | None = None
    arrendamiento_ref: str | None = None
    inmueble_ref: str | None = None
    gasto_capital_inmobiliario: GastoCapitalInmobiliario | None = None
    posicion_ref: str | None = None
    concepto_capital_mobiliario: ConceptoCapitalMobiliario | None = None
    prorrata_sector_id: str | None = Field(default=None, min_length=1, max_length=64)
    purchase_invoice_evidence_id: str | None = None
    attachment_ids: tuple[str, ...] = ()
    created_by: str | None = None
    source_command: str | None = None
    created_event_id: str | None = None
    evidence_provenance: tuple[TransactionEvidenceProvenanceEntry, ...] = ()
    edit_lineage: tuple[TransactionEditLineageEntry, ...] = ()
    lifecycle_state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE
    lifecycle_lineage: tuple[TransactionLifecycleLineageEntry, ...] = ()
    split_lineage: SplitLineage | None = None
    notes: str = ""
    import_fingerprint: str | None = None
    classified_at: _TransactionInstant | None = None
    classified_by: str = Field(default=CLASSIFIED_BY_AUTO, min_length=1)
    classification_origin: ClassificationOrigin | None = None
    classification_reason: str = ""
    classification_confidence: Decimal | None = None
    classification_history: tuple[ClassificationHistoryEntry, ...] = ()
    iva_category: IvaCategory | None = None
    deduction_fact_kind: IvaDeductionFactKind | None = None
    deduction_provenance: IvaDeductionClassificationProvenance | None = None
    investment_asset_id: str | None = None
    iva_vehicle_use: IvaVehicleUse | None = None
    regularized_year: FourDigitYear | None = None
    """The earlier ejercicio whose charge this movement regularises, as its category's body settled it.

    A RETA cuota regularised after the year ends (TRLGSS art. 308) is paid, or
    refunded, in a later year and is an expense of that later year; the year
    named here is its provenance and never moves the movement to it. ``None``
    is an ordinary charge.
    """
    rectifies_ledger_id: str | None = None
    exemption_article: IvaExemptionArticle | None = None
    counterparty_country: str | None = None
    counterparty_identification_state: EUMemberState | None = None
    operation_date: date | None = None
    accrual_date: date | None = None
    cash_accounting_payment_evidence: tuple[IvaCashAccountingPaymentEvidence, ...] = ()
    fx_rate: Decimal | None = None
    value_in_eur: Decimal | None = None
    # FX provenance: the rate source label (e.g.
    # "ecb_reference") and the effective rate date as an ISO-8601 string.
    # Optional; populated at import when a normalizer supplied them. Cannot
    # exist without an fx_rate (a rate provenance with no rate is
    # meaningless). Stored as a string (not date) to roundtrip cleanly through the
    # strict-frozen JSON persistence boundary.
    rate_source: str | None = None
    rate_date: str | None = None
    # The euro base and cuota a foreign-currency row declares for IVA, stated by
    # the person or derived from the stored rate (LIVA art. 79.Once). The
    # history holds every pair the row has carried, oldest first; while a pair
    # is current it is the last one there, and a pair a later write replaced or
    # left stale stays in it.
    eur_tax_substrate: EurTaxSubstrate | None = None
    eur_tax_substrate_history: tuple[EurTaxSubstrate, ...] = ()
    source_jurisdiction: str | None
    m210_income_classification: M210IncomeClassification | None = None
    # Operator-assigned free-text grouping label (e.g. "Proyecto Acme",
    # "Q1 viajes"). Orthogonal to category_id (the regulatory spending
    # category): it is a personal organisational axis for working at scale
    # over thousands of rows. ``None`` means ungrouped. Length-bounded so a
    # grouped display stays legible.
    group_label: str | None = Field(..., max_length=64)
    # Persistence-record lifecycle timestamps (ledger-interface-contract D6).
    # ``created_at`` is stamped once and carried verbatim through every later
    # edit; ``modified_at`` is re-stamped on every mutating edit
    # (update/classify/allocate/attach/archive/stash/restore/link/
    # split/merge). They make ``--sort-by created_at|modified_at`` honest for
    # hand-added rows, which otherwise carry no creation timestamp (only
    # imported rows have ``raw.provenance.ingested_at``). Both are UTC-aware.
    created_at: _TransactionInstant = Field(default_factory=now)
    modified_at: _TransactionInstant = Field(default_factory=now)

    @field_validator(
        "deduction_fact_kind",
        "counterparty_identification_state",
        "input_classification",
        "concepto_ingreso",
        "gasto_capital_inmobiliario",
        "concepto_capital_mobiliario",
        mode="before",
    )
    @classmethod
    @pydantic_validation_boundary
    def _project_registry_token(cls, value: object, info: ValidationInfo) -> object:
        """Project a registry token structurally, or against explicit ``authority`` when supplied."""
        return _project_registry_token_field(value, info)

    @field_validator("iva_rate")
    @classmethod
    @pydantic_validation_boundary
    def _iva_rate_is_a_fraction_not_a_percentage(
        cls, value: Decimal | None, info: core_schema.ValidationInfo
    ) -> Decimal | None:
        """Refuse an IVA rate supplied as a percentage, with the words the backend serves.

        A row read back from the secure store is not refused: it may predate the refusal.
        """
        if _skips_admission_check(info, _IVA_RATE_FRACTION_CHECK):
            return value
        return validate_iva_rate_is_fraction(value)

    @field_validator(
        "invoice_id",
        "category_id",
        "irpf_category",
        "usage_ratio_id",
        "prorrata_reference",
        "purchase_invoice_evidence_id",
        "created_by",
        "source_command",
        "created_event_id",
        "arrendamiento_ref",
        "inmueble_ref",
        "posicion_ref",
    )
    @classmethod
    @pydantic_validation_boundary
    def _validate_optional_ids(cls, value: str | None) -> str | None:
        """Trim optional foreign keys while rejecting blank strings."""
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise TransactionValidationError("foreign-key identifiers must not be blank")
        return trimmed

    @field_validator("attachment_ids")
    @classmethod
    @pydantic_validation_boundary
    def _validate_identifier_tuple(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Trim and freeze attachment identifiers."""
        return normalize_identifier_tuple(value)

    @field_validator("taxable_base", "iva_rate", "iva_amount", "recargo_amount")
    @classmethod
    @pydantic_validation_boundary
    def _validate_tax_amounts(cls, value: Decimal | None, info: core_schema.ValidationInfo) -> Decimal | None:
        """Reject negative tax substrate values."""
        return validate_non_negative_decimal(value, field_name=info.field_name or "")

    @field_validator("notes", "classification_reason")
    @classmethod
    @pydantic_validation_boundary
    def _normalize_text(cls, value: str) -> str:
        """Trim free-text fields while allowing the empty string."""
        return value.strip()

    @field_validator("classified_by")
    @classmethod
    @pydantic_validation_boundary
    def _validate_classified_by(cls, value: str) -> str:
        """Restrict ``classified_by`` to the approved shapes."""
        return validate_classified_by_shape(value)

    @field_validator("classification_confidence")
    @classmethod
    @pydantic_validation_boundary
    def _validate_classification_confidence(cls, value: Decimal | None) -> Decimal | None:
        """Restrict classification_confidence to the inclusive 0..1 range when not None."""
        return validate_confidence_range(value)

    @field_validator("fx_rate", "value_in_eur")
    @classmethod
    @pydantic_validation_boundary
    def _validate_fx_fields(cls, value: Decimal | None, info: core_schema.ValidationInfo) -> Decimal | None:
        """Reject negative FX rate or converted amounts."""
        return validate_non_negative_decimal(value, field_name=info.field_name or "")

    @field_validator("source_jurisdiction")
    @classmethod
    @pydantic_validation_boundary
    def validate_source_jurisdiction(cls, value: str | None) -> str | None:
        """Restrict source_jurisdiction to an ISO 3166-1 alpha-2 uppercase code.

        Carries the regulatory-source axis (Spanish-source vs foreign-source)
        through every ledger boundary. Required for IRNR scope enforcement and
        for the Art. 93 LIRPF impatriado base filter; ``None`` means the
        current record explicitly declares the jurisdiction unknown.

        The shape policy is owned by
        :func:`~core.parsing.codes.normalise_iso_3166_alpha2_jurisdiction`, shared
        with the application-layer ledger command and payload models, so the
        two boundaries cannot drift apart on which tokens they accept. Only
        the domain error type is re-raised here.
        """
        try:
            return normalise_iso_3166_alpha2_jurisdiction(value)
        except CoreValidationError as exc:
            raise TransactionValidationError(str(exc)) from exc

    @field_validator("counterparty_country")
    @classmethod
    @pydantic_validation_boundary
    def _validate_counterparty_country(cls, value: str | None) -> str | None:
        """Restrict counterparty_country to an ISO 3166-1 alpha-2 uppercase code.

        Shape only, and deliberately not membership. Whether a code names a
        country this codebase can place is a separate question with a separate
        authority -- :func:`~domain.iva.establishment.territorial_scope_for_country` and
        :func:`~domain.iva.establishment.stated_country_code_status` -- and asking it here
        would refuse a real jurisdiction the bundled vocabulary has simply not
        catalogued yet. Those exist at any given moment -- the vocabulary is a
        bounded subset that grows -- so a membership check at construction would
        make a true establishment unrecordable, while a shape check records it
        and lets the gate report the catalogue gap. Naming whichever country
        happens to be outside today would date this paragraph the moment that
        row is written, which is the same coupling the specimen helpers exist to
        remove.

        The shape policy is the same
        :func:`~core.parsing.codes.normalise_iso_3166_alpha2_jurisdiction` that owns
        ``source_jurisdiction`` above, so one model does not accept two
        different spellings of a country code.
        """
        try:
            return normalise_iso_3166_alpha2_jurisdiction(value)
        except CoreValidationError as exc:
            raise TransactionValidationError(str(exc)) from exc

    def counterparty_eu_member_state_for(self, authority: GovernedFactSource) -> EUMemberState | None:
        """Return the Member State the counterparty is established in under ``authority``, or ``None``."""
        selected = require_explicit_authority(authority, subject="EU member-state catalogue")
        if self.counterparty_country is None:
            return None
        catalogue = resolve_eu_member_state_catalogue(
            effective_date=transaction_operation_date(self),
            authority=selected,
        )
        try:
            return catalogue.require(self.counterparty_country)
        except RegistryValidationError:
            return None

    @property
    def counterparty_eu_member_state(self) -> EUMemberState | None:
        """Return the Member State the counterparty is established in, or ``None``.

        Derived from :attr:`counterparty_country` rather than stored beside it,
        matching :class:`~domain.invoices.models.Invoice`. Two stored copies of one
        establishment fact can disagree, and the disagreement is silent.

        ``None`` covers three different situations and deliberately does not
        distinguish them, because a Member State accessor is the wrong place to:
        no country was recorded, the country is outside the Union, or the code
        names no country at all. A caller that must tell those apart asks
        :func:`~domain.iva.establishment.territorial_scope_for_country` for the territory and
        :func:`~domain.iva.establishment.stated_country_code_status` for why nothing resolved.
        Reading this ``None`` as "outside the Union" is exactly the inference
        that let an unrecorded establishment zero-rate a supply.
        """
        if self.counterparty_country is None:
            return None
        selected = require_governed_fact_authority(None, subject="EU member-state catalogue")
        return self.counterparty_eu_member_state_for(selected)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_whole_row_rules(self, info: ValidationInfo) -> Self:
        """Run every structural whole-row admission rule, in order, behind one boundary.

        An authenticated stored row skips only the structural admission checks
        its validation context names; governed-fact rules execute separately via
        :meth:`validate_governed_facts`.
        """
        if not _skips_admission_check(info, _DERIVED_TRANSACTION_ID_CHECK):
            self._enforce_derived_transaction_id()
        self._enforce_business_pct()
        if not _skips_admission_check(info, _FIGURES_WITHOUT_BUSINESS_CHECK):
            self._enforce_figures_without_business()
        self._enforce_fx_coupling()
        self._enforce_eur_tax_substrate()
        self._enforce_ledger_links()
        return self

    def _validate_governed_tokens(self, *, authority: GovernedFactSource) -> dict[str, object]:
        """Validate already-constructed dated registry tokens against ``authority``."""
        effective_date = self.raw.value_date or self.raw.booked_date
        updates: dict[str, object] = {}
        try:
            if self.concepto_ingreso is not None:
                resolved = require_concepto_ingreso(
                    self.concepto_ingreso,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved != self.concepto_ingreso:
                    updates["concepto_ingreso"] = resolved
            if self.deduction_fact_kind is not None:
                resolved_deduction = require_iva_deduction_fact_kind(
                    self.deduction_fact_kind,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved_deduction != self.deduction_fact_kind:
                    updates["deduction_fact_kind"] = resolved_deduction
            if self.input_classification is not None:
                resolved_input = require_input_classification(
                    self.input_classification,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved_input != self.input_classification:
                    updates["input_classification"] = resolved_input
            if self.gasto_capital_inmobiliario is not None:
                resolved_gasto = require_gasto_capital_inmobiliario(
                    self.gasto_capital_inmobiliario,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved_gasto != self.gasto_capital_inmobiliario:
                    updates["gasto_capital_inmobiliario"] = resolved_gasto
            if self.concepto_capital_mobiliario is not None:
                resolved_cap = require_concepto_capital_mobiliario(
                    self.concepto_capital_mobiliario,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved_cap != self.concepto_capital_mobiliario:
                    updates["concepto_capital_mobiliario"] = resolved_cap
            if self.counterparty_identification_state is not None:
                resolved_state = require_eu_member_state(
                    self.counterparty_identification_state,
                    effective_date=effective_date,
                    authority=authority,
                )
                if resolved_state != self.counterparty_identification_state:
                    updates["counterparty_identification_state"] = resolved_state
        except RegistryValidationError as exc:
            raise TransactionValidationError(str(exc)) from exc
        return updates

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate this transaction and any nested classification against ``authority``."""
        selected = require_explicit_authority(authority, subject="Transaction")
        updates = self._validate_governed_tokens(authority=selected)
        if self.m210_income_classification is not None:
            validated_m210 = self.m210_income_classification.validate_governed_facts(selected)
            if validated_m210 is not self.m210_income_classification:
                updates["m210_income_classification"] = validated_m210
        current = self.model_copy(update=updates) if updates else self
        current._enforce_exemption_article_category_governed(authority=selected)
        current._enforce_art_104_tres_exclusion_is_operator_declared_governed(authority=selected)
        current._enforce_cash_accounting_axis_governed(authority=selected)
        current._enforce_gross_equals_base_plus_iva_plus_recargo_governed(authority=selected)
        _VALIDATED_ROWS[id(current)] = current
        return current

    def _enforce_derived_transaction_id(self) -> Self:
        """Validate ``transaction_id`` against the already-validated raw record.

        An authenticated stored row skips the re-hash: its id is the object key
        the store's AEAD binding authenticates.
        """
        if self.transaction_id != derive_transaction_id(self.raw, own_account_id=self.own_account_id):
            raise TransactionValidationError("transaction_id must match the stable hash derived from raw")
        return self

    def _enforce_business_pct(self) -> Self:
        """Enforce the classification/business percentage coupling."""
        validate_business_pct_coupling(self.business_classification, self.business_pct)
        return self

    def _enforce_figures_without_business(self) -> Self:
        """Refuse business figures on a row decided to have no business component."""
        require_no_figures_without_business(self)
        return self

    def _enforce_exemption_article_category_governed(self, *, authority: GovernedFactSource) -> Self:
        """Keep the Art. 20 discriminator coupled to domestic exempt IVA rows."""
        if self.exemption_article is None:
            return self
        effective_date = self.operation_date or self.raw.value_date or self.raw.booked_date
        require_iva_exemption_article(self.exemption_article, effective_date=effective_date, authority=authority)
        if self.iva_category != require_iva_category(
            "domestic_exempt", effective_date=effective_date, authority=authority
        ):
            actual = self.iva_category.value if self.iva_category is not None else None
            raise TransactionValidationError(
                f"exemption_article is only valid when iva_category is DOMESTIC_EXEMPT; got iva_category {actual!r}",
            )
        return self

    def _enforce_art_104_tres_exclusion_is_operator_declared_governed(
        self,
        *,
        authority: GovernedFactSource,
    ) -> Self:
        """Reject registry-declared auto-derived exclusions as transaction tags."""
        if self.art_104_tres_exclusion is None:
            return self
        try:
            catalogue = resolve_art104_tres_exclusion_catalogue(authority=authority)
            exclusion = catalogue.require(self.art_104_tres_exclusion)
        except RegistryValidationError as exc:
            raise TransactionValidationError(
                "art_104_tres_exclusion must be declared by the facts registry",
            ) from exc
        if exclusion not in catalogue.operator_declared:
            accepted = ", ".join(sorted(str(member) for member in catalogue.operator_declared))
            raise TransactionValidationError(
                "art_104_tres_exclusion is operator-declared only for registry-declared judgment exclusions "
                f"({accepted}); {str(exclusion)!r} is auto-derived and must not be tagged on a transaction",
            )
        return self

    def _enforce_cash_accounting_axis_governed(self, *, authority: GovernedFactSource) -> Self:
        """Keep cash-accounting timing evidence independent and complete."""
        with reading_dated_facts_below_support():
            validate_cash_accounting_axis(
                treatment=self.cash_accounting_treatment,
                operation_date=self.operation_date,
                effective_date=transaction_operation_date(self),
                payment_evidence=self.cash_accounting_payment_evidence,
                taxable_base=self.taxable_base,
                iva_amount=self.iva_amount,
                recargo_amount=self.recargo_amount,
                direction=self.direction,
                authority=authority,
            )
        return self

    def _enforce_ledger_links(self) -> Self:
        """Keep the ledger link single and each concept attached to its subject."""
        validate_ledger_links(
            arrendamiento_ref=self.arrendamiento_ref,
            inmueble_ref=self.inmueble_ref,
            gasto_capital_inmobiliario=self.gasto_capital_inmobiliario,
            posicion_ref=self.posicion_ref,
            concepto_capital_mobiliario=self.concepto_capital_mobiliario,
        )
        return self

    def _enforce_fx_coupling(self) -> Self:
        """Enforce that fx_rate and value_in_eur are both set or both absent.

        A non-EUR transaction may carry neither (rate unavailable at import)
        but must never carry only one of the pair, which would signal a
        partially-applied conversion.  EUR-native transactions must have
        both fields absent.
        """
        fx_set = self.fx_rate is not None
        eur_set = self.value_in_eur is not None
        if fx_set != eur_set:
            raise TransactionValidationError("fx_rate and value_in_eur must both be set or both be absent")
        if self.raw.currency == DEFAULT_CURRENCY and (fx_set or eur_set):
            raise TransactionValidationError("fx_rate and value_in_eur must be absent for EUR-native transactions")
        if (self.rate_source is not None or self.rate_date is not None) and not fx_set:
            raise TransactionValidationError("rate_source/rate_date require an fx_rate (rate provenance needs a rate)")
        return self

    def _enforce_eur_tax_substrate(self) -> Self:
        """Hold euro figures only on a foreign-currency row, and keep the current pair in the history."""
        if self.eur_tax_substrate is None:
            return self
        if self.raw.currency == DEFAULT_CURRENCY:
            raise TransactionValidationError("euro figures are declared only on a foreign-currency row")
        if not self.eur_tax_substrate_history or self.eur_tax_substrate_history[-1] != self.eur_tax_substrate:
            raise TransactionValidationError("the current euro figures must be the last entry of their history")
        return self

    def _enforce_gross_equals_base_plus_iva_plus_recargo_governed(self, *, authority: GovernedFactSource) -> Self:
        """Enforce ``gross == taxable_base + iva_amount + recargo_amount`` to the cent."""
        if self.taxable_base is None or self.iva_amount is None:
            return self
        validate_gross_reconstitution(
            raw_amount=self.raw.amount,
            taxable_base=self.taxable_base,
            iva_amount=self.iva_amount,
            recargo_amount=self.recargo_amount,
            iva_category=self.iva_category,
            direction=self.direction,
            category_id=self.category_id,
            irpf_category=self.irpf_category,
            effective_date=retencion_effective_date(
                value_date=self.raw.value_date,
                booked_date=self.raw.booked_date,
            ),
            authority=authority,
        )
        return self


class BucketTransactionRef(BaseModel):
    """A transaction identifier qualified by its owning profile bucket."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    transaction_id: TransactionId

    @field_validator("bucket_id", "transaction_id")
    @classmethod
    @pydantic_validation_boundary
    def _trim_non_blank(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise TransactionValidationError("bucket transaction reference fields must not be blank")
        return trimmed


def _json_catalogue_member(
    value: object,
    *,
    authority: GovernedFactSource | None = None,
) -> Transaction:
    """Validate one catalogue member decoded from JSON text as that text."""
    if authority is not None:
        return load_transaction_json(json.dumps(value), authority=authority)
    return Transaction.model_validate_json(json.dumps(value))


def _mapping_catalogue_input(
    data: Mapping[object, object],
    *,
    json_mode: bool,
    authority: GovernedFactSource | None = None,
) -> dict[str, object]:
    payload = string_keyed_mapping(data)
    wrapped = "transactions" in payload
    members = payload["transactions"] if wrapped else payload
    if is_object_mapping(members):
        members = {
            key: _catalogue_transaction(value, json_mode=json_mode, authority=authority)
            for key, value in string_keyed_mapping(members).items()
        }
    return {**payload, "transactions": members} if wrapped else {"transactions": members}


def _catalogue_transaction(
    item: object,
    *,
    json_mode: bool,
    authority: GovernedFactSource | None = None,
) -> Transaction:
    if isinstance(item, Transaction):
        if authority is None:
            return item
        return item if _VALIDATED_ROWS.get(id(item)) is item else validate_transaction(item, authority=authority)
    if json_mode:
        return _json_catalogue_member(item, authority=authority)
    if authority is not None:
        return load_transaction(item, authority=authority)
    return Transaction.model_validate(item)


def _iterable_catalogue_input(
    data: object,
    *,
    json_mode: bool,
    authority: GovernedFactSource | None = None,
) -> dict[str, object]:
    transactions: dict[str, Transaction] = {}
    for item in OBJECT_TUPLE_ADAPTER.validate_python(data):
        transaction = _catalogue_transaction(item, json_mode=json_mode, authority=authority)
        if transaction.transaction_id in transactions:
            raise TransactionValidationError(f"duplicate transaction_id: {transaction.transaction_id}")
        transactions[transaction.transaction_id] = transaction
    return {"transactions": transactions}


def _is_catalogue_iterable(data: object) -> bool:
    """Recognize iterable inputs before the adapter establishes their element types."""
    return isinstance(data, Iterable) and not isinstance(data, str | bytes)


class TransactionCatalogue(BaseModel):
    """Immutable catalogue keyed by ``transaction_id``.

    ``transactions`` is a frozen :class:`types.MappingProxyType` from stable
    transaction id to :class:`Transaction`, built via :meth:`from_transactions`
    or by passing a mapping / iterable to ``model_validate``.
    """

    model_config = STRICT_FROZEN_CONFIG

    # Every member is a validated Transaction before the field sees it: the
    # input coercion validates each payload, and an instance passed in already
    # passed its own validation. Pydantic re-runs a model's after-validators on
    # an instance handed to a model-typed field, which re-ran every row's
    # registry rules each time rows were gathered into a catalogue.
    transactions: Mapping[str, SkipValidation[Transaction]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_catalogue_input(cls, data: object, info: ValidationInfo) -> object:
        """Accept either a bare mapping or an iterable of transactions.

        Reshaping the input hands the members to Python-mode validation, so a
        member decoded from JSON text is validated from that text here, with
        the same native coercion a stored row receives.
        """
        if isinstance(data, cls):
            return data
        authority = authority_from_context(info.context)
        if is_object_mapping(data):
            return _mapping_catalogue_input(data, json_mode=info.mode == "json", authority=authority)
        if _is_catalogue_iterable(data):
            return _iterable_catalogue_input(data, json_mode=info.mode == "json", authority=authority)
        return data

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_mapping_keys(self) -> Self:
        """Ensure every member is a transaction filed under its own ID."""
        for key, transaction in self.transactions.items():
            if not isinstance(transaction, Transaction):
                raise TransactionValidationError(f"catalogue member {key!r} is not a transaction")
            if key != transaction.transaction_id:
                raise TransactionValidationError(
                    f"catalogue key {key!r} does not match transaction_id {transaction.transaction_id!r}",
                )
        return self

    @field_validator("transactions")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_transactions(cls, value: Mapping[str, Transaction]) -> Mapping[str, Transaction]:
        """Freeze the catalogue mapping to preserve immutability."""
        return MappingProxyType(dict(value))

    @field_serializer("transactions")
    def _serialize_transactions(self, value: Mapping[str, Transaction]) -> dict[str, Transaction]:
        """Serialize the immutable mapping back to a JSON object."""
        return dict(value)

    @classmethod
    def from_transactions(
        cls,
        transactions: Iterable[Transaction | Mapping[str, object]],
        *,
        authority: GovernedFactSource | None = None,
    ) -> Self:
        """Build a catalogue from an iterable of transactions.

        Args:
            transactions: Transactions or transaction payloads to load.
            authority: Optional explicit governed-fact source.

        Returns:
            A validated immutable transaction catalogue.
        """
        if authority is not None:
            selected = require_explicit_authority(authority, subject="TransactionCatalogue.from_transactions")
            catalogue = cls.model_validate(tuple(transactions), context=authority_context(selected))
            return validate_governed_model(catalogue, authority=selected, recursive=False)
        return cls.model_validate(tuple(transactions))

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate every catalogue transaction against ``authority``."""
        selected = require_explicit_authority(authority, subject="TransactionCatalogue")
        validated = {
            key: (
                transaction
                if _VALIDATED_ROWS.get(id(transaction)) is transaction
                else validate_transaction(transaction, authority=selected)
            )
            for key, transaction in self.transactions.items()
        }
        if all(validated[key] is transaction for key, transaction in self.transactions.items()):
            return self
        return self.model_copy(update={"transactions": MappingProxyType(validated)})

    @override
    def __iter__(self) -> Iterator[Transaction]:  # pyright: ignore[reportIncompatibleMethodOverride]  # ty: ignore[incompatible-method-override]  # pyrefly: ignore[bad-override]  # reason: intentional Pydantic catalogue iteration adapter; the established public API yields Transaction records, not BaseModel field-value tuples
        """Iterate over catalogue transactions."""
        return iter(self.transactions.values())

    def __len__(self) -> int:
        """Return the number of transactions in the catalogue."""
        return len(self.transactions)

    def __contains__(self, transaction_id: object) -> bool:
        """Return whether the catalogue contains ``transaction_id``."""
        if isinstance(transaction_id, Transaction):
            return transaction_id.transaction_id in self.transactions
        if isinstance(transaction_id, str):
            return transaction_id in self.transactions
        return False

    def get(self, transaction_id: str) -> Transaction | None:
        """Fetch one transaction by ID if present.

        Args:
            transaction_id: Stable transaction identifier.

        Returns:
            The matching :class:`Transaction`, or ``None`` when absent.
        """
        return self.transactions.get(transaction_id)

    def values(self) -> Iterator[Transaction]:
        """Iterate over catalogue :class:`Transaction` records."""
        return iter(self.transactions.values())


def _fill_governed_defaults_for_mapping(data: object, *, authority: GovernedFactSource) -> object:
    """Populate omitted governed defaults on mapping inputs before structural validation."""
    if not is_object_mapping(data):
        return data
    payload = dict(string_keyed_mapping(data))
    if "cash_accounting_treatment" not in payload and "raw" in payload:
        payload["cash_accounting_treatment"] = default_cash_accounting_treatment_for(
            payload["raw"],
            authority=authority,
        )
    m210_raw = payload.get("m210_income_classification")
    if is_object_mapping(m210_raw):
        m210_map = dict(string_keyed_mapping(m210_raw))
        if "payer_mode" not in m210_map:
            m210_map["payer_mode"] = default_m210_payer_mode(authority=authority)
            payload["m210_income_classification"] = m210_map
    return payload


def create_transaction(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> Transaction:
    """Construct and govern-validate one :class:`Transaction` against ``authority``."""
    return load_transaction(fields, authority=authority)


def load_transaction(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Transaction:
    """Hydrate and govern-validate one :class:`Transaction` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_transaction")
    prepared = _fill_governed_defaults_for_mapping(data, authority=selected)
    transaction = Transaction.model_validate(
        prepared,
        strict=strict,
        context=authority_context(selected),
    )
    return validate_transaction(transaction, authority=selected)


def load_transaction_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Transaction:
    """Hydrate one JSON-encoded :class:`Transaction` and govern-validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_transaction_json")
    transaction = Transaction.model_validate_json(
        payload,
        strict=strict,
        context=authority_context(selected),
    )
    return validate_transaction(transaction, authority=selected)


def validate_transaction(
    transaction: Transaction,
    *,
    authority: GovernedFactSource,
) -> Transaction:
    """Govern-validate one :class:`Transaction` against ``authority``."""
    selected = require_explicit_authority(authority, subject="validate_transaction")
    return validate_governed_model(transaction, authority=selected)


def create_transaction_catalogue(
    *,
    authority: GovernedFactSource,
    transactions: object = (),
) -> TransactionCatalogue:
    """Construct and govern-validate one :class:`TransactionCatalogue` against ``authority``."""
    return load_transaction_catalogue(transactions, authority=authority)


def load_transaction_catalogue(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TransactionCatalogue:
    """Hydrate and govern-validate one :class:`TransactionCatalogue` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_transaction_catalogue")
    catalogue = TransactionCatalogue.model_validate(
        data,
        strict=strict,
        context=authority_context(selected),
    )
    return validate_transaction_catalogue(catalogue, authority=selected)


def load_transaction_catalogue_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TransactionCatalogue:
    """Hydrate one JSON-encoded :class:`TransactionCatalogue` and govern-validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_transaction_catalogue_json")
    catalogue = TransactionCatalogue.model_validate_json(
        payload,
        strict=strict,
        context=authority_context(selected),
    )
    return validate_transaction_catalogue(catalogue, authority=selected)


def validate_transaction_catalogue(
    catalogue: TransactionCatalogue,
    *,
    authority: GovernedFactSource,
) -> TransactionCatalogue:
    """Govern-validate one :class:`TransactionCatalogue` against ``authority``."""
    selected = require_explicit_authority(authority, subject="validate_transaction_catalogue")
    return validate_governed_model(catalogue, authority=selected, recursive=False)
