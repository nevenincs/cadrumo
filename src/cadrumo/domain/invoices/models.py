"""Strict immutable models for the invoice catalogue.

Defines the line and invoice records used by
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
Every model is strict, frozen, and forbids
extra fields; identity-bearing fields on :class:`Invoice` are
canonicalised in a ``model_validator`` and the stable
:attr:`Invoice.invoice_id` is derived via :func:`derive_invoice_id`.
Counterparty identity validation is delegated to
:mod:`cadrumo.domain.invoices.validators`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, Self, final, override
from weakref import WeakValueDictionary

from pydantic import (
    BaseModel,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from ...core.aggregation import IntracomOperationType, TravelAgencyMediationType
from ...core.country_code import CountryCodeAlpha2
from ...core.decimal.coercion import coerce_decimal
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.hashing import content_hash_hex
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.utc import UtcInstant, parse_iso_datetime
from ...core.type_adapters import OBJECT_TUPLE_ADAPTER, STR_KEYED_MAPPING_ADAPTER
from ...core.type_guards import is_object_mapping
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ..calculations.registry.eu_member_state_goods_only import resolve_goods_only_identification
from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ..calculations.registry.governed_fact_boundary import (
    GovernedValidationMemo,
    authority_context,
    authority_from_context,
    fill_governed_defaults,
    require_explicit_authority,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.invoice_legal_classification import (
    InvoiceLegalClassificationCatalogue,
    resolve_invoice_legal_classification_catalogue,
)
from ..calculations.registry.iva_category_catalogue import (
    registry_category_projection,
    require_iva_category,
    resolve_iva_category_catalogue,
)
from ..calculations.registry.iva_rate_kind_catalogue import require_iva_rate_kind
from ..calculations.registry.rectification_windows import resolve_rectification_period_windows
from ..calculations.registry.schema_base import DateAxis
from ..currency.service import eur_at_rate
from ..identifiers import canonical_decimal_string
from ..iva.classification import TransactionKind, resolve_transaction_kind_catalogue
from ..iva.errors import IvaRateNotFoundError, IvaValidationError
from ..iva.oss import OssIossRegime, resolve_oss_ioss_regime_catalogue
from ..iva.schema import EUMemberState, InvoiceKind, IvaCategory, IvaRateKind, spanish_eu_member_state
from ..transactions.raw_transaction import RawProvenance, SourceFormat
from . import normalization
from .business_premises import (
    BusinessPremisesLease,
    normalise_legacy_business_premises_lease,
    normalise_legacy_business_premises_lease_structural,
)
from .enums import (
    INVOICE_LEGAL_CLASSIFICATION_FACTS,
    IVA_RATE_SLOT_FACTS,
    InvoiceClass,
    InvoiceLegalMention,
    InvoiceOperationDateRole,
    IssuerIncreaseElection,
    IssuerMinoracionElection,
    IvaRate,
    PaymentStatus,
    RectificationCause,
    RectificationDirection,
    RectificationFact,
    RectificationMethod,
    advance_payment_received_role,
    default_invoice_class,
    invoice_class_rectificativa,
    invoice_class_simplificada,
    iva_rate_kind,
    iva_rate_percentage,
    iva_rate_slot_is_published,
    resolve_iva_rate_token,
)
from .errors import InvoiceValidationError
from .figures import (
    figure_refusal,
    invoice_total_findings,
    line_amount_finding,
    line_iva_finding,
    line_subtotal_finding,
    nonnumeric_invoice_findings,
    quantity_finding,
    raise_first_figure_finding,
    rate_refusal_finding,
    rate_refusal_is_coverage_gap,
    recargo_ceiling_finding,
    recargo_sign_finding,
    retention_findings,
    suplido_finding,
    total_sign_finding,
)
from .payload_normalisation import (
    normalise_invoice_enum_fields,
    normalise_invoice_enum_fields_structural,
    normalise_invoice_string_fields,
    validate_invoice_enum_fields,
)
from .rectification_period import (
    issuer_minoracion_regularisation_period_outside_window,
    recipient_increase_period_outside_window,
)
from .rule_findings import (
    CounterpartyTaxIdOperation,
    InvoiceRuleFinding,
    InvoiceRuleFindingCode,
    RectificationElectionState,
    advance_payment_collection_finding,
    invoice_class_rule_findings,
    invoice_rule_refusal,
    lease_kind_finding,
    operation_date_role_finding,
    raise_first_rule_finding,
    rectification_election_rule_findings,
    rectification_fact_rule_findings,
)
from .validation_pass import answer_once, answer_once_per_edition, invoice_validation_pass

if TYPE_CHECKING:
    pass
from ...core.parsing.codes import IsoCurrencyCode
from ...core.time.clock import today_madrid
from .validators import (
    is_eu_member_state_code,
)

SIMPLIFICADA_MANDATORY_TAX_ID_FACT_ID = "invoice-simplificada-counterparty-tax-id-applicability"

#: The governed fact :func:`~cadrumo.domain.calculations.registry.iva_category_catalogue.require_iva_category`
#: resolves, the only way it reads its date.
IVA_CATEGORY_FACTS: tuple[str, ...] = ("iva-category-component-catalogue",)

#: The governed facts the simplified-invoice tax-ID applicability resolves: its
#: own catalogue and the IVA categories it names.
SIMPLIFICADA_TAX_ID_FACTS: tuple[str, ...] = (SIMPLIFICADA_MANDATORY_TAX_ID_FACT_ID, *IVA_CATEGORY_FACTS)


#: The governed facts the three rectification period windows resolve.
RECTIFICATION_WINDOW_FACTS: tuple[str, ...] = (
    "liva-art-114-dos-deduction-rectification-window-years",
    "liva-art-114-dos-non-art-80-deduction-rectification-window-years",
    "liva-art-89-cinco-minoracion-regularisation-window-years",
)


@final
class _AuthenticatedStoredRead:
    """Validation context naming an invoice the secure store has just authenticated.

    Only :class:`~cadrumo.domain.invoices.catalogue.StoredInvoiceCatalogue`, built by
    :func:`~cadrumo.domain.invoices.catalogue.decode_authenticated_invoice_catalogue`, passes it. Under it the
    stored ``invoice_id`` is not re-derived from the identity fields: the
    store's authentication binds the whole catalogue to its namespace, key and
    schema version, so the id is the one derived when this profile admitted
    the invoice. Every other check, dated registry rules and totals included,
    runs unchanged. It is a private instance compared by identity, so no
    caller outside this module can name it, and pydantic hands a context only
    to the validators of the one call it was passed to: a nested
    ``model_validate`` inside a validator, and every write, import, edit and
    intake construction, derive and check the id as before.
    """

    __slots__ = ()


AUTHENTICATED_STORED_READ: Final = _AuthenticatedStoredRead()


_AUTHENTICATED_STORED_READ_KEY: Final[str] = "_invoice_authenticated_stored_read"
_VALIDATION_MEMO_KEY: Final[str] = "_invoice_validation_memo"


def invoice_validation_context(memo: GovernedValidationMemo) -> dict[str, object]:
    """Return the validation context entry through which an invoice's own validators answer from ``memo``."""
    return {_VALIDATION_MEMO_KEY: memo}


def _memo_from_context(context: object) -> GovernedValidationMemo | None:
    if is_object_mapping(context):
        memo = context.get(_VALIDATION_MEMO_KEY)
        if isinstance(memo, GovernedValidationMemo):
            return memo
    return None


def _reads_authenticated_record(info: ValidationInfo) -> bool:
    """Return whether this validation decodes a record the store authenticated."""
    if info.context is AUTHENTICATED_STORED_READ:
        return True
    if is_object_mapping(info.context):
        return info.context.get(_AUTHENTICATED_STORED_READ_KEY) is AUTHENTICATED_STORED_READ
    return False


def simplificada_mandatory_tax_id_categories(
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> frozenset[IvaCategory]:
    """Resolve the dated simplified-invoice applicability catalogue."""
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id=SIMPLIFICADA_MANDATORY_TAX_ID_FACT_ID,
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=effective_date,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise RegistryValidationError("invoice applicability must resolve as a mapping fact")
    entries = {str(entry.key): str(entry.value) for entry in resolved.payload.entries}
    try:
        encoded = entries["mandatory_tax_id_categories"]
    except KeyError as exc:
        raise RegistryValidationError("invoice applicability is missing mandatory_tax_id_categories") from exc
    try:
        return frozenset(
            require_iva_category(token.strip(), effective_date=effective_date, authority=authority)
            for token in encoded.split(",")
            if token.strip()
        )
    except ValueError as exc:
        raise RegistryValidationError("invoice applicability contains an unknown IVA category") from exc


class _ClassRuleVocabulary(NamedTuple):
    """The registry tokens the invoice-class rules compare an invoice against."""

    rectificativa: InvoiceClass
    simplificada: InvoiceClass
    intra_community_supply: IvaCategory
    mandating_tax_id: frozenset[IvaCategory]


_CLASS_RULE_FACTS: Final = tuple(dict.fromkeys((*IVA_CATEGORY_FACTS, *SIMPLIFICADA_TAX_ID_FACTS)))


def _class_rule_vocabulary(*, effective_date: date, authority: GovernedFactSource) -> _ClassRuleVocabulary:
    """Resolve the class rules' tokens: the two classes as of today, the categories on ``effective_date``."""
    return _ClassRuleVocabulary(
        rectificativa=invoice_class_rectificativa(authority=authority),
        simplificada=invoice_class_simplificada(authority=authority),
        intra_community_supply=require_iva_category(
            "intra_community_supply", effective_date=effective_date, authority=authority
        ),
        mandating_tax_id=simplificada_mandatory_tax_id_categories(effective_date=effective_date, authority=authority),
    )


def invoice_class_findings(
    *,
    invoice_class: InvoiceClass,
    kind: InvoiceKind | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    category: IvaCategory | None,
    tax_id_missing: bool,
    counterparty_country: str | None,
    line_rates: tuple[IvaRate, ...],
    effective_date: date,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> tuple[InvoiceRuleFinding, ...]:
    """Answer the invoice-class axis under the supplied authority, as the invoice itself is refused.

    ``line_rates`` are the rate slots of the document's lines; a caller that
    cannot name every line's slot passes none, and then no relief that needs
    every line applies.
    """
    vocabulary = answer_once_per_edition(
        _CLASS_RULE_FACTS, _class_rule_vocabulary, effective_date=effective_date, authority=authority, memo=memo
    )
    return invoice_class_rule_findings(
        rectificativa=invoice_class == vocabulary.rectificativa,
        simplificada=invoice_class == vocabulary.simplificada,
        issued=None if kind is None else kind is InvoiceKind.ISSUED,
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        intra_community_supply=category == vocabulary.intra_community_supply,
        tax_id_missing=tax_id_missing,
        category_mandates_tax_id=category in vocabulary.mandating_tax_id,
        counterparty_operation=counterparty_tax_id_operation(
            category=category,
            counterparty_country=counterparty_country,
            line_rates=line_rates,
            effective_date=effective_date,
            authority=authority,
            memo=memo,
        )
        if tax_id_missing and kind is not None
        else _UNASKED_COUNTERPARTY_OPERATION,
        category_value=getattr(category, "value", ""),
    )


_UNASKED_COUNTERPARTY_OPERATION: Final = CounterpartyTaxIdOperation(
    foreign_counterparty=False, outside_spanish_iva=False, recipient_self_assesses=False
)


def counterparty_tax_id_operation(
    *,
    category: IvaCategory | None,
    counterparty_country: str | None,
    line_rates: tuple[IvaRate, ...],
    effective_date: date,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> CounterpartyTaxIdOperation:
    """Answer from the registry the facts that decide whether the counterparty's tax id is printed.

    A not-subject category is one of fact 0084's ``received_outside_iva_scope``
    projection (LIVA arts. 4 and 7), a NOT_SUBJECT line one whose slot the rate
    catalogue gives no rate tier, and a self-assessing category one of its
    ``self_assessed`` projection.
    """
    spain = str(answer_once(spanish_eu_member_state, authority=authority, memo=memo))
    foreign = counterparty_country is not None and counterparty_country != spain
    if category is None or not foreign:
        return CounterpartyTaxIdOperation(
            foreign_counterparty=foreign, outside_spanish_iva=False, recipient_self_assesses=False
        )
    not_subject_category = category in answer_once_per_edition(
        IVA_CATEGORY_FACTS,
        registry_category_projection,
        "received_outside_iva_scope",
        effective_date=effective_date,
        authority=authority,
        memo=memo,
    )
    every_line_not_subject = bool(line_rates) and all(
        answer_once(iva_rate_kind, rate, effective_date, authority=authority, memo=memo) is None for rate in line_rates
    )
    return CounterpartyTaxIdOperation(
        foreign_counterparty=foreign,
        outside_spanish_iva=not_subject_category and every_line_not_subject,
        recipient_self_assesses=category
        in answer_once_per_edition(
            IVA_CATEGORY_FACTS,
            registry_category_projection,
            "self_assessed",
            effective_date=effective_date,
            authority=authority,
            memo=memo,
        ),
    )


_COLLECTED_PAYMENT_STATUSES: Final[frozenset[PaymentStatus]] = frozenset(
    {PaymentStatus.PAID, PaymentStatus.PARTIALLY_PAID},
)
"""Payment states consistent with LIVA art. 75.Dos's "cobro total o parcial"."""


def derive_invoice_id(
    *,
    kind: InvoiceKind,
    invoice_number: str,
    issued_at: date,
    counterparty_tax_id: str | None,
    currency: str,
    grand_total: Decimal,
) -> str:
    """Return the stable invoice hash for one invoice record.

    The digest is computed over a canonical JSON payload so that two
    invoices with equal logical identity produce identical IDs regardless
    of whitespace or numeric formatting.

    Args:
        kind: Invoice direction (issued / received).
        invoice_number: AEAT-significant invoice number as printed on the
            document.
        issued_at: ISO calendar date printed on the invoice.
        counterparty_tax_id: Counterparty NIF / NIE / CIF / IVA number
            already validated and uppercased, or ``None`` for a factura
            simplificada issued outside the RD 1619/2012 art. 6.1.d cases
            that make the counterparty's tax id mandatory.
        currency: ISO-4217 currency code already uppercased.
        grand_total: Invoice grand total.

    Returns:
        A lowercase SHA-256 digest that uniquely identifies the invoice.
    """
    return content_hash_hex(
        {
            "counterparty_tax_id": counterparty_tax_id or "",
            "currency": currency,
            "grand_total": canonical_decimal_string(grand_total),
            "invoice_number": invoice_number,
            "issued_at": issued_at.isoformat(),
            "kind": kind.value,
        }
    )


class InvoiceLine(BaseModel):
    """Immutable line item on an invoice."""

    model_config = STRICT_FROZEN_CONFIG

    description: str = Field(min_length=1)
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal
    iva_rate: IvaRate
    iva_amount: Decimal
    # Named for the taxonomy it belongs to, not "category" bare. This aggregate
    # already carries `Invoice.iva_category`, a completely unrelated axis: one
    # is the IVA TREATMENT of the operation, the other a SPENDING classification
    # of the line. Two fields called "category" on one aggregate is how a reader
    # reaches for the wrong one, and how a grep for either finds both.
    #
    # Currently written and persisted but read by no production consumer. Kept
    # rather than removed because per-line spending classification is a real
    # capability the aggregate is shaped for; the honest state is recorded here
    # so a reader does not infer from its presence that aggregation consumes it.
    spending_category_id: str | None = None
    oss_rate_kind: IvaRateKind | None = None

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_inputs(cls, data: object) -> object:
        """Coerce JSON-decoded strings structurally without reading governed facts."""
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            return data
        payload = STR_KEYED_MAPPING_ADAPTER.validate_python(data)
        for key in ("quantity", "unit_price", "subtotal", "iva_amount"):
            if key in payload:
                payload[key] = coerce_decimal(payload[key])
        if "iva_rate" in payload and isinstance(payload["iva_rate"], str):
            payload["iva_rate"] = IvaRate.from_registry(payload["iva_rate"])
        if "oss_rate_kind" in payload and isinstance(payload["oss_rate_kind"], str):
            stripped = payload["oss_rate_kind"].strip()
            payload["oss_rate_kind"] = IvaRateKind(stripped) if stripped else None
        return payload

    def validate_governed_facts(
        self,
        authority: GovernedFactSource,
        *,
        memo: GovernedValidationMemo | None = None,
    ) -> Self:
        """Validate this line's IVA rate token and optional OSS rate kind against ``authority``."""
        selected = require_explicit_authority(authority, subject="InvoiceLine")
        effective = today_madrid()
        try:
            answer_once(
                resolve_iva_rate_token,
                self.iva_rate.value,
                effective,
                authority=selected,
                memo=memo,
            )
        except RegistryValidationError as exc:
            raise InvoiceValidationError(
                "iva_rate must be declared by the facts registry", context={"field": "iva_rate"}
            ) from exc
        if self.oss_rate_kind is not None:
            answer_once(
                require_iva_rate_kind,
                self.oss_rate_kind,
                effective_date=effective,
                authority=selected,
                memo=memo,
            )
        return self

    @field_validator("description")
    @classmethod
    @pydantic_validation_boundary
    def _trim_description(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise InvoiceValidationError("description must not be blank")
        return trimmed

    @field_validator("spending_category_id")
    @classmethod
    @pydantic_validation_boundary
    def _validate_spending_category_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise InvoiceValidationError("spending_category_id must not be blank")
        return trimmed

    @field_validator("quantity")
    @classmethod
    @pydantic_validation_boundary
    def _require_positive_quantity(cls, value: Decimal) -> Decimal:
        raise_first_figure_finding((quantity_finding(value),))
        return value

    @field_validator("unit_price", "subtotal", "iva_amount")
    @classmethod
    @pydantic_validation_boundary
    def _require_non_negative(cls, value: Decimal) -> Decimal:
        raise_first_figure_finding((line_amount_finding(value),))
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_arithmetic(self) -> Self:
        raise_first_figure_finding((line_subtotal_finding(self.quantity, self.unit_price, self.subtotal),))
        # IVA-rate arithmetic has an explicit devengo-date dependency.  A line
        # deliberately has no date of its own, so the enclosing Invoice checks
        # it once its operation/issue date is available rather than parsing a
        # number from this persisted token.
        return self


class Invoice(BaseModel):
    """Strict frozen record for one issued or received invoice."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: InvoiceId
    bucket_id: BucketId | None = Field(default=None)
    kind: InvoiceKind
    invoice_class: InvoiceClass
    series: str | None = Field(default=None, min_length=1)
    invoice_number: str = Field(min_length=1)
    issued_at: date
    operation_date: date | None = None
    operation_date_role: InvoiceOperationDateRole | None = None
    counterparty_name: str = Field(min_length=1)
    counterparty_tax_id: TaxIdIdentityToken | None = None
    counterparty_country: CountryCodeAlpha2
    # Which Member State IVA-IDENTIFIES the counterparty, read from the prefix
    # of the IVA number the document printed. A DIFFERENT fact from
    # `counterparty_country` above, which is an address -- establishment -- and
    # never a source for this one: a Spanish-established acquirer can hold a
    # German IVA number, and a German-established one can purchase under a
    # Spanish NIF-IVA. Ley 37/1992 art. 25 exempts on this fact, not on the
    # address, so deriving one from the other lands in money in both
    # directions. `None` means the identification was not established -- never
    # that the party is identified nowhere, and above all never that it is
    # identified in Spain.
    counterparty_identification_state: EUMemberState | None = None
    # RD 1619/2012 art. 6.1.e: "Domicilio, tanto del obligado a expedir
    # factura como del destinatario de las operaciones." Named by legal role,
    # not by party-relative-to-us like `counterparty_*` above, because the
    # two roles swap sides with `kind`: for an ISSUED invoice the issuer is
    # self and the recipient is the counterparty; for a RECEIVED invoice the
    # issuer is the counterparty and the recipient is self. Each field is
    # what that document actually PRINTED -- never derived from a current
    # profile domicilio, which may differ from what an older invoice states.
    issuer_address: str | None = Field(default=None, min_length=1)
    recipient_address: str | None = Field(default=None, min_length=1)
    # RD 1619/2012 art. 6.1.j / .l / .m / .n / .o / .p: the fixed legal
    # notices ("menciones") the reglamento requires printed under specific
    # regimes. `exemption_reference` is art. 6.1.j's REFERENCE (a Directiva
    # 2006/112/CE provision, a LIVA article, or a bare "operación exenta"
    # statement) -- free text because the reglamento does not fix its
    # wording. `legal_mentions` carries the CLOSED, literally-quoted phrases
    # of art. 6.1.l/.m/.n/.o/.p (see `InvoiceLegalMention`). Both are
    # evidence of what the issuer printed; neither is derived from
    # `iva_category` below -- that would manufacture evidence of compliance
    # nobody observed on the document.
    exemption_reference: str | None = Field(default=None, min_length=1)
    legal_mentions: tuple[InvoiceLegalMention, ...] = ()
    base_total: Decimal
    iva_total: Decimal
    grand_total: Decimal
    currency: IsoCurrencyCode
    lines: tuple[InvoiceLine, ...]
    payment_status: PaymentStatus
    linked_transaction_ids: tuple[str, ...] = ()
    notes: str = ""
    business_premises_lease: BusinessPremisesLease | None = None
    iva_category: IvaCategory | None = None
    # LIVA art. 73: the origin of this sale's goods is independent of either
    # party's establishment. Absence preserves an unstated dispatch.
    dispatch_member_state: EUMemberState | None = None
    operation_type: IntracomOperationType | None = None
    # RD 1619/2012 disposición adicional cuarta: set when this invoice
    # documents a travel-agency mediation service (see
    # :class:`~core.aggregation.TravelAgencyMediationType`). Feeds Modelo 347 claves F/G
    # -- never inferred from `iva_category`, which carries no mediation axis.
    travel_agency_mediation: TravelAgencyMediationType | None = None
    # RD 1065/2007 art. 34.g: when the filer collects this amount on behalf
    # of a socio, asociado or colegiado (Modelo 347 clave C), the declared
    # counterparty is the BENEFICIARY whose fees were collected, not
    # necessarily whoever paid this invoice. `None` means this invoice is
    # NOT a third-party collection -- the ordinary counterparty declares.
    collected_on_behalf_of_tax_id: TaxIdIdentityToken | None = None
    collected_on_behalf_of_name: str | None = Field(default=None, min_length=1)
    # RD 1065/2007 art. 33.1: "las subvenciones, auxilios o ayudas no
    # reintegrables que puedan otorgar o recibir" are declarable operations
    # distinct from ordinary payments. Feeds Modelo 347 clave E, which is
    # additionally exclusive to a PUBLIC_ADMINISTRATION_ENTITY filer
    # (art. 31.2's second paragraph) -- this fact alone never classifies E.
    # Tri-state on purpose: ``None`` is UNDECLARED, distinct from ``False``.
    # A silent ``False`` default would under-declare clave E for every
    # subvención nobody thought to flag; the resolver surfaces an advisory
    # for a public-administration filer's invoice left ``None`` rather than
    # picking a side.
    is_subvencion_ayuda: bool | None = None
    # RD 1065/2007 art. 31.1's last paragraph and art. 31.2: an acquisition
    # made "al margen de las actividades empresariales o profesionales" by a
    # filer carrying one of clave D's four roles. A mixed-activity filer (a
    # public university with a cafeteria concession, say) has SOME
    # acquisitions inside its own economic activity and some outside it, so
    # this is a per-invoice fact, never inferable from the filer's role
    # alone. Tri-state for the same reason as ``is_subvencion_ayuda``: a
    # comunidad de propietarios earning rooftop-antenna income has genuine
    # business-adjacent acquisitions too, so neither a blanket ``True`` nor
    # ``False`` default is safe for its population either.
    outside_economic_activity: bool | None = None
    oss_ioss_regime: OssIossRegime | None = None
    oss_transaction_kind: TransactionKind | None = None
    retention_rate: Decimal | None = None
    retention_amount: Decimal | None = None
    recargo_amount: Decimal | None = None
    suplido_amount: Decimal | None = None
    rectifies_invoice_number: str | None = Field(default=None, min_length=1)
    # The four facts a factura rectificativa states that no other invoice does,
    # each operator supplied and none derived. RD 1619/2012 art. 15.5 permits
    # two readings of the figures a rectificativa prints, so
    # `rectification_method` is what says whether `base_total` and the lines
    # ARE the modification or the figures as they stand AFTER it -- the same
    # amounts mean two different modifications under the two methods.
    # `rectification_cause` is the ground, which is what places the
    # modification in a period: LIVA art. 89.Cinco and art. 114.Dos put three
    # different periods on three different grounds, so the cause is never
    # inferable from the class, the dates or an amount.
    # `rectification_direction` carries the economic sense while the totals
    # stay non-negative magnitudes, exactly as a ledger movement's direction
    # does; the sign is applied where the modification is projected.
    # `document_received_on` is when the RECIPIENT received the document, which
    # art. 114.Dos makes the period for most received-side rectifications. It
    # is a received-side fact only: an issued rectificativa states no reception.
    #
    # All four stay optional, and a rectificativa missing one is admitted here
    # rather than refused. The document's facts arrive over time, and refusing
    # the record would leave the person with nowhere to put the half they have;
    # the declaration refuses instead, naming what is still absent.
    rectification_method: RectificationMethod | None = None
    rectification_cause: RectificationCause | None = None
    rectification_direction: RectificationDirection | None = None
    document_received_on: date | None = None
    # The elections and the attestation the law leaves to the taxpayer, each
    # operator supplied and none inferred. They live on the invoice and not on
    # a Modelo work unit because each one belongs to ONE document: art. 89.Cinco
    # hands the issuer of this rectificativa its choice, art. 114.Dos.1.º hands
    # its recipient theirs, and RIVA art. 24 conditions this document's own
    # remittance. The record that carries the method, the cause and the
    # direction is therefore the record that carries the choice made on them,
    # and this write boundary already validates all of them together.
    #
    # `issuer_increase_election` is art. 89.Cinco's increase choice, available
    # only on an art. 80 ground or an error fundado de derecho.
    # `issuer_minoracion_election` is its minoración choice, and
    # `issuer_minoracion_regularisation_period` the period letter b)
    # regularises in, inside the one-year window.
    # `recipient_increase_period` is art. 114.Dos.1.º's elected period, from the
    # reception period onwards and inside its own window.
    # `art_80_tres_obligations_attested` is the operator's attestation of the
    # RIVA art. 24 obligations, which the application cannot observe; it is
    # tri-state because an absent attestation and a denied one are different
    # answers, and both stop the modification for different reasons.
    # `exercised_deduction_period` is the period the deduction was exercised
    # in, which art. 114.Dos.2.º routes an art. 80.Tres minoración to and the
    # catalogue cannot always supply from the original.
    #
    # All six stay optional for the reason the four facts above do: the person
    # records the document as it reaches them, and the declaration refuses
    # naming what is still absent.
    issuer_increase_election: IssuerIncreaseElection | None = None
    issuer_minoracion_election: IssuerMinoracionElection | None = None
    issuer_minoracion_regularisation_period: Period | None = None
    recipient_increase_period: Period | None = None
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: Period | None = None
    payment_id: str | None = None
    fx_rate: Decimal | None = None
    fx_rate_date: date | None = None
    # WHO quoted the rate, at parity with the ledger transaction's own
    # `rate_source`. The rate and its date said what was applied and when, but
    # not on whose published series, so a stored euro total on a foreign invoice
    # could not be re-derived or challenged years later -- while the very same
    # conversion recorded on a bank row could. Set together with the rate, for
    # the same reason the rate and its date are: half a provenance is a claim
    # nothing can check.
    fx_rate_source: str | None = Field(default=None, min_length=1)
    # The publication the rate was read from. It differs from `fx_rate_date` on
    # every weekend and holiday, when the rate in force is the last one published
    # before the operation date. Absent on a rate the operator declared, which
    # no publication was read for, and on a stamp recorded before this was kept,
    # which is a known earlier shape rather than a defaulted value.
    fx_rate_observation_date: date | None = None
    # When this RECORD was entered and last amended, which is a different fact
    # from `issued_at` (when the document was issued) and from `operation_date`
    # (when the operation occurred). Both are outside the identity derived by
    # `derive_invoice_id`: folding a clock into the id would mint a new record
    # on every retry, which `aeat-cli-contract`
    # bars. They are last-seen body fields, not identity.
    #
    # Optional rather than required on purpose. A record that genuinely carries
    # no recorded entry time must say so, because the alternative is stamping
    # `now()` at load and manufacturing an audit fact nobody observed. `None`
    # here means "not recorded", never "recorded as now".
    created_at: UtcInstant | None = None
    updated_at: UtcInstant | None = None
    # Bulk-imported invoices retain the source file basename, content digest,
    # and one-based source row through the same canonical provenance shape as
    # raw ledger rows. Manual and other non-file-created invoices legitimately
    # carry no source row, so this remains optional rather than inventing one.
    provenance: RawProvenance | None = None

    @field_validator("business_premises_lease", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalize_business_premises_lease_wire_value(cls, value: object, info: ValidationInfo) -> object:
        """Rehydrate the nested family from its secure-object JSON mapping."""
        if value is None or isinstance(value, BusinessPremisesLease):
            return value
        if isinstance(value, Mapping):
            authority = authority_from_context(info.context)
            ctx = authority_context(authority) if authority is not None else None
            return BusinessPremisesLease.model_validate(
                STR_KEYED_MAPPING_ADAPTER.validate_python(value),
                context=ctx,
            )
        return value

    @field_validator("provenance", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_nested_provenance_wire_values(cls, value: object) -> object:
        """Rehydrate strict provenance values nested inside an envelope payload.

        The generic encrypted envelope validates its JSON payload into Python
        mappings before the nested invoice model sees them. That means strict
        ``Path``/``datetime``/``SourceFormat`` fields arrive as their JSON wire
        strings, unlike a direct ``RawProvenance.model_validate_json`` call.
        Normalize those three wire forms here and keep ``RawProvenance`` as the
        sole provenance shape.
        """
        if value is None or isinstance(value, RawProvenance):
            return value
        if not isinstance(value, Mapping):
            return value
        payload = STR_KEYED_MAPPING_ADAPTER.validate_python(value)
        source_path = payload.get("source_path")
        if isinstance(source_path, str):
            payload["source_path"] = Path(source_path)
        ingested_at = payload.get("ingested_at")
        if isinstance(ingested_at, str):
            payload["ingested_at"] = parse_iso_datetime(ingested_at)
        source_format = payload.get("source_format")
        if isinstance(source_format, str):
            payload["source_format"] = SourceFormat(source_format)
        return RawProvenance.model_validate(payload)

    @override
    def __hash__(self) -> int:
        return hash(self.invoice_id)

    @property
    def base_total_eur(self) -> Decimal | None:
        """``base_total`` in euro, or ``None`` when the invoice is unconverted."""
        return self._in_eur(self.base_total)

    @property
    def iva_total_eur(self) -> Decimal | None:
        """``iva_total`` in euro, or ``None`` when the invoice is unconverted."""
        return self._in_eur(self.iva_total)

    @property
    def grand_total_eur(self) -> Decimal | None:
        """``grand_total`` in euro, or ``None`` when the invoice is unconverted."""
        return self._in_eur(self.grand_total)

    @property
    def euro_value_pending(self) -> bool:
        """Whether this is a foreign-currency invoice recorded without a euro rate.

        Such an invoice is kept, and held back from every euro projection until
        a rate is stamped on it; this names that state so a writer can tell the
        operator at capture rather than leaving the first sign to a refusal.
        """
        return self.grand_total_eur is None

    @property
    def retention_amount_eur(self) -> Decimal | None:
        """The declared retención in euro, or ``None`` when there is none to convert.

        Returns ``None`` both when no retención was declared and when the
        invoice is unconverted, so a caller that needs to tell those apart must
        read :attr:`retention_amount` alongside it -- the same shape the three
        total accessors already have.
        """
        if self.retention_amount is None:
            return None
        return self._in_eur(self.retention_amount)

    @property
    def recargo_amount_eur(self) -> Decimal | None:
        """The recargo de equivalencia in euro, or ``None`` when there is none to convert.

        Same shape as :attr:`retention_amount_eur`: ``None`` covers both "no
        recargo was declared" and "the invoice is unconverted", so a caller
        needing to tell those apart reads :attr:`recargo_amount` alongside it.
        """
        if self.recargo_amount is None:
            return None
        return self._in_eur(self.recargo_amount)

    @property
    def suplido_amount_eur(self) -> Decimal | None:
        """The suplido (LIVA art. 78.Tres.3.º) in euro, or ``None`` when there is none to convert.

        Same shape as :attr:`recargo_amount_eur` and :attr:`retention_amount_eur`:
        ``None`` covers both "no suplido was declared" and "the invoice is
        unconverted".
        """
        if self.suplido_amount is None:
            return None
        return self._in_eur(self.suplido_amount)

    def _in_eur(self, amount: Decimal) -> Decimal | None:
        """Convert *amount* to euro using the stored rate.

        A euro invoice is already euro and converts to itself. A foreign
        invoice converts only when :attr:`fx_rate` was resolved at ingest;
        without it the euro value is genuinely unknown and is reported as
        ``None`` so the caller gates the invoice, rather than returning the
        face value and silently declaring foreign units as euro.
        """
        if self.currency == DEFAULT_CURRENCY:
            return amount
        if self.fx_rate is None:
            return None
        return eur_at_rate(amount, self.fx_rate)

    def line_amount_eur(self, amount: Decimal) -> Decimal | None:
        """Convert a LINE-level native-currency amount to euro, or ``None`` if unconverted.

        :class:`InvoiceLine` carries no currency of its own -- every line on
        an invoice is denominated in that invoice's own :attr:`currency`
        (a single document states one currency for all its lines), so a line
        amount (``line.subtotal``, ``line.iva_amount``) converts through the
        SAME rate resolution as the invoice-level totals
        (:attr:`base_total_eur` and siblings), not a separate per-line
        mechanism. Delegating to :meth:`_in_eur` keeps that arithmetic
        consistent: summing ``line_amount_eur(line.subtotal)`` over every line
        equals :attr:`base_total_eur` exactly, the same way summing
        ``line.subtotal`` natively already equals :attr:`base_total`.

        Args:
            amount: A native-currency line amount, e.g. ``line.subtotal`` or
                ``line.iva_amount`` for one of this invoice's own
                :attr:`lines`.

        Returns:
            The euro-equivalent amount, or ``None`` when this invoice is
            foreign-currency with no resolved :attr:`fx_rate`.
        """
        return self._in_eur(amount)

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalise_and_derive_invoice_id(cls, data: object, info: ValidationInfo) -> object:
        """Canonicalise identity-bearing fields and derive ``invoice_id``.

        An authenticated stored read keeps the stored id instead of deriving
        it again; a record without one is refused as structurally incomplete.
        When an explicit ``authority`` is supplied in ``info.context``, enum
        and counterparty facts are normalised against it; otherwise purely
        structural coercions run with no ambient governed-fact read.
        """
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            return data
        payload = STR_KEYED_MAPPING_ADAPTER.validate_python(data)
        authority = authority_from_context(info.context)
        memo = _memo_from_context(info.context)
        if authority is not None and "invoice_class" not in payload:
            payload["invoice_class"] = answer_once(default_invoice_class, authority=authority, memo=memo)
        identify: Callable[[dict[str, object]], dict[str, object]] = (
            normalization.default_absent_counterparty_tax_id
            if _reads_authenticated_record(info)
            else lambda payload: normalization.derive_invoice_id_when_complete(
                payload,
                derive_invoice_id=derive_invoice_id,
            )
        )
        enum_normaliser: Callable[[dict[str, object]], dict[str, object]] = (
            (lambda item: normalise_invoice_enum_fields(item, authority=authority, memo=memo))
            if authority is not None
            else normalise_invoice_enum_fields_structural
        )
        counterparty_normaliser: Callable[[dict[str, object]], dict[str, object]] = (
            (lambda item: normalization.normalise_invoice_counterparty(item, authority=authority, memo=memo))
            if authority is not None
            else normalization.normalise_invoice_counterparty_structural
        )
        lease_normaliser: Callable[[dict[str, object]], dict[str, object]] = (
            (lambda item: normalise_legacy_business_premises_lease(item, authority=authority))
            if authority is not None
            else normalise_legacy_business_premises_lease_structural
        )
        normalisers: tuple[Callable[[dict[str, object]], dict[str, object]], ...] = (
            normalization.normalise_invoice_dates,
            enum_normaliser,
            normalise_invoice_string_fields,
            lease_normaliser,
            counterparty_normaliser,
            normalization.normalise_invoice_currency,
            normalization.normalise_invoice_monetary_fields,
            identify,
            lambda payload: normalization.normalise_invoice_collections(
                payload,
                normalise_linked_transaction_ids=_normalise_linked_transaction_ids,
            ),
            normalization.normalise_invoice_payment_id,
        )
        for normalise in normalisers:
            payload = normalise(payload)
        return payload

    def _validate_dispatch_member_state_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Admit the dispatch state only where the dated EU catalogue declares it."""
        if self.dispatch_member_state is not None:
            answer_once(
                require_eu_member_state,
                self.dispatch_member_state,
                effective_date=self.operation_date or self.issued_at,
                authority=authority,
                memo=memo,
            )

    @field_validator("base_total", "iva_total", "grand_total")
    @classmethod
    @pydantic_validation_boundary
    def _require_non_negative_totals(cls, value: Decimal) -> Decimal:
        raise_first_figure_finding((total_sign_finding(value),))
        return value

    @field_validator("lines")
    @classmethod
    @pydantic_validation_boundary
    def _require_lines(cls, value: tuple[InvoiceLine, ...]) -> tuple[InvoiceLine, ...]:
        if not value:
            raise InvoiceValidationError("invoice must carry at least one line")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_fx_conversion_coherence(self) -> Self:
        """Reject an incoherent conversion stamp.

        The triple is all-or-nothing so a stored rate is always auditable: a
        rate without its date cannot be located in a published series, a rate
        without its source does not say whose series to look in, and a date or
        source without a rate converts nothing. A euro invoice carries none of
        them -- a stamp there would imply a conversion that never happened.
        """
        stamp_flags = (
            self.fx_rate is not None,
            self.fx_rate_date is not None,
            self.fx_rate_source is not None,
        )
        stamp_present = any(stamp_flags)
        fx_rate = self.fx_rate if self.fx_rate is not None else Decimal("0")
        normalization.raise_first_invoice_violation(
            (
                (
                    (self.currency == DEFAULT_CURRENCY, stamp_present) == (True, True),
                    "a EUR invoice must not carry an fx conversion stamp",
                ),
                (
                    stamp_flags not in ((False, False, False), (True, True, True)),
                    "fx_rate, fx_rate_date and fx_rate_source must be set together",
                ),
                (
                    (stamp_flags[0], fx_rate <= Decimal("0")) == (True, True),
                    "fx_rate must be strictly positive",
                ),
                (
                    self.fx_rate_observation_date is not None and not stamp_present,
                    "fx_rate_observation_date belongs to an fx conversion stamp",
                ),
                (
                    self.fx_rate_observation_date is not None
                    and self.fx_rate_date is not None
                    and self.fx_rate_observation_date > self.fx_rate_date,
                    "fx_rate_observation_date cannot postdate fx_rate_date",
                ),
            ),
        )
        return self

    def _validate_line_rates_were_in_force_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse a line naming a rate the statute did not offer on the devengo date."""
        devengo_date = self.operation_date or self.issued_at
        rates: dict[IvaRate, Decimal | None] = {}
        for position, line in enumerate(self.lines, start=1):
            try:
                if line.iva_rate not in rates:
                    rates[line.iva_rate] = answer_once_per_edition(
                        IVA_RATE_SLOT_FACTS,
                        iva_rate_percentage,
                        line.iva_rate,
                        devengo_date,
                        authority=authority,
                        memo=memo,
                    )
                rate = rates[line.iva_rate]
            except IvaRateNotFoundError as exc:
                raise figure_refusal(
                    rate_refusal_finding(
                        line.iva_rate,
                        devengo_date,
                        coverage_gap=rate_refusal_is_coverage_gap(exc),
                        cause=exc,
                    )
                ) from exc
            if line.oss_rate_kind is not None:
                continue
            finding = line_iva_finding(line.subtotal, line.iva_amount, rate, quantity=line.quantity)
            if finding is not None:
                finding = replace(finding, message=f"line {position}: {finding.message}")
            if finding is not None and not answer_once_per_edition(
                IVA_RATE_SLOT_FACTS,
                iva_rate_slot_is_published,
                line.iva_rate,
                devengo_date,
                authority=authority,
                memo=memo,
            ):
                # The rate is only the nearest edition, so a differing cuota is not shown wrong.
                finding = rate_refusal_finding(line.iva_rate, devengo_date, coverage_gap=True)
            raise_first_figure_finding((finding,))

    def _validate_totals_and_exempt_invariants_direct(self) -> None:
        raise_first_figure_finding(
            invoice_total_findings(
                base_total=self.base_total,
                iva_total=self.iva_total,
                grand_total=self.grand_total,
                line_subtotals=[line.subtotal for line in self.lines],
                line_iva_amounts=[line.iva_amount for line in self.lines],
                recargo=self.recargo_amount,
                suplido=self.suplido_amount,
            )
        )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_totals_and_exempt_invariants(self) -> Self:
        self._validate_totals_and_exempt_invariants_direct()
        return self

    def _validate_nonnumeric_totals_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        devengo_date = self.operation_date or self.issued_at
        all_non_numeric = all(
            answer_once_per_edition(
                IVA_RATE_SLOT_FACTS,
                iva_rate_percentage,
                line.iva_rate,
                devengo_date,
                authority=authority,
                memo=memo,
            )
            is None
            for line in self.lines
        )
        if all_non_numeric:
            raise_first_figure_finding(
                nonnumeric_invoice_findings(
                    base_total=self.base_total,
                    iva_total=self.iva_total,
                    grand_total=self.grand_total,
                    recargo=self.recargo_amount,
                    suplido=self.suplido_amount,
                )
            )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_retencion_consistency(self) -> Self:
        """Enforce the retención invariants, holding retención outside the totals.

        Retención is an IRPF settlement-side deduction, not a price component.
        The canonical per-invoice identity is
        ``total (contraprestación) = base_total + iva_total + recargo_amount
        + suplido_amount`` and, separately, ``cash = total - retención``: the withholding changes
        what the payer *transfers*, never what the operation *costs*. So
        :attr:`grand_total` stays retención-inclusive, and an issuer who nets
        the withholding out of the grand total is refused by
        :meth:`_validate_totals_and_exempt_invariants` above, whose equality is
        exact. Nothing here re-checks that; this validator governs only the two
        retención fields themselves. Recargo sits on the opposite side of that
        identity for the reason :meth:`_validate_recargo_consistency` gives.

        The retención base is the **base imponible**, not the grand total: RIRPF
        art. 95.1 withholds "sobre los ingresos íntegros satisfechos", and the
        IVA repercutido is not an ingreso of the issuer (PGC NRV 12.ª/14.ª). A
        rate checked against :attr:`grand_total` would therefore over-state the
        expected withholding by the whole cuota.

        :attr:`retention_rate` is a **fraction**, matching
        :func:`~cadrumo.domain.invoices.enums.iva_rate_percentage` and the registry
        RIRPF art. 95 rates, both of which express a rate as ``pct / 100``. The
        upper bound is what catches a percentage written into a fractional
        field: ``15`` for "15 %" is refused rather than silently read as
        1500 %.

        An amount may stand alone -- the invoice records what was withheld
        without recording which rate produced it, which is how many issued
        invoices actually read. A rate may not: on its own it declares a
        proportion of nothing, and inferring the amount from it would
        manufacture a figure the document never stated.
        """
        raise_first_figure_finding(retention_findings(self.retention_rate, self.retention_amount, self.base_total))
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_recargo_consistency(self) -> Self:
        """Enforce the recargo de equivalencia invariants, holding it inside the total.

        Recargo is the mirror image of retención and is deliberately modelled
        as its opposite. Retención is settlement-side: it reduces what the
        payer transfers without changing what the operation cost, so it sits
        *outside* :attr:`grand_total`. Recargo is a price component: LIVA
        art. 161 has the supplier repercutir it on the entrega alongside the
        cuota, and the comerciante minorista genuinely owes it, so it sits
        *inside* :attr:`grand_total`. Recording it outside would understate
        what the customer was actually invoiced.

        ``None`` and ``Decimal("0")`` are both accepted and mean different
        things. ``None`` is "this invoice makes no statement about recargo",
        which is the ordinary case for the overwhelming majority of invoices
        whose customer is not a comerciante minorista. An explicit zero is a
        positive declaration that the régimen was considered and does not
        apply. Neither is treated as evidence of the other, which is the whole
        reason the field is nullable rather than defaulted to zero -- an
        unrecorded surcharge must stay distinguishable from one that does not
        arise.

        The upper bound is :attr:`iva_total`. Every statutory recargo rate is
        far below its companion IVA rate (5.2 % against 21 %, 1.4 % against
        10 %, 0.5 % against 4 %), so a recargo exceeding the cuota it rides on
        is arithmetically impossible under any tier and is far more likely to
        be the cuota written into the wrong field. The bound remains generic
        because the invoice-wide ``recargo_amount`` does not allocate the
        surcharge across rate tiers. The authority-aware advisory checks the
        published pairing when one cuota-bearing tier is identifiable; a
        multi-tier invoice remains unattributed rather than guessed.
        """
        raise_first_figure_finding(
            (recargo_sign_finding(self.recargo_amount), recargo_ceiling_finding(self.recargo_amount, self.iva_total))
        )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_suplido_consistency(self) -> Self:
        """Enforce the suplido invariant, holding it inside the total alongside recargo.

        A suplido (LIVA art. 78.Tres.3.º) is a sum paid by the issuer in the
        client's name and on their behalf under an explicit mandate --
        typically a third-party fee or disbursement passed through unchanged.
        It is excluded from the base imponible by law, so it cannot join
        :attr:`base_total` or :attr:`iva_total`; it is nonetheless something
        the client owes the issuer, so -- like recargo -- it joins
        :attr:`grand_total` and, through it, ``cash``. It takes a third
        position on the identity rather than becoming a second recargo: unlike
        recargo it carries no statutory rate and so no upper bound tied to
        another figure on the invoice, and unlike recargo it is not restricted
        to a taxable supply -- a suplido may accompany an exempt operation.

        ``None`` and ``Decimal("0")`` are both accepted and mean different
        things, for the same reason :meth:`_validate_recargo_consistency`
        keeps the two apart on recargo: ``None`` is "this invoice makes no
        statement about a suplido"; an explicit zero is "one was considered
        and none arose".
        """
        raise_first_figure_finding((suplido_finding(self.suplido_amount),))
        return self

    def _validate_invoice_class_consistency_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Enforce the RD 1619/2012 art. 6.1 invoice-class axis."""
        raise_first_rule_finding(
            invoice_class_findings(
                invoice_class=self.invoice_class,
                kind=self.kind,
                series=self.series,
                rectifies_invoice_number=self.rectifies_invoice_number,
                category=self.iva_category,
                tax_id_missing=self.counterparty_tax_id is None,
                counterparty_country=self.counterparty_country,
                line_rates=tuple(line.iva_rate for line in self.lines),
                effective_date=self.issued_at,
                authority=authority,
                memo=memo,
            )
        )

    def _validate_rectification_fact_coherence_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse rectification facts the document cannot be stating at write admission."""
        rectificativa = self.invoice_class == answer_once_per_edition(
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            invoice_class_rectificativa,
            effective_date=self.issued_at,
            authority=authority,
            memo=memo,
        )
        raise_first_rule_finding(
            rectification_fact_rule_findings(
                rectificativa=rectificativa,
                issued=self.kind is InvoiceKind.ISSUED,
                stated_facts=tuple(fact.value for fact in RectificationFact if getattr(self, fact.value) is not None),
                issued_at=self.issued_at,
                document_received_on=self.document_received_on,
            )
        )

    def _validate_rectification_election_coherence_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse an election the law gives the other side or direction at write admission."""
        if not self._states_an_election():
            return
        raise_first_rule_finding(
            rectification_election_rule_findings(
                issued=self.kind is InvoiceKind.ISSUED,
                state=self._rectification_election_state(authority=authority, memo=memo),
            )
        )

    def _states_an_election(self) -> bool:
        """Whether the record carries any of the elections or the attestation."""
        return any(
            getattr(self, field_name) is not None
            for field_name in (
                "issuer_increase_election",
                "issuer_minoracion_election",
                "issuer_minoracion_regularisation_period",
                "recipient_increase_period",
                "art_80_tres_obligations_attested",
                "exercised_deduction_period",
            )
        )

    def _rectification_election_state(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> RectificationElectionState:
        """Resolve the dated answers the election rules need, through fact 0141 and the window facts."""
        catalogue = answer_once_per_edition(
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            resolve_invoice_legal_classification_catalogue,
            effective_date=self.issued_at,
            authority=authority,
            memo=memo,
        )
        minoracion = (
            None if self.rectification_direction is None else self.rectification_direction == catalogue.minoracion_token
        )
        art_80_tres = (
            None if self.rectification_cause is None else self.rectification_cause == catalogue.art_80_tres_cause_token
        )
        return RectificationElectionState(
            stated_issuer_fields=self._stated_fields(
                "issuer_increase_election",
                "issuer_minoracion_election",
                "issuer_minoracion_regularisation_period",
            ),
            stated_recipient_fields=self._stated_fields("recipient_increase_period", "exercised_deduction_period"),
            stated_increase_fields=self._stated_fields("issuer_increase_election", "recipient_increase_period"),
            stated_reduction_fields=self._stated_fields(
                "issuer_minoracion_election",
                "issuer_minoracion_regularisation_period",
                "exercised_deduction_period",
            ),
            minoracion=minoracion,
            art_80_tres=art_80_tres,
            attestation_stated=self.art_80_tres_obligations_attested is not None,
            minoracion_election_stated=self.issuer_minoracion_election is not None,
            regularisation_period_stated=self.issuer_minoracion_regularisation_period is not None,
            period_outside_window=self._elected_period_outside_window(catalogue, authority=authority, memo=memo),
        )

    def _stated_fields(self, *field_names: str) -> tuple[str, ...]:
        """The named fields this record carries, in the order given."""
        return tuple(field_name for field_name in field_names if getattr(self, field_name) is not None)

    def _elected_period_outside_window(
        self,
        catalogue: InvoiceLegalClassificationCatalogue,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> str | None:
        """The first elected period field whose own legal window excludes it, if any."""
        windows = answer_once_per_edition(
            RECTIFICATION_WINDOW_FACTS,
            resolve_rectification_period_windows,
            effective_date=self.issued_at,
            authority=authority,
            memo=memo,
        )
        regularisation = self.issuer_minoracion_regularisation_period
        if regularisation is not None and issuer_minoracion_regularisation_period_outside_window(
            issued_at=self.issued_at,
            period=regularisation,
            windows=windows,
        ):
            return "issuer_minoracion_regularisation_period"
        elected = self.recipient_increase_period
        if (
            elected is not None
            and self.rectification_cause is not None
            and self.document_received_on is not None
            and recipient_increase_period_outside_window(
                cause=self.rectification_cause,
                issued_at=self.issued_at,
                document_received_on=self.document_received_on,
                period=elected,
                windows=windows,
                catalogue=catalogue,
            )
        ):
            return "recipient_increase_period"
        return None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_business_premises_lease_kind(self) -> Self:
        """The lessor records a business-premises lease on an issued invoice."""
        raise_first_rule_finding(
            (
                lease_kind_finding(
                    lease_stated=self.business_premises_lease is not None,
                    issued=self.kind is InvoiceKind.ISSUED,
                ),
            )
        )
        return self

    def _validate_intracommunity_acquirer_identification_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse an entrega intracomunitaria exenta to a Spanish-IDENTIFIED acquirer."""
        intra_community_supply = answer_once_per_edition(
            IVA_CATEGORY_FACTS,
            require_iva_category,
            "intra_community_supply",
            effective_date=self.issued_at,
            authority=authority,
            memo=memo,
        )
        if self.iva_category == intra_community_supply and (
            self.counterparty_identification_state
            == answer_once(
                spanish_eu_member_state,
                authority=authority,
                memo=memo,
            )
        ):
            raise invoice_rule_refusal(
                InvoiceRuleFinding(
                    InvoiceRuleFindingCode.INTRA_COMMUNITY_SPANISH_IDENTIFICATION,
                    "an entrega intracomunitaria exenta cannot name an acquirer purchasing under a "
                    "Spanish IVA identification (LIVA art. 25); its country of establishment does not "
                    "change that",
                    ("counterparty_tax_id", "iva_category"),
                )
            )

    def _validate_m349_clave_names_another_member_state_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse a Modelo 349 clave de operación unless the counterparty belongs to another Member State."""
        operation_type = self.operation_type
        if operation_type is None:
            return
        spain = answer_once(
            spanish_eu_member_state,
            authority=authority,
            memo=memo,
        )
        identification = self.counterparty_identification_state
        if identification is not None:
            if identification != spain:
                self._m349_clave_reaches_the_identification(
                    operation_type,
                    identification,
                    authority=authority,
                    memo=memo,
                )
                return
        elif (established := self.counterparty_eu_member_state_for(authority, memo=memo)) is not None and (
            established != spain
        ):
            return
        raise invoice_rule_refusal(
            InvoiceRuleFinding(
                InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE,
                f"modelo 349 clave de operación {operation_type.value!r} reports an intra-community "
                f"operation, but the counterparty is neither established in nor identified for IVA by "
                f"another Member State (country {self.counterparty_country!r}); RIVA art. 79 lists only "
                f"operators of another Member State, LIVA arts. 25 and 69 key the operations on that",
                ("operation_type", "counterparty_tax_id", "counterparty_country"),
                {"operation_type": operation_type.value, "counterparty_country": self.counterparty_country},
            )
        )

    def _m349_clave_reaches_the_identification(
        self,
        operation_type: IntracomOperationType,
        identification: EUMemberState,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse a service clave for an identification the intra-community rules reach for goods only."""
        goods_only = answer_once(
            resolve_goods_only_identification,
            effective_date=self.operation_date or self.issued_at,
            authority=authority,
            memo=memo,
        )
        if goods_only.admits(identification, operation_type.value):
            return
        raise invoice_rule_refusal(
            InvoiceRuleFinding(
                InvoiceRuleFindingCode.M349_SERVICE_CLAVE_GOODS_ONLY_IDENTIFICATION,
                f"modelo 349 clave de operación {operation_type.value!r} reports a service, but the "
                f"counterparty's IVA identification {str(identification).upper()!r} reaches the "
                f"intra-community rules for goods only (Protocolo sobre Irlanda/Irlanda del Norte art. 8)",
                ("operation_type", "counterparty_tax_id"),
                {"operation_type": operation_type.value, "identification_state": str(identification)},
            )
        )

    def _validate_m349_clave_agrees_with_the_iva_category_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Refuse a Modelo 349 clave de operación that contradicts the IVA category."""
        operation_type = self.operation_type
        if operation_type is None or self.iva_category is None:
            return
        catalogue = answer_once_per_edition(
            IVA_CATEGORY_FACTS,
            resolve_iva_category_catalogue,
            effective_date=self.operation_date or self.issued_at,
            authority=authority,
            memo=memo,
        )
        declared = catalogue.category_for_operation_type(operation_type.value)
        if declared is None or declared == self.iva_category:
            return
        raise invoice_rule_refusal(
            InvoiceRuleFinding(
                InvoiceRuleFindingCode.M349_CLAVE_CATEGORY_MISMATCH,
                f"modelo 349 clave de operación {operation_type.value!r} declares the operation as "
                f"{declared.value!r}, which contradicts the stated iva_category "
                f"{self.iva_category.value!r}; the clave and the category state one treatment (RIVA art. 79)",
                ("operation_type", "iva_category"),
                {"clave": operation_type.value, "clave_category": declared.value},
            ),
            carried=("clave",),
        )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_operation_date_consistency(self) -> Self:
        """Enforce the structural pairing of ``operation_date`` and ``operation_date_role``."""
        raise_first_rule_finding(
            (
                operation_date_role_finding(
                    date_stated=self.operation_date is not None,
                    role_stated=self.operation_date_role is not None,
                ),
            )
        )
        return self

    def _validate_operation_date_consistency_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
        write_admission: bool = False,
    ) -> None:
        """Enforce LIVA art. 75.Dos pago anticipado rules against ``authority``."""
        advance_payment_role = answer_once(
            advance_payment_received_role,
            authority=authority,
            memo=memo,
        )
        if self.operation_date_role == advance_payment_role:
            if self.iva_category == answer_once_per_edition(
                IVA_CATEGORY_FACTS,
                require_iva_category,
                "intra_community_supply",
                effective_date=self.issued_at,
                authority=authority,
                memo=memo,
            ):
                raise InvoiceValidationError(
                    "a pago anticipado devengo does not apply to an entrega intracomunitaria exenta "
                    "(LIVA art. 75.Dos, párrafo segundo, excludes art. 25 entregas)",
                )
            if self.payment_status not in _COLLECTED_PAYMENT_STATUSES:
                raise InvoiceValidationError(
                    f"operation_date_role {advance_payment_role.value} requires a collected payment_status "
                    "(PAID or PARTIALLY_PAID); LIVA art. 75.Dos devengues on actual cobro",
                )
            if write_admission:
                raise_first_rule_finding(
                    (
                        advance_payment_collection_finding(
                            advance_role=True,
                            fully_collected=self.payment_status is PaymentStatus.PAID,
                        ),
                    )
                )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_oss_ioss_axes(self) -> Self:
        """Validate structural pairing of optional OSS/IOSS projection axes."""
        has_oss_line_rate = any(line.oss_rate_kind is not None for line in self.lines)
        axis_flags = (self.oss_ioss_regime is None, self.oss_transaction_kind is None)
        if axis_flags != (False, False):
            if (axis_flags, has_oss_line_rate) == ((True, True), True):
                raise invoice_rule_refusal(
                    InvoiceRuleFinding(
                        InvoiceRuleFindingCode.LINE_OSS_RATE_KIND_REFUSED,
                        "oss_rate_kind requires invoice-level OSS/IOSS axes",
                        ("lines",),
                    )
                )
            normalization.raise_first_invoice_violation(
                (
                    (
                        axis_flags not in ((True, True), (False, False)),
                        "oss_ioss_regime and oss_transaction_kind must be supplied together",
                    ),
                ),
            )
        return self

    def _validate_oss_ioss_axes_governed(
        self,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> None:
        """Validate optional OSS/IOSS projection axes against the pinned registry."""
        if self.oss_ioss_regime is None or self.oss_transaction_kind is None:
            return
        from ..calculations.registry.authority import PinnedAuthorityOperation

        if not isinstance(authority, PinnedAuthorityOperation):
            raise RegistryValidationError(
                "invoice OSS/IOSS validation requires a generation-pinned authority operation",
            )
        effective = self.operation_date or self.issued_at
        try:
            transaction_kind = resolve_transaction_kind_catalogue(
                effective,
                operation=authority,
            ).require(self.oss_transaction_kind)
        except IvaValidationError as exc:
            raise InvoiceValidationError("oss_transaction_kind must be declared by the facts registry") from exc
        try:
            catalogue = resolve_oss_ioss_regime_catalogue(
                effective_date=effective,
                authority=authority,
            )
            regime = catalogue.require(self.oss_ioss_regime)
        except RegistryValidationError as exc:
            raise InvoiceValidationError("oss_ioss_regime must be declared by the facts registry") from exc
        normalization.raise_first_invoice_violation(
            (
                (
                    self.kind is not InvoiceKind.ISSUED,
                    "OSS/IOSS invoice projection only applies to issued invoices",
                ),
                (
                    self.counterparty_eu_member_state_for(authority, memo=memo) is None,
                    "OSS/IOSS invoice projection requires an EU destination member state",
                ),
                (
                    transaction_kind.value not in catalogue.transaction_kinds_for(regime),
                    "oss_transaction_kind is not valid for the supplied oss_ioss_regime",
                ),
            ),
        )

    def counterparty_eu_member_state_for(
        self,
        authority: GovernedFactSource,
        *,
        memo: GovernedValidationMemo | None = None,
    ) -> EUMemberState | None:
        """Return the substrate-typed ``EUMemberState`` for the counterparty under ``authority``."""
        selected = require_explicit_authority(authority, subject="EU member-state catalogue")
        effective = self.operation_date or self.issued_at
        if not answer_once(
            is_eu_member_state_code,
            self.counterparty_country,
            effective_date=effective,
            authority=selected,
            memo=memo,
        ):
            return None
        return answer_once(
            require_eu_member_state,
            self.counterparty_country,
            effective_date=effective,
            authority=selected,
            memo=memo,
        )

    @property
    def counterparty_eu_member_state(self) -> EUMemberState | None:
        """Return the substrate-typed EUMemberState for the counterparty, or ``None`` for non-EU."""
        selected = require_governed_fact_authority(None, subject="EU member-state catalogue")
        return self.counterparty_eu_member_state_for(selected)

    def validate_governed_facts(
        self,
        authority: GovernedFactSource,
        *,
        memo: GovernedValidationMemo | None = None,
        write_admission: bool = False,
    ) -> Self:
        """Validate this invoice and its children against ``authority``."""
        selected = require_explicit_authority(authority, subject="Invoice")
        with invoice_validation_pass(selected, memo=memo) as active_memo:
            if self.business_premises_lease is not None:
                self.business_premises_lease.validate_governed_facts(selected)
            # A line's registry check reads only these two tokens, so equal lines share it.
            for line in {(line.iva_rate, line.oss_rate_kind): line for line in self.lines}.values():
                line.validate_governed_facts(selected, memo=active_memo)
            updates = validate_invoice_enum_fields(
                vars(self),
                issued_at=self.issued_at,
                authority=selected,
                memo=active_memo,
            )
            if self.counterparty_tax_id is not None:
                checked_tax_id = normalization.validate_counterparty_tax_id_field(
                    self.counterparty_tax_id,
                    country=self.counterparty_country,
                    authority=selected,
                    memo=active_memo,
                )
                if checked_tax_id != self.counterparty_tax_id:
                    updates["counterparty_tax_id"] = checked_tax_id
                if self.counterparty_identification_state is None:
                    derived_state = normalization.printed_identification_state(
                        checked_tax_id,
                        authority=selected,
                        memo=active_memo,
                    )
                    if derived_state is not None:
                        updates["counterparty_identification_state"] = derived_state
            current = self.model_copy(update=updates) if updates else self
            current._validate_totals_and_exempt_invariants_direct()
            current._validate_dispatch_member_state_governed(authority=selected, memo=active_memo)
            current._validate_line_rates_were_in_force_governed(authority=selected, memo=active_memo)
            current._validate_nonnumeric_totals_governed(authority=selected, memo=active_memo)
            current._validate_invoice_class_consistency_governed(authority=selected, memo=active_memo)
            current._validate_intracommunity_acquirer_identification_governed(authority=selected, memo=active_memo)
            current._validate_operation_date_consistency_governed(
                authority=selected,
                memo=active_memo,
                write_admission=write_admission,
            )
            current._validate_oss_ioss_axes_governed(authority=selected, memo=active_memo)
            if write_admission:
                current._validate_rectification_fact_coherence_governed(authority=selected, memo=active_memo)
                current._validate_rectification_election_coherence_governed(authority=selected, memo=active_memo)
                current._validate_m349_clave_names_another_member_state_governed(authority=selected, memo=active_memo)
                current._validate_m349_clave_agrees_with_the_iva_category_governed(
                    authority=selected,
                    memo=active_memo,
                )
        _VALIDATED_INVOICES[id(current)] = current
        return current


def _invoice_governed_defaults(authority: GovernedFactSource) -> dict[str, object]:
    """Supply governed default fields for newly constructed/loaded invoices."""
    return {"invoice_class": default_invoice_class(authority=authority)}


#: Every invoice instance that passed governed validation, by identity, for as long as it lives.
_VALIDATED_INVOICES: WeakValueDictionary[int, Invoice] = WeakValueDictionary()


def create_invoice_line(
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    **fields: object,
) -> InvoiceLine:
    """Construct and govern-validate one :class:`InvoiceLine` against ``authority``."""
    selected = require_explicit_authority(authority, subject="create_invoice_line")
    line = InvoiceLine.model_validate(fields)
    return line.validate_governed_facts(selected, memo=memo)


def load_invoice_line(
    data: object,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    strict: bool | None = None,
) -> InvoiceLine:
    """Hydrate and govern-validate one :class:`InvoiceLine` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_invoice_line")
    line = InvoiceLine.model_validate(data, strict=strict)
    return line.validate_governed_facts(selected, memo=memo)


def validate_invoice_line(
    line: InvoiceLine,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> InvoiceLine:
    """Govern-validate one already-constructed :class:`InvoiceLine` against ``authority``."""
    selected = require_explicit_authority(authority, subject="validate_invoice_line")
    return line.validate_governed_facts(selected, memo=memo)


def load_invoice(
    data: object,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    authenticated_stored_read: bool = False,
    write_admission: bool = False,
    strict: bool | None = None,
) -> Invoice:
    """Hydrate and govern-validate one :class:`Invoice` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_invoice")
    with invoice_validation_pass(selected, memo=memo) as active_memo:
        payload = (
            fill_governed_defaults(
                STR_KEYED_MAPPING_ADAPTER.validate_python(data),
                authority=selected,
                defaults=_invoice_governed_defaults,
            )
            if isinstance(data, Mapping)
            else data
        )
        extra = invoice_validation_context(active_memo)
        if authenticated_stored_read:
            extra[_AUTHENTICATED_STORED_READ_KEY] = AUTHENTICATED_STORED_READ
        invoice = Invoice.model_validate(
            payload,
            strict=strict,
            context=authority_context(selected, extra=extra),
        )
        return validate_invoice(
            invoice,
            authority=selected,
            memo=active_memo,
            write_admission=write_admission,
        )


def load_invoice_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    authenticated_stored_read: bool = False,
    write_admission: bool = False,
    strict: bool | None = None,
) -> Invoice:
    """Hydrate one JSON-encoded :class:`Invoice` and govern-validate it against ``authority``."""
    import json

    selected = require_explicit_authority(authority, subject="load_invoice_json")
    raw_obj: object = json.loads(payload)
    return load_invoice(
        raw_obj,
        authority=selected,
        memo=memo,
        authenticated_stored_read=authenticated_stored_read,
        write_admission=write_admission,
        strict=strict,
    )


def validate_invoice(
    invoice: Invoice,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    write_admission: bool = False,
) -> Invoice:
    """Govern-validate one :class:`Invoice` against ``authority``."""
    selected = require_explicit_authority(authority, subject="validate_invoice")
    return invoice.validate_governed_facts(
        selected,
        memo=memo,
        write_admission=write_admission,
    )


def validated_invoice(
    invoice: Invoice,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> Invoice:
    """Return ``invoice`` when this instance passed governed validation, else validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject="validated_invoice")
    if _VALIDATED_INVOICES.get(id(invoice)) is invoice:
        return invoice
    return validate_invoice(invoice, authority=selected, memo=memo)


def _normalise_linked_transaction_ids(value: object) -> tuple[str, ...]:
    """Deduplicate-preserve-order and validate the shape of linked transaction IDs."""
    normalization.raise_first_invoice_violation(
        (
            (
                isinstance(value, str | bytes),
                "linked_transaction_ids must be a sequence of IDs, not a single string",
            ),
            (not isinstance(value, Iterable), "linked_transaction_ids must be iterable"),
        ),
    )
    seen: dict[str, None] = {}
    for item in OBJECT_TUPLE_ADAPTER.validate_python(value):
        text = normalization.require_invoice_text(item, "each linked_transaction_id must be a string")
        normalized = text.strip().lower()
        normalization.raise_first_invoice_violation(
            (
                (
                    not _is_hex_digest(normalized, length=64),
                    "each linked_transaction_id must be a 64-character lowercase hex digest",
                ),
            ),
        )
        seen.setdefault(normalized, None)
    return tuple(seen.keys())


def _is_hex_digest(value: str, *, length: int) -> bool:
    return len(value) == length and all(char in "0123456789abcdef" for char in value)
