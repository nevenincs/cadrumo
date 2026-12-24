"""Immutable invoice catalogues and authenticated stored catalogue reads."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, ValuesView
from types import MappingProxyType
from typing import Final, Self, final

from pydantic import (
    BaseModel,
    Field,
    SkipValidation,
    ValidationError,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.type_adapters import OBJECT_TUPLE_ADAPTER, STR_KEYED_MAPPING_ADAPTER
from ..calculations.registry.governed_fact_boundary import (
    GovernedValidationMemo,
    authority_context,
    authority_from_context,
    require_explicit_authority,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..iva.schema import InvoiceKind
from .errors import InvoiceValidationError
from .models import (
    AUTHENTICATED_STORED_READ,
    Invoice,
    load_invoice,
    validate_invoice,
    validated_invoice,
)
from .rule_findings import refusal_causes
from .validation_pass import invoice_validation_pass


def refusal_naming_invoice(
    invoice_id: str | None,
    error: InvoiceValidationError | ValidationError,
    *,
    field: str | None = None,
) -> InvoiceValidationError:
    """Return the refusal of one invoice's validation with that invoice and its field named in its context.

    A validator's refusal crosses pydantic as the cause of a ``ValidationError``;
    it is recovered so its own class, words and context survive. The field is
    the one the refusal states, else where pydantic located the failure,
    qualified by ``field`` where the caller met it inside the invoice (one of
    its lines). The caller raises the result ``from`` the original.
    """
    causes, located = refusal_causes(error)
    cause = next((item for item in causes if isinstance(item, InvoiceValidationError)), None)
    stated = dict(cause.context or {}) if cause is not None else {}
    named: dict[str, object] = {} if invoice_id is None else {"invoice_id": invoice_id}
    named.update(stated)
    where = _refusal_field(stated.get("field"), field, located)
    if where is not None:
        named["field"] = where
    if cause is None:
        return InvoiceValidationError("an invoice record failed validation", context=named)
    return type(cause)(
        str(cause) or None,
        context=named,
        translated_message=cause.translated_message,
    )


def _refusal_field(stated: object, outer: str | None, located: tuple[str, ...]) -> str | None:
    """The field a refusal concerns, qualified by where the caller met it."""
    inner = str(stated) if stated is not None else (",".join(dict.fromkeys(located)) or None)
    if outer is None:
        return inner
    return outer if inner is None else f"{outer}.{inner}"


def _catalogue_invoice(
    item: object,
    *,
    json_mode: bool,
    authority: GovernedFactSource | None,
) -> Invoice:
    """Admit one catalogue member, deferring governed validation to the catalogue pass.

    A validated instance joins as it stands. A raw payload is hydrated only
    under the authority its decode context carries, and refused without one.
    """
    if isinstance(item, Invoice):
        return item
    if authority is None:
        raise InvoiceValidationError("an invoice catalogue payload member requires the authority of its decode context")
    return _hydrate_catalogue_invoice(item, json_mode=json_mode, authority=authority)


def _hydrate_catalogue_invoice(item: object, *, json_mode: bool, authority: GovernedFactSource) -> Invoice:
    ctx = authority_context(authority)
    if json_mode:
        return Invoice.model_validate_json(json.dumps(item), context=ctx)
    return Invoice.model_validate(item, context=ctx)


class InvoiceCatalogue(BaseModel):
    """Immutable invoice catalogue keyed by ``invoice_id``."""

    model_config = STRICT_FROZEN_CONFIG

    # Every member is validated before the field sees it: the input coercion
    # validates each payload, and an instance is admitted as it stands only when
    # it passed validation itself. Pydantic re-runs a model's validators on an
    # instance handed to a model-typed field, which validated every decoded
    # invoice a second time whenever invoices were gathered into a catalogue.
    invoices: Mapping[str, SkipValidation[Invoice]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_catalogue_input(cls, data: object, info: ValidationInfo) -> object:
        """Accept a catalogue, its canonical payload, or an iterable of invoices.

        A mapping arrives here as one of two things: the canonical serialized
        payload, which carries its entries under ``invoices``, or the field
        kwargs of a direct construction, which for a catalogue with no entries
        is empty. A NON-EMPTY mapping with no ``invoices`` key is neither. It
        is a catalogue serialized without its wrapper -- a shape nothing in
        this codebase writes -- and it is refused rather than wrapped: wrapping
        promotes an arbitrary mapping into a catalogue whose keys no writer
        ever established to be invoice ids, and the resulting record is
        indistinguishable afterwards from one that was written correctly.
        """
        if isinstance(data, cls):
            return data
        if isinstance(data, Mapping):
            payload = STR_KEYED_MAPPING_ADAPTER.validate_python(data)
            if payload and "invoices" not in payload:
                raise InvoiceValidationError(
                    "invoice catalogue payload must carry its entries under the 'invoices' key; "
                    f"got a bare mapping of {len(payload)} top-level entries",
                )
            members = payload.get("invoices")
            authority = authority_from_context(info.context)
            if isinstance(members, Mapping):
                json_mode = info.mode == "json"
                payload = {
                    **payload,
                    "invoices": {
                        key: _catalogue_invoice(
                            value,
                            json_mode=json_mode,
                            authority=authority,
                        )
                        for key, value in STR_KEYED_MAPPING_ADAPTER.validate_python(members).items()
                    },
                }
            return payload
        if isinstance(data, Iterable) and not isinstance(data, str | bytes):
            authority = authority_from_context(info.context)
            invoices: dict[str, Invoice] = {}
            for item in OBJECT_TUPLE_ADAPTER.validate_python(data):
                invoice = _catalogue_invoice(
                    item,
                    json_mode=info.mode == "json",
                    authority=authority,
                )
                if invoice.invoice_id in invoices:
                    raise InvoiceValidationError(f"duplicate invoice_id: {invoice.invoice_id}")
                invoices[invoice.invoice_id] = invoice
            return {"invoices": invoices}
        return data

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_mapping_keys(self) -> Self:
        for key, invoice in self.invoices.items():
            if not isinstance(invoice, Invoice):
                raise InvoiceValidationError(f"catalogue member {key!r} is not an invoice")
            if key != invoice.invoice_id:
                raise InvoiceValidationError(f"catalogue key {key!r} does not match invoice_id {invoice.invoice_id!r}")
        return self

    @field_validator("invoices")
    @classmethod
    def _freeze_invoices(cls, value: Mapping[str, Invoice]) -> Mapping[str, Invoice]:
        return MappingProxyType(dict(value))

    @field_serializer("invoices")
    def _serialize_invoices(self, value: Mapping[str, Invoice]) -> dict[str, Invoice]:
        return dict(value)

    def validate_governed_facts(
        self,
        authority: GovernedFactSource,
        *,
        memo: GovernedValidationMemo | None = None,
        write_admission: bool = False,
    ) -> Self:
        """Share one memoised validation pass across every catalogue invoice against ``authority``."""
        selected = require_explicit_authority(authority, subject="InvoiceCatalogue")
        with invoice_validation_pass(selected, memo=memo) as active_memo:
            validated: dict[str, Invoice] = {}
            for key, invoice in self.invoices.items():
                try:
                    validated[key] = (
                        validate_invoice(invoice, authority=selected, memo=active_memo, write_admission=True)
                        if write_admission
                        else validated_invoice(invoice, authority=selected, memo=active_memo)
                    )
                except (InvoiceValidationError, ValidationError) as exc:
                    raise refusal_naming_invoice(key, exc) from exc
        if all(validated[key] is invoice for key, invoice in self.invoices.items()):
            return self
        return self.model_copy(update={"invoices": MappingProxyType(validated)})

    def __len__(self) -> int:
        """Return the number of invoices in the catalogue."""
        return len(self.invoices)

    def __contains__(self, invoice_id: object) -> bool:
        """Return whether the catalogue contains ``invoice_id``."""
        if isinstance(invoice_id, Invoice):
            return invoice_id.invoice_id in self.invoices
        if isinstance(invoice_id, str):
            return invoice_id in self.invoices
        return False

    def get(self, invoice_id: str) -> Invoice | None:
        """Fetch one invoice by ID if present.

        Args:
            invoice_id: Stable invoice identifier.

        Returns:
            The matching :class:`Invoice`, or ``None`` when absent.
        """
        return self.invoices.get(invoice_id)

    def values(self) -> ValuesView[Invoice]:
        """Return a live view over every catalogue :class:`Invoice` record."""
        return self.invoices.values()


_INVOICE_KIND_TOKENS: Final[frozenset[str]] = frozenset(member.value for member in InvoiceKind)
_TAX_ID_FIELDS: Final = ("counterparty_tax_id", "collected_on_behalf_of_tax_id")


@final
class StoredInvoiceCatalogue:
    """The invoices of an authenticated current-schema catalogue, validated as they are read.

    Built only by :func:`decode_authenticated_invoice_catalogue`, after the
    secure store has decrypted and authenticated the catalogue in the same
    call and confirmed it was written under the current schema version. The
    records stay as their decoded JSON objects until a read asks for one, so
    a read pays only for the invoices it returns. Each invoice handed out is
    validated then with every check a full read applies -- types, field
    constraints, the dated registry vocabulary and rules, the totals -- except
    re-deriving its stored id, which the store's authentication already
    proves. :class:`InvoiceCatalogue` remains the form every write, import and
    calculation path reads.

    This is read-only. Nothing here can be saved: the repository's write
    methods take an :class:`InvoiceCatalogue` and read the stored catalogue
    through full validation.
    """

    __slots__ = ("_authority", "_records")

    def __init__(
        self,
        records: Mapping[str, Mapping[str, object]],
        *,
        authority: GovernedFactSource,
        _authenticated: object = None,
    ) -> None:
        """Hold ``records``; only :func:`decode_authenticated_invoice_catalogue` may construct one."""
        if _authenticated is not AUTHENTICATED_STORED_READ:
            raise TypeError("a StoredInvoiceCatalogue is built only by decode_authenticated_invoice_catalogue")
        self._authority = require_explicit_authority(authority, subject="StoredInvoiceCatalogue")
        self._records: Mapping[str, Mapping[str, object]] = MappingProxyType(dict(records))

    def __len__(self) -> int:
        """Return the number of stored invoices."""
        return len(self._records)

    def __contains__(self, invoice_id: object) -> bool:
        """Return whether ``invoice_id`` keys a stored invoice."""
        return isinstance(invoice_id, str) and invoice_id in self._records

    def invoice_ids(self) -> tuple[str, ...]:
        """Return every stored invoice id in catalogue order, validating none of them."""
        return tuple(self._records)

    def attributed_bucket_ids(self) -> frozenset[str]:
        """Return every profile bucket a stored invoice is attributed to.

        Read from the stored field without validating the invoice, so a
        foreign record is refused even by a read that never returns it.

        Raises:
            InvoiceValidationError: A stored ``bucket_id`` is not text.
        """
        attributed: set[str] = set()
        for record in self._records.values():
            value = record.get("bucket_id")
            if value is None:
                continue
            if not isinstance(value, str):
                raise InvoiceValidationError("a stored invoice bucket_id must be a string")
            text = value.strip()
            if text:
                attributed.add(text)
        return frozenset(attributed)

    def get(
        self,
        invoice_id: str,
        *,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> Invoice | None:
        """Validate and return one stored invoice, or ``None`` when no record has that id.

        ``memo`` is the caller's validation pass, so invoices read one by one
        within it ask each registry question once, as :meth:`values` does.
        """
        record = self._records.get(invoice_id)
        if record is None:
            return None
        return _validate_stored_invoice(invoice_id, record, authority=authority, memo=memo)

    def values_or_refused(
        self,
        *,
        kind: InvoiceKind | None = None,
        authority: GovernedFactSource,
        memo: GovernedValidationMemo | None = None,
    ) -> Mapping[str, Invoice | None]:
        """Validate the stored invoices as :meth:`values` does, by id, with ``None`` for each one refused.

        For a read that counts what it could not take instead of refusing whole.
        A caller reading several batches passes the ``memo`` of its own pass, so
        the registry answers the batches share are read once.
        """
        answered: dict[str, Invoice | None] = {}
        with invoice_validation_pass(authority, memo=memo) as active_memo:
            for invoice_id, record in self._records_of(kind):
                if not _tax_ids_are_text(record):
                    answered[invoice_id] = None
                    continue
                try:
                    invoice = _validate_stored_invoice(invoice_id, record, authority=authority, memo=active_memo)
                except InvoiceValidationError:
                    answered[invoice_id] = None
                    continue
                if kind is None or invoice.kind is kind:
                    answered[invoice_id] = invoice
        return answered

    def _records_of(self, kind: InvoiceKind | None) -> Iterator[tuple[str, Mapping[str, object]]]:
        """Yield the records in catalogue order, passing over one whose stored kind is another valid kind."""
        for invoice_id, record in self._records.items():
            stored_kind = record.get("kind")
            if (
                kind is not None
                and isinstance(stored_kind, str)
                and stored_kind in _INVOICE_KIND_TOKENS
                and stored_kind != kind.value
            ):
                continue
            yield invoice_id, record

    def require(
        self,
        invoice_id: str,
        *,
        authority: GovernedFactSource,
    ) -> Invoice:
        """Validate and return one stored invoice.

        Raises:
            KeyError: No stored record has ``invoice_id``.
        """
        return _validate_stored_invoice(invoice_id, self._records[invoice_id], authority=authority)

    def values(
        self,
        *,
        kind: InvoiceKind | None = None,
        authority: GovernedFactSource,
    ) -> tuple[Invoice, ...]:
        """Validate and return the stored invoices in catalogue order, optionally only those of ``kind``.

        A record whose stored kind is another valid kind is passed over
        without validation. Any other record, including one whose kind is not
        a valid token at all, is validated, so a malformed record refuses the
        read rather than dropping out of a filtered one. Every invoice
        validates inside one memoised registry pass, as a catalogue decode does.
        """
        selected_authority = require_explicit_authority(authority, subject="StoredInvoiceCatalogue.values")
        selected: list[Invoice] = []
        with invoice_validation_pass(selected_authority) as memo:
            for invoice_id, record in self._records_of(kind):
                invoice = _validate_stored_invoice(
                    invoice_id,
                    record,
                    authority=selected_authority,
                    memo=memo,
                )
                if kind is None or invoice.kind is kind:
                    selected.append(invoice)
        return tuple(selected)


def _tax_ids_are_text(record: Mapping[str, object]) -> bool:
    """Whether each tax identifier of a stored record is text or absent.

    The identifier's normaliser takes text only, and fails on anything else with
    an error that is no validation refusal.
    """
    return all(isinstance(record.get(name), str | None) for name in _TAX_ID_FIELDS)


def _validate_stored_invoice(
    invoice_id: str,
    record: Mapping[str, object],
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
) -> Invoice:
    """Validate one authenticated stored record against ``authority`` and check its key."""
    try:
        invoice = load_invoice(
            record,
            authority=authority,
            memo=memo,
            authenticated_stored_read=True,
        )
        if invoice.invoice_id != invoice_id:
            raise InvoiceValidationError(
                f"catalogue key {invoice_id!r} does not match invoice_id {invoice.invoice_id!r}"
            )
    except (InvoiceValidationError, ValidationError) as exc:
        raise refusal_naming_invoice(invoice_id, exc) from exc
    return invoice


def load_invoice_catalogue(
    data: object,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    write_admission: bool = False,
    strict: bool | None = None,
) -> InvoiceCatalogue:
    """Hydrate and govern-validate one :class:`InvoiceCatalogue` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_invoice_catalogue")
    with invoice_validation_pass(selected, memo=memo) as active_memo:
        catalogue = InvoiceCatalogue.model_validate(
            data,
            strict=strict,
            context=authority_context(selected),
        )
        return validate_invoice_catalogue(
            catalogue,
            authority=selected,
            memo=active_memo,
            write_admission=write_admission,
        )


def load_invoice_catalogue_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    write_admission: bool = False,
    strict: bool | None = None,
) -> InvoiceCatalogue:
    """Hydrate one JSON-encoded :class:`InvoiceCatalogue` and govern-validate it against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_invoice_catalogue_json")
    raw_obj: object = json.loads(payload)
    return load_invoice_catalogue(
        raw_obj,
        authority=selected,
        memo=memo,
        write_admission=write_admission,
        strict=strict,
    )


def validate_invoice_catalogue(
    catalogue: InvoiceCatalogue,
    *,
    authority: GovernedFactSource,
    memo: GovernedValidationMemo | None = None,
    write_admission: bool = False,
) -> InvoiceCatalogue:
    """Govern-validate one :class:`InvoiceCatalogue` against ``authority``."""
    selected = require_explicit_authority(authority, subject="validate_invoice_catalogue")
    return catalogue.validate_governed_facts(
        selected,
        memo=memo,
        write_admission=write_admission,
    )


def decode_authenticated_invoice_catalogue(
    records: Mapping[str, Mapping[str, object]],
    *,
    authority: GovernedFactSource,
) -> StoredInvoiceCatalogue:
    """Wrap the invoice records of a catalogue the secure store has just authenticated.

    The one entry point to the trusted read. The invoice catalogue repository
    calls it only from its authenticated read, with the ``invoices`` mapping
    of a catalogue the secure store decrypted, authenticated against its
    namespace, key and schema version, and confirmed current in that same
    call. Passing anything else trusts a record no store authenticated: a
    write, import, edit or intake path constructs :class:`Invoice` or
    :class:`InvoiceCatalogue` directly and keeps full admission.

    Args:
        records: Each stored invoice's decoded JSON object, keyed by invoice id.
        authority: Explicit governed-fact source pinning this authenticated catalogue read.

    Returns:
        A read-only view that validates each invoice as it is read.
    """
    selected = require_explicit_authority(authority, subject="decode_authenticated_invoice_catalogue")
    return StoredInvoiceCatalogue(records, authority=selected, _authenticated=AUTHENTICATED_STORED_READ)
