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
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, Self, final, override
from weakref import WeakValueDictionary

from pydantic import (
    BaseModel,
    Field,
    ModelWrapValidatorHandler,
    ValidationInfo,
    field_validator,
    model_validator,
)

from cadrumo.domain.calculations.registry.governed_fact_scope import require_governed_fact_authority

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
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ..calculations.registry.eu_member_state_goods_only import resolve_goods_only_identification
from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.invoice_legal_classification import (
    InvoiceLegalClassificationCatalogue,
    resolve_invoice_legal_classification_catalogue,
)
from ..calculations.registry.iva_category_catalogue import require_iva_category, resolve_iva_category_catalogue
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
from .business_premises import BusinessPremisesLease, normalise_legacy_business_premises_lease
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
from .payload_normalisation import normalise_invoice_enum_fields, normalise_invoice_string_fields
from .rectification_period import (
    issuer_minoracion_regularisation_period_outside_window,
    recipient_increase_period_outside_window,
)
from .rule_findings import (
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


def _reads_authenticated_record(info: ValidationInfo) -> bool:
    """Return whether this validation decodes a record the store authenticated."""
    return info.context is AUTHENTICATED_STORED_READ


@final
class _InvoiceWriteAdmission:
    """Validation context naming an invoice a write path is about to persist.

    Passed only where an operator's facts become a stored invoice: the
    catalogue's construction authority and its edit. Under it the rules that
    were tightened after records could already be stored are asked as well.
    Every other validation -- a catalogue decoded from the store on any read
    or write path, a link update that changes no invoice fact -- hydrates a
    record written under the earlier rule, so the operator can still open it,
    and the edit that corrects it, rather than finding the catalogue locked.
    Downstream consumers refuse such a record where its facts would be used.
    """

    __slots__ = ()


INVOICE_WRITE_ADMISSION: Final = _InvoiceWriteAdmission()


def _admits_written_record(info: ValidationInfo) -> bool:
    """Return whether this validation admits facts a write path is about to persist."""
    return info.context is INVOICE_WRITE_ADMISSION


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


def invoice_class_findings(
    *,
    invoice_class: InvoiceClass,
    kind: InvoiceKind | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    category: IvaCategory | None,
    tax_id_missing: bool,
    effective_date: date,
    authority: GovernedFactSource,
) -> tuple[InvoiceRuleFinding, ...]:
    """Answer the invoice-class axis under the supplied authority, as the invoice itself is refused."""
    return invoice_class_rule_findings(
        rectificativa=invoice_class
        == answer_once(
            invoice_class_rectificativa,
            authority=authority,
        ),
        simplificada=invoice_class
        == answer_once(
            invoice_class_simplificada,
            authority=authority,
        ),
        issued=None if kind is None else kind is InvoiceKind.ISSUED,
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        intra_community_supply=category
        == answer_once_per_edition(
            IVA_CATEGORY_FACTS,
            require_iva_category,
            "intra_community_supply",
            effective_date=effective_date,
            authority=authority,
        ),
        tax_id_missing=tax_id_missing,
        category_mandates_tax_id=category
        in answer_once_per_edition(
            SIMPLIFICADA_TAX_ID_FACTS,
            simplificada_mandatory_tax_id_categories,
            effective_date=effective_date,
            authority=authority,
        ),
        category_value=getattr(category, "value", ""),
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
        """Coerce JSON-decoded strings into their strict pydantic types."""
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            return data
        payload = STR_KEYED_MAPPING_ADAPTER.validate_python(data)
        for key in ("quantity", "unit_price", "subtotal", "iva_amount"):
            if key in payload:
                payload[key] = coerce_decimal(payload[key])
        if "iva_rate" in payload and isinstance(payload["iva_rate"], str):
            payload["iva_rate"] = answer_once(
                resolve_iva_rate_token,
                payload["iva_rate"],
                today_madrid(),
                authority=require_governed_fact_authority(None, subject="IVA rate-slot catalogue"),
            )
        if "oss_rate_kind" in payload and isinstance(payload["oss_rate_kind"], str):
            stripped = payload["oss_rate_kind"].strip()
            payload["oss_rate_kind"] = (
                answer_once(
                    require_iva_rate_kind,
                    stripped,
                    effective_date=today_madrid(),
                    authority=require_governed_fact_authority(None, subject="IVA rate-kind catalogue"),
                )
                if stripped
                else None
            )
        return payload

    @field_validator("oss_rate_kind")
    @classmethod
    @pydantic_validation_boundary
    def _validate_oss_rate_kind(cls, value: IvaRateKind | None) -> IvaRateKind | None:
        """Refuse an OSS/IOSS rate tier absent from the IVA facts catalogue."""
        if value is None:
            return None
        return answer_once(
            require_iva_rate_kind,
            value,
            effective_date=today_madrid(),
            authority=require_governed_fact_authority(None, subject="IVA rate-kind catalogue"),
        )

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
    invoice_class: InvoiceClass = Field(default_factory=default_invoice_class)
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
    def _normalize_business_premises_lease_wire_value(cls, value: object) -> object:
        """Rehydrate the nested family from its secure-object JSON mapping."""
        if value is None or isinstance(value, BusinessPremisesLease):
            return value
        if isinstance(value, Mapping):
            return BusinessPremisesLease.model_validate(STR_KEYED_MAPPING_ADAPTER.validate_python(value))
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
        """
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            return data
        payload = STR_KEYED_MAPPING_ADAPTER.validate_python(data)
        identify: Callable[[dict[str, object]], dict[str, object]] = (
            normalization.default_absent_counterparty_tax_id
            if _reads_authenticated_record(info)
            else lambda payload: normalization.derive_invoice_id_when_complete(
                payload,
                derive_invoice_id=derive_invoice_id,
            )
        )
        # Typed explicitly: the tuple mixes named normalisers with two lambdas,
        # and without a declared element type the lambda parameters and the
        # loop variable all read as unknown.
        normalisers: tuple[Callable[[dict[str, object]], dict[str, object]], ...] = (
            normalization.normalise_invoice_dates,
            lambda payload: normalise_invoice_enum_fields(
                payload,
                authority=require_governed_fact_authority(None, subject="invoice enum catalogues"),
            ),
            normalise_invoice_string_fields,
            normalise_legacy_business_premises_lease,
            lambda payload: normalization.normalise_invoice_counterparty(
                payload,
                authority=require_governed_fact_authority(None, subject="invoice counterparty identification"),
            ),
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

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_dispatch_member_state_on_the_operation_date(self) -> Self:
        """Admit the dispatch state only where the dated EU catalogue declares it."""
        if self.dispatch_member_state is not None:
            require_eu_member_state(
                self.dispatch_member_state,
                effective_date=self.operation_date or self.issued_at,
                authority=require_governed_fact_authority(None, subject="require eu member state"),
            )
        return self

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

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_line_rates_were_in_force(self) -> Self:
        """Refuse a line naming a rate the statute did not offer on the devengo date.

        The invoice is the first object that knows WHEN the operation happened,
        so it is the first that can ask whether each line's rate was legally
        available. The question is live because the taxonomy carries the RD-ley
        4/2024 food rates: 2 % and 4 % were both correct super-reducido rates in
        late 2024, so a slot cannot be checked against its tier alone, and a
        2025 invoice claiming 2 % is naming a rate already withdrawn.

        Checked against the operation date when one is recorded and the issue
        date otherwise -- RD 1619/2012 art. 6.1.i records the operation date
        precisely when it differs from expedition, and both readings are the
        LIVA art. 75 devengo date the rate binds to (art. 90.Dos).
        """
        devengo_date = self.operation_date or self.issued_at
        for line in self.lines:
            try:
                rate = answer_once_per_edition(
                    IVA_RATE_SLOT_FACTS,
                    iva_rate_percentage,
                    line.iva_rate,
                    devengo_date,
                    authority=require_governed_fact_authority(None, subject="IVA rate-slot catalogue"),
                )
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
            finding = line_iva_finding(line.subtotal, line.iva_amount, rate)
            if finding is not None and not answer_once_per_edition(
                IVA_RATE_SLOT_FACTS,
                iva_rate_slot_is_published,
                line.iva_rate,
                devengo_date,
                authority=require_governed_fact_authority(None, subject="IVA rate-slot catalogue"),
            ):
                # The rate is only the nearest edition, so a differing cuota is not shown wrong.
                finding = rate_refusal_finding(line.iva_rate, devengo_date, coverage_gap=True)
            raise_first_figure_finding((finding,))
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_totals_and_exempt_invariants(self) -> Self:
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
        devengo_date = self.operation_date or self.issued_at
        all_non_numeric = all(
            answer_once_per_edition(
                IVA_RATE_SLOT_FACTS,
                iva_rate_percentage,
                line.iva_rate,
                devengo_date,
                authority=require_governed_fact_authority(None, subject="IVA rate-slot catalogue"),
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
        return self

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

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_invoice_class_consistency(self) -> Self:
        """Enforce the RD 1619/2012 art. 6.1 invoice-class axis.

        A rectificativa is coupled to two facts art. 6.1 makes mandatory only
        for that class: a specific issuing series (art. 6.1.a.2.º) and the
        invoice it corrects (LIVA art. 89 requires a rectificativa to
        rectify a named prior invoice). Neither field is meaningful outside
        that class, so both are refused on any other one -- a stray
        ``rectifies_invoice_number`` on an ordinaria would silently assert a
        correction the invoice's own class denies.

        A factura simplificada's counterparty tax id is optional under art. 6
        UNLESS one of the three art. 6.1.d cases this table can read from the
        invoice's own data applies: an entrega intracomunitaria exenta (case
        1.º) or an operation where the destinatario is the sujeto pasivo
        (case 2.º, ``domestic_reverse_charge``). Case 3.º -- a domestic
        operation where the issuer is established in the territorio de
        aplicación del impuesto -- is NOT modelled here: this record carries
        no field stating where its issuer is established, so it is a declared
        gap rather than a guessed default. An ordinaria or rectificativa keeps
        the tax id mandatory unconditionally, unchanged from before this
        class axis existed.

        The simplificada relief applies to the ISSUED side only.
        :attr:`counterparty_tax_id` names a different party depending on
        :attr:`kind`: on an ISSUED invoice it is the destinatario's NIF --
        the fact art. 6.1.d's three cases actually govern -- but on a
        RECEIVED invoice it is the ISSUER's OWN identification, which
        art. 6.1.d's opening clause (and art. 7.1.d for a simplificada
        specifically) keeps mandatory regardless of class. A received
        simplificada with no supplier NIF is not a relieved case 3.º
        scenario; it is a document missing its own issuer's identity, so
        the relief must never fire for :attr:`kind` ``RECEIVED``.

        An entrega intracomunitaria exenta is refused for the simplified class outright,
        independent of the tax id question above: RD 1619/2012 art. 4.4.a)
        forbids a factura simplificada for this category altogether, so a
        document naming this category must never carry this class at all --
        it is not merely a case where the tax id relief does not apply. Art. 4
        also carries amount-based eligibility (the 400 EUR general and 3.000
        EUR sector-specific ceilings) and a closed sector list neither this
        record nor any field on it can express; that axis is a declared,
        documented gap, not modelled here or anywhere on this class.
        """
        raise_first_rule_finding(
            invoice_class_findings(
                invoice_class=self.invoice_class,
                kind=self.kind,
                series=self.series,
                rectifies_invoice_number=self.rectifies_invoice_number,
                category=self.iva_category,
                tax_id_missing=self.counterparty_tax_id is None,
                effective_date=self.issued_at,
                authority=require_governed_fact_authority(None, subject="invoice class applicability"),
            )
        )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_rectification_fact_coherence(self, info: ValidationInfo) -> Self:
        """Refuse rectification facts the document cannot be stating.

        The four facts answer questions only a factura rectificativa raises --
        which of RD 1619/2012 art. 15.5's two readings its figures carry, on
        which LIVA art. 80 or art. 89 ground, in which direction, and when the
        recipient received it -- so on any other class each one asserts a
        correction the invoice's own class denies, exactly as a stray
        ``rectifies_invoice_number`` does in
        :meth:`_validate_invoice_class_consistency`.

        ``document_received_on`` is narrower still. It records the RECIPIENT's
        reception, which LIVA art. 114.Dos makes the period of most
        received-side rectifications, and :attr:`kind` decides who the
        recipient is: on a RECEIVED invoice it is the filer, on an ISSUED one
        it is the counterparty, whose reception this record never observed. A
        date on an issued rectificativa would therefore manufacture the one
        fact art. 24.1 RIVA makes the issuer prove by remittance. And a
        reception before :attr:`issued_at` is not a tight window, it is
        impossible: the document cannot arrive before it exists.

        A rectificativa that states NONE of the facts is admitted, which is
        the point of recording them as four optional facts rather than one
        required group. The person records the document as it reaches them and
        completes it afterwards; the Modelo 303 declaration is what refuses,
        naming each absent fact for the invoice's side
        (:func:`~cadrumo.domain.invoices.rectification.missing_rectification_facts`).
        Nothing is defaulted on the way.

        Scoped to write admission (:data:`INVOICE_WRITE_ADMISSION`) for the
        reason :meth:`_validate_m349_clave_agrees_with_the_iva_category`
        states. No record stored before these fields existed can carry one, so
        nothing is stranded today; the gate is what keeps a record written by a
        path these rules later tighten openable by the edit that corrects it,
        instead of locking the catalogue that holds it.
        """
        if not _admits_written_record(info):
            return self
        rectificativa = self.invoice_class == answer_once_per_edition(
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            invoice_class_rectificativa,
            effective_date=self.issued_at,
            authority=require_governed_fact_authority(None, subject="invoice legal-classification catalogue"),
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
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_rectification_election_coherence(self, info: ValidationInfo) -> Self:
        """Refuse an election the law gives the other side or the other direction.

        LIVA art. 89.Cinco hands the issuer two elections, art. 114.Dos.1.º
        hands the recipient one, and each answers a question only one side and
        one direction asks. An issuer's minoración route recorded on a received
        invoice, or a recipient's elected period recorded against an aumento
        the record calls a minoración, asserts a choice the law never offered.

        It also refuses an elected period outside the window its own route
        allows: art. 89.Cinco letter b) bounds the issuer's regularisation at
        one year from the rectification, and art. 114.Dos.1.º bounds the
        recipient's elected period at four years, or one where the ground sits
        outside art. 80. Both durations are dated registry facts.

        Scoped to write admission (:data:`INVOICE_WRITE_ADMISSION`) like the
        rectification facts above and for the same reason: a record written
        before a window moved stays openable by the edit that corrects it.
        """
        if not _admits_written_record(info) or not self._states_an_election():
            return self
        raise_first_rule_finding(
            rectification_election_rule_findings(
                issued=self.kind is InvoiceKind.ISSUED,
                state=self._rectification_election_state(
                    authority=require_governed_fact_authority(None, subject="invoice rectification election"),
                ),
            )
        )
        return self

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

    def _rectification_election_state(self, *, authority: GovernedFactSource) -> RectificationElectionState:
        """Resolve the dated answers the election rules need, through fact 0141 and the window facts."""
        catalogue = answer_once_per_edition(
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            resolve_invoice_legal_classification_catalogue,
            effective_date=self.issued_at,
            authority=authority,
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
            period_outside_window=self._elected_period_outside_window(catalogue, authority=authority),
        )

    def _stated_fields(self, *field_names: str) -> tuple[str, ...]:
        """The named fields this record carries, in the order given."""
        return tuple(field_name for field_name in field_names if getattr(self, field_name) is not None)

    def _elected_period_outside_window(
        self,
        catalogue: InvoiceLegalClassificationCatalogue,
        *,
        authority: GovernedFactSource,
    ) -> str | None:
        """The first elected period field whose own legal window excludes it, if any."""
        windows = answer_once_per_edition(
            RECTIFICATION_WINDOW_FACTS,
            resolve_rectification_period_windows,
            effective_date=self.issued_at,
            authority=authority,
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

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_intracommunity_acquirer_identification(self) -> Self:
        """Refuse an entrega intracomunitaria exenta to a Spanish-IDENTIFIED acquirer.

        RD 1619/2012 art. 6.1.d requires the invoice state "el Número de
        Identificación Fiscal ... atribuido por la Administración ... de otro
        Estado miembro", and LIVA art. 25 exempts on that identification. A
        counterparty purchasing under a Spanish IVA identification therefore
        contradicts the declared category outright, and the contradiction is
        what this refuses.

        It reads the identification and NOT
        :attr:`counterparty_country`, which is an address. The two diverge in
        real trade, and keying this on the address refused a supply art. 25
        exempts: a Spanish-established acquirer holding a French IVA number is
        an intra-community acquirer, and could not previously be recorded at
        all. Establishment is a question about where a party IS, and it does
        not answer this one.

        ABSENT identification is NOT refused here. It is not a contradiction --
        it is a fact not yet recorded, and inferring it from the address is the
        substitution this whole field exists to remove. The aggregation gate
        withholds such a row with a resolvable review item naming the fact to
        supply, which is where an unanswered question belongs.

        Deliberately not an EU-membership check: Northern Ireland (``XI``) and
        a non-EU destination are both legitimate declared facts a later
        M349/export classification decides between; this guard only refuses the
        one identification the category can never legitimately name.
        """
        intra_community_supply = answer_once_per_edition(
            IVA_CATEGORY_FACTS,
            require_iva_category,
            "intra_community_supply",
            effective_date=self.issued_at,
            authority=require_governed_fact_authority(None, subject="IVA category catalogue"),
        )
        if self.iva_category == intra_community_supply and (
            self.counterparty_identification_state
            == answer_once(
                spanish_eu_member_state,
                authority=require_governed_fact_authority(None, subject="EU member-state catalogue"),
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
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_m349_clave_names_another_member_state(self, info: ValidationInfo) -> Self:
        """Refuse a Modelo 349 clave de operación unless the counterparty belongs to another Member State.

        Every clave this record carries is a letter of the declaración
        recapitulativa, which RIVA art. 79 confines to intra-community
        operations with operators of another Member State, and every operator
        row it produces carries the "NIF OPERADOR COMUNITARIO" -- the IVA
        number another Member State attributed to the counterparty. The
        exemptions and place-of-supply rules those letters report key on the
        same fact: an entrega intracomunitaria is exempt when the acquirer is
        identified in another Member State (LIVA art. 25), and a service reaches
        the 349 because art. 69 locates it where a business recipient
        established in another Member State is, against the art. 72 reading for
        a supply made inside Spain.

        Two typed facts can place the counterparty in another Member State: the
        Member State its printed IVA number identifies it in, and the country it
        is established in, both read against fact 0131 on the supply's date. An
        identification in another Member State answers the question whatever the
        address says -- a British-addressed acquirer holding a French number is
        still the acquirer the 349 reports. A Spanish identification never does,
        whatever the address: it names a domestic operator. With no
        identification, the establishment answers, and Spain is not another
        Member State. When neither fact places the party in another Member State
        the clave is refused rather than the missing identification being
        assumed, because the record would report to VIES an operation no other
        Member State can match.

        Scoped to write admission for the reason
        :meth:`_validate_m349_clave_agrees_with_the_iva_category` gives: a
        contradicting record may already be stored, and it must stay readable to
        be corrected.
        """
        operation_type = self.operation_type
        if operation_type is None or not _admits_written_record(info):
            return self
        spain = answer_once(
            spanish_eu_member_state,
            authority=require_governed_fact_authority(None, subject="EU member-state catalogue"),
        )
        identification = self.counterparty_identification_state
        if identification is not None:
            if identification != spain:
                return self._m349_clave_reaches_the_identification(operation_type, identification)
        elif (established := self.counterparty_eu_member_state) is not None and established != spain:
            return self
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
        self, operation_type: IntracomOperationType, identification: EUMemberState
    ) -> Self:
        """Refuse a service clave for an identification the intra-community rules reach for goods only.

        The Protocolo sobre Irlanda/Irlanda del Norte, art. 8, keeps the Union
        IVA rules applying in Northern Ireland to goods and not to services, and
        the Modelo 349 instructions follow it: an ``XI`` number reports entregas
        and adquisiciones of goods, while the service claves ``S`` and ``I`` do
        not admit it. Which identifications and claves those are is the
        registry's dated fact, read on the supply's date.
        """
        goods_only = resolve_goods_only_identification(effective_date=self.operation_date or self.issued_at)
        if goods_only.admits(identification, operation_type.value):
            return self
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

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_m349_clave_agrees_with_the_iva_category(self, info: ValidationInfo) -> Self:
        """Refuse a Modelo 349 clave de operación that contradicts the IVA category.

        The two fields are independent inputs that decide the same operation's
        fate in two different declarations, and
        :func:`~cadrumo.application.invoices.source_observations.intracommunity_clave`
        returns a stated clave verbatim, checking only that the letter is
        reachable from the invoice's direction. So an invoice could carry
        ``domestic_general`` -- settling cuota repercutida in Modelo 303 -- and
        clave ``S``, which reports the same base to VIES as a prestación
        intracomunitaria de servicios. RIVA art. 79 admits only the
        intra-community operations to the declaración recapitulativa, so that
        pair files one operation twice and incompatibly; one of the two
        declarations is necessarily false.

        The pairing is not restated here. The diseño de registro defines each
        letter as a named operation (position 133, "CLAVE DE OPERACIÓN"), and
        the registry carries that reading as fact 0084's
        ``category_for_operation_type`` entries -- the same fact the derivation
        in the other direction reads, so the two cannot disagree.

        A clave the fact declares NO category for is not refused, which bounds
        this rule to the five the fact maps. For ``R``, ``D`` and ``C`` that
        silence is meaningful rather than missing: they report movements under
        acuerdos de ventas de bienes en consigna -- a transferencia, a
        devolución, and a sustitución del destinatario. LIVA art. 9 bis.Dos
        places the entrega and its exemption at the later moment the acquirer
        takes the power of disposal, so the movement these letters report is
        not an entrega and has no IVA treatment to agree with.

        For ``M`` and ``H`` the silence is a real gap rather than a boundary.
        The diseño defines both as "Entregas intracomunitarias de bienes
        posteriores a una importación exenta" (LIVA art. 27.12º, ``H`` by a
        representante fiscal under art. 86.Tres), so each contradicts a
        domestic category exactly as ``E`` does -- but declaring a category for
        them changes what the clave-only derivation stores on a record, which is
        a registry decision rather than one this validator may take. The
        boundary is pinned by a test rather than left to be rediscovered.

        An ABSENT category is likewise not refused. It is an unrecorded fact
        rather than a contradiction, and the clave already supplies the
        treatment through that same mapping.

        Scoped to write admission (:data:`INVOICE_WRITE_ADMISSION`), which
        covers both the creation and the edit path, for the reason the pagos
        anticipados rule states: the two fields were independent before this
        rule, so a contradicting pair may already be stored, and
        :class:`~cadrumo.domain.invoices.catalogue.StoredInvoiceCatalogue`
        validates each record as it is READ. Refusing on hydration would strand
        exactly the records that need correcting -- the operator could not open
        one to fix it. So such a record still hydrates, and
        :func:`~cadrumo.application.invoices.source_observations.intracommunity_clave`
        refuses to DECLARE it, which keeps the incoherent filing from being
        produced without making the record unreachable.
        """
        operation_type = self.operation_type
        if operation_type is None or self.iva_category is None or not _admits_written_record(info):
            return self
        catalogue = resolve_iva_category_catalogue(
            effective_date=self.operation_date or self.issued_at,
            authority=require_governed_fact_authority(None, subject="resolve iva category catalogue"),
        )
        declared = catalogue.category_for_operation_type(operation_type.value)
        if declared is None or declared == self.iva_category:
            return self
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
    def _validate_operation_date_consistency(self, info: ValidationInfo) -> Self:
        """Enforce the LIVA art. 75 devengo-date axis art. 6.1.i lets an invoice state.

        ``operation_date`` and ``operation_date_role`` travel together: a date
        with no stated role would leave a reader guessing which of art. 6.1.i's
        two clauses it answers, and a role with no date states nothing.

        A pago anticipado devengo (the advance-payment role, LIVA
        art. 75.Dos) requires money to have actually been received -- "el
        cobro total o parcial del precio" -- so it is refused against a
        ``payment_status`` that states none was. It is also refused outright
        on ``INTRA_COMMUNITY_SUPPLY``: art. 75.Dos, párrafo segundo, excludes
        "las entregas de bienes comprendidas en el artículo 25" from the
        pagos-anticipados rule, so that category always devengues under
        art. 75.Uno.8.º regardless of any advance received.

        Write admission (:data:`INVOICE_WRITE_ADMISSION`) further requires
        the price to be collected in full. The advance devengues only "por
        los importes efectivamente percibidos", and one invoice carries one
        devengo date, so a partly collected price would file the whole base
        in the advance's period. A record stored before this rule still
        hydrates, so the operator can open and correct it; aggregation
        refuses to attribute it.
        """
        raise_first_rule_finding(
            (
                operation_date_role_finding(
                    date_stated=self.operation_date is not None,
                    role_stated=self.operation_date_role is not None,
                ),
            )
        )
        advance_payment_role = answer_once(
            advance_payment_received_role,
            authority=require_governed_fact_authority(None, subject="invoice legal-classification catalogue"),
        )
        if self.operation_date_role == advance_payment_role:
            if self.iva_category == answer_once_per_edition(
                IVA_CATEGORY_FACTS,
                require_iva_category,
                "intra_community_supply",
                effective_date=self.issued_at,
                authority=require_governed_fact_authority(None, subject="IVA category catalogue"),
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
            if _admits_written_record(info):
                raise_first_rule_finding(
                    (
                        advance_payment_collection_finding(
                            advance_role=True,
                            fully_collected=self.payment_status is PaymentStatus.PAID,
                        ),
                    )
                )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_oss_ioss_axes(self) -> Self:
        """Validate the optional OSS/IOSS projection axes used by Modelo 369."""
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
        operation = require_governed_fact_authority(None, subject="invoice OSS/IOSS validation")
        from ..calculations.registry.authority import PinnedAuthorityOperation

        if not isinstance(operation, PinnedAuthorityOperation):
            raise RegistryValidationError(
                "invoice OSS/IOSS validation requires a generation-pinned authority operation",
            )
        try:
            transaction_kind = resolve_transaction_kind_catalogue(
                self.operation_date or self.issued_at,
                operation=operation,
            ).require(self.oss_transaction_kind)
        except IvaValidationError as exc:
            raise InvoiceValidationError("oss_transaction_kind must be declared by the facts registry") from exc
        try:
            catalogue = resolve_oss_ioss_regime_catalogue(
                effective_date=self.operation_date or self.issued_at,
                authority=operation,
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
                    self.counterparty_eu_member_state is None,
                    "OSS/IOSS invoice projection requires an EU destination member state",
                ),
                (
                    transaction_kind.value not in catalogue.transaction_kinds_for(regime),
                    "oss_transaction_kind is not valid for the supplied oss_ioss_regime",
                ),
            ),
        )
        return self

    @property
    def counterparty_eu_member_state(self) -> EUMemberState | None:
        """Return the substrate-typed EUMemberState for the counterparty, or ``None`` for non-EU.

        :attr:`counterparty_country` carries the raw uppercase ISO-3166-1
        alpha-2 code (validated at construction time). This typed
        accessor lets downstream consumers (Modelo 369 OSS bindings,
        intra-community classification, OSS classifier dispatch) work with a
        registry-projected token without a per-call lowercase / membership
        check. It is anchored to the dated EU member-state fact 0131.
        """
        # The supply's own date selects the membership edition: the LIVA art. 75
        # devengo when stated, else the issue date, as the OSS projection below does.
        if not is_eu_member_state_code(
            self.counterparty_country,
            effective_date=self.operation_date or self.issued_at,
        ):
            return None
        return require_eu_member_state(self.counterparty_country)

    # Declared last on purpose: pydantic nests wrap and after validators in
    # declaration order, so the last one encloses every other validator.
    @model_validator(mode="wrap")
    @classmethod
    def _validate_in_one_pass(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        """Answer each registry question once while this invoice validates."""
        with invoice_validation_pass():
            invoice = handler(data)
        _VALIDATED_INVOICES[id(invoice)] = invoice
        return invoice


#: Every invoice instance that passed validation, by identity, for as long as it lives.
_VALIDATED_INVOICES: WeakValueDictionary[int, Invoice] = WeakValueDictionary()


def validated_invoice(invoice: Invoice) -> Invoice:
    """Return ``invoice`` when this instance passed validation, else validate it again.

    An invoice built by ``model_copy`` never ran the model's validators, so a
    catalogue admits it only after running them.
    """
    return invoice if _VALIDATED_INVOICES.get(id(invoice)) is invoice else Invoice.model_validate(invoice)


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
