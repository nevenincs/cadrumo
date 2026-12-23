"""The taxpayer's own bank accounts and their modelo role designations.

An own account is an account the taxpayer holds, as titular or cotitular,
attested when it is entered. The register is the one store of those accounts:
the ledger links transactions to them and every modelo resolves its charge
(domiciliación) and refund (devolución) account from the designations held here.

Identity is a register-assigned ordinal (``acc-01``, ``acc-02``...). It is never
derived from the account number and never reused, so it is safe in command
arguments, receipts and events and stable across golden replays. The account
number is an IBAN when the account has one: an IBAN account outside the SEPA
zone additionally needs its SWIFT-BIC and the full foreign-bank block that the
DR303 cuenta-devolución record carries for ``Marca SEPA = 3``. An account
without an IBAN (a Wise USD or other domestic-number account) is registered by
label and holding alone; it can never be designated for a modelo role, because a
modelo writes an IBAN. The foreign-bank block is given whole (name, address,
city and country together) or not at all.

This module holds the document and its invariants only; it reads no store and
resolves no filing. Every field is financial identity data, so the models hide
rejected input from validation errors and no message names an account number.

See Also:
    :mod:`adapters.persistence.profile.own_accounts`
        FINANCIAL secure-object repository for this document.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated, Final

import pydantic
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from ...core.errors.hierarchy import CadrumoError, CoreValidationError, pydantic_validation_boundary
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.i18n.render import tr
from ...core.iban import BIC_SHAPE_RE, IBAN_SHAPE_RE, iban_mod_97, mask_iban, normalise_iban
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.parsing.codes import IsoCurrencyCode, normalise_iso_4217_currency
from ..iva.sepa_marca import SepaMarca, derive_sepa_marca

OWN_ACCOUNT_REGISTER_SCHEMA_VERSION: Final = "1"
"""Schema version stamped on the register document."""

_OWN_ACCOUNT_ID_PREFIX: Final = "acc-"


class OwnAccountRegisterError(CadrumoError):
    """Raised when the own-account register refuses an operation."""


class OwnAccountRegisterValidationError(OwnAccountRegisterError):
    """Raised when a register document, account or designation fails its invariants.

    A refusal that offends named fields carries one fault per field, each worded
    from its own locale key, beside the words that name them.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        faults: tuple[OwnAccountFieldFault, ...] = (),
    ) -> None:
        """Retain the field faults the refusal names."""
        super().__init__(message, context=context, translated_message=translated_message)
        self.faults = faults


OwnAccountId = Annotated[str, StringConstraints(pattern=r"^acc-[0-9]+$")]
"""Opaque register-assigned ordinal identity of one own account."""


def own_account_id_for(ordinal: int) -> str:
    """Return the identity of the ``ordinal``-th account the register ever assigned."""
    if ordinal < 1:
        raise OwnAccountRegisterValidationError("own account ordinals start at 1")
    return f"{_OWN_ACCOUNT_ID_PREFIX}{ordinal:02d}"


def _ordinal_of(own_account_id: str) -> int:
    return int(own_account_id.removeprefix(_OWN_ACCOUNT_ID_PREFIX))


class OwnAccountHolding(StrEnum):
    """How the taxpayer holds the account; only a holder's account is an own account."""

    TITULAR = "titular"
    COTITULAR = "cotitular"


class OwnAccountRole(StrEnum):
    """The modelo role an account is designated for."""

    CHARGE = "charge"
    """Cuenta de cargo: the account AEAT debits for a domiciliación."""
    REFUND = "refund"
    """Cuenta de devolución: the account AEAT pays a refund into."""


class OwnAccountFaultRule(StrEnum):
    """Each rule an own-account request can break, apart from a field's own validator."""

    LABEL_REQUIRED = "label_required"
    HOLDING_REQUIRED = "holding_required"
    CURRENCY_REQUIRED = "currency_required"
    BANK_BLOCK_INCOMPLETE = "bank_block_incomplete"
    BANK_COUNTRY_NOT_IBAN_COUNTRY = "bank_country_not_iban_country"
    SWIFT_BIC_OUTSIDE_SEPA = "swift_bic_outside_sepa"
    BANK_BLOCK_OUTSIDE_SEPA = "bank_block_outside_sepa"
    CLOSED_BEFORE_OPENED = "closed_before_opened"
    DUPLICATE_IBAN = "duplicate_iban"
    DUPLICATE_LABEL = "duplicate_label"


@dataclass(frozen=True, slots=True)
class OwnAccountFieldFault:
    """One field of an own-account request that breaks a rule, with the rule in words.

    ``key`` is the locale key the rule is worded under and ``message`` is that
    key rendered: a surface shows the rendered words, while a caller that needs
    the rule itself reads the key. The text never carries account material.
    """

    field: str
    key: str
    message: str


_BANK_BLOCK_FIELDS: Final = ("bank_name", "bank_address", "bank_city", "bank_country_code")

_OWN_ACCOUNT_RULE_LOCALE_KEYS: Final[dict[OwnAccountFaultRule, str]] = {
    OwnAccountFaultRule.LABEL_REQUIRED: "transactions.own_account.fault.label_required",
    OwnAccountFaultRule.HOLDING_REQUIRED: "transactions.own_account.fault.holding_required",
    OwnAccountFaultRule.CURRENCY_REQUIRED: "transactions.own_account.fault.currency_required",
    OwnAccountFaultRule.BANK_BLOCK_INCOMPLETE: "transactions.own_account.fault.bank_block_incomplete",
    OwnAccountFaultRule.BANK_COUNTRY_NOT_IBAN_COUNTRY: "transactions.own_account.fault.bank_country_not_iban_country",
    OwnAccountFaultRule.SWIFT_BIC_OUTSIDE_SEPA: "transactions.own_account.fault.swift_bic_outside_sepa",
    OwnAccountFaultRule.BANK_BLOCK_OUTSIDE_SEPA: "transactions.own_account.fault.bank_block_outside_sepa",
    OwnAccountFaultRule.CLOSED_BEFORE_OPENED: "transactions.own_account.fault.closed_before_opened",
    OwnAccountFaultRule.DUPLICATE_IBAN: "transactions.own_account.fault.duplicate_iban",
    OwnAccountFaultRule.DUPLICATE_LABEL: "transactions.own_account.fault.duplicate_label",
}
"""The locale key wording each rule, so no fault carries a message written in code."""

_OWN_ACCOUNT_FIELD_LOCALE_KEYS: Final[dict[str, str]] = {
    "label": "transactions.own_account.fault.field.label",
    "holding": "transactions.own_account.fault.field.holding",
    "iban": "transactions.own_account.fault.field.iban",
    "swift_bic": "transactions.own_account.fault.field.swift_bic",
    "bank_name": "transactions.own_account.fault.field.bank_name",
    "bank_address": "transactions.own_account.fault.field.bank_address",
    "bank_city": "transactions.own_account.fault.field.bank_city",
    "bank_country_code": "transactions.own_account.fault.field.bank_country_code",
    "currency": "transactions.own_account.fault.field.currency",
    "opened_on": "transactions.own_account.fault.field.opened_on",
    "closed_on": "transactions.own_account.fault.field.closed_on",
}
"""The locale key saying what each detail field takes, for a value its own validator refused."""


def own_account_rule_fault(field: str, rule: OwnAccountFaultRule, *, locale: str | None = None) -> OwnAccountFieldFault:
    """Word the rule ``field`` breaks, in ``locale`` or the active output language."""
    key = _OWN_ACCOUNT_RULE_LOCALE_KEYS[rule]
    return OwnAccountFieldFault(field=field, key=key, message=tr(key, locale=locale))


def _duplicate_refusal(message: str, fault: OwnAccountFieldFault) -> OwnAccountRegisterValidationError:
    """Refuse an account the register already holds, naming the field and wording it from its key.

    The words are the ones every own-account details refusal carries, so a
    duplicate reads like the rest; the fault holds no account material.
    """
    return OwnAccountRegisterValidationError(
        message,
        context={"faults": fault.message, "fields": fault.field},
        translated_message="application.ledger.own_account.details_invalid",
        faults=(fault,),
    )


def own_account_field_fault(field: str, *, locale: str | None = None) -> OwnAccountFieldFault:
    """Say what ``field`` takes, for a value the field's own validator refused.

    A field with no key of its own is told the generic rule, so a field added to
    the details model reaches the operator in words before its key is authored.
    """
    key = _OWN_ACCOUNT_FIELD_LOCALE_KEYS.get(field)
    if key is None:
        return OwnAccountFieldFault(
            field=field,
            key="transactions.own_account.fault.field.unstated",
            message=tr("transactions.own_account.fault.field.unstated", locale=locale),
        )
    return OwnAccountFieldFault(field=field, key=key, message=tr(key, locale=locale))


def _cross_field_faults(
    *,
    iban: str,
    swift_bic: str,
    block: Mapping[str, str],
    opened_on: date | None,
    closed_on: date | None,
    locale: str | None = None,
) -> tuple[OwnAccountFieldFault, ...]:
    """Name every field that breaks a rule spanning several fields, given canonical values."""
    faults: list[OwnAccountFieldFault] = []
    named: set[str] = set()

    def add(field: str, rule: OwnAccountFaultRule) -> None:
        if field not in named:
            named.add(field)
            faults.append(own_account_rule_fault(field, rule, locale=locale))

    if any(block.values()):
        for field in _BANK_BLOCK_FIELDS:
            if not block[field]:
                add(field, OwnAccountFaultRule.BANK_BLOCK_INCOMPLETE)
    if iban:
        country = iban[:2]
        if block["bank_country_code"] and block["bank_country_code"] != country:
            add("bank_country_code", OwnAccountFaultRule.BANK_COUNTRY_NOT_IBAN_COUNTRY)
        if derive_sepa_marca(iban=iban, bank_country_code=block["bank_country_code"]) is SepaMarca.RESTO_PAISES:
            if not swift_bic:
                add("swift_bic", OwnAccountFaultRule.SWIFT_BIC_OUTSIDE_SEPA)
            for field in _BANK_BLOCK_FIELDS:
                if not block[field]:
                    add(field, OwnAccountFaultRule.BANK_BLOCK_OUTSIDE_SEPA)
    if opened_on is not None and closed_on is not None and closed_on < opened_on:
        add("closed_on", OwnAccountFaultRule.CLOSED_BEFORE_OPENED)
    return tuple(faults)


def _canonical_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def own_account_detail_faults(
    fields: Mapping[str, object], *, locale: str | None = None
) -> tuple[OwnAccountFieldFault, ...]:
    """Return one fault per offending field of the operator-entered ``fields``; empty when they hold.

    Only the fields given are judged: an absent field is not a fault here, so a
    partial update and a whole add are checked by the same rules. The rules that
    need the stored account (an IBAN or SWIFT-BIC the request leaves unchanged)
    are judged again when the change is applied. Every fault is worded from its
    own locale key, in ``locale`` or the active output language.
    """
    named: dict[str, OwnAccountFieldFault] = {}
    try:
        OwnBankAccountDetails.model_validate({"label": "x", "holding": OwnAccountHolding.TITULAR, **fields})
    except pydantic.ValidationError as error:
        for detail in error.errors():
            if detail["loc"]:
                # One fault per field: a field that breaks several of its own rules is told what it takes.
                named.setdefault(str(detail["loc"][0]), own_account_field_fault(str(detail["loc"][0]), locale=locale))
    field_faults = tuple(named.values())
    faulted = set(named)
    block = {name: _canonical_text(fields.get(name)) for name in _BANK_BLOCK_FIELDS}
    block["bank_country_code"] = block["bank_country_code"].upper()
    opened_on = fields.get("opened_on")
    closed_on = fields.get("closed_on")
    # A rule that needs an IBAN is not judged against one that is itself refused.
    iban = "" if "iban" in faulted else normalise_iban(str(fields.get("iban") or ""))
    cross = _cross_field_faults(
        iban=iban,
        swift_bic=_canonical_text(fields.get("swift_bic")).replace(" ", "").upper(),
        block=block,
        opened_on=opened_on if isinstance(opened_on, date) else None,
        closed_on=closed_on if isinstance(closed_on, date) else None,
        locale=locale,
    )
    return (*field_faults, *(fault for fault in cross if fault.field not in faulted))


class OwnBankAccountDetails(BaseModel):
    """The operator-entered facts of one own account, without its register identity.

    Attributes:
        label: Operator name for the account, shown beside its mask.
        holding: The taxpayer's attested holding of the account.
        iban: Canonical IBAN (uppercase, separator-free, mod-97 verified); empty for an account that has none.
        swift_bic: SWIFT-BIC; required for an IBAN outside the SEPA zone.
        bank_name: Foreign-bank name; the block is given whole or not at all.
        bank_address: Foreign-bank address; the block is given whole or not at all.
        bank_city: Foreign-bank city; the block is given whole or not at all.
        bank_country_code: Foreign-bank country; equals the IBAN country when given.
        currency: ISO 4217 currency the account is held in.
        opened_on: When the account was opened, when known.
        closed_on: When the account was closed; a closed account is kept, not deleted.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    label: str = Field(min_length=1, max_length=128)
    holding: OwnAccountHolding
    iban: str = ""
    swift_bic: str = ""
    bank_name: str = Field(default="", max_length=128)
    bank_address: str = Field(default="", max_length=64)
    bank_city: str = Field(default="", max_length=32)
    bank_country_code: str = ""
    currency: IsoCurrencyCode = DEFAULT_CURRENCY
    opened_on: date | None = None
    closed_on: date | None = None

    @field_validator("label", "bank_name", "bank_address", "bank_city", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("iban", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_iban(cls, value: object) -> object:
        if not isinstance(value, str):
            raise OwnAccountRegisterValidationError("own account iban must be a string")
        canonical = normalise_iban(value)
        if not canonical:
            return canonical
        if not IBAN_SHAPE_RE.match(canonical):
            raise OwnAccountRegisterValidationError("own account iban does not match the ISO 13616 shape")
        if iban_mod_97(canonical) != 1:
            raise OwnAccountRegisterValidationError("own account iban fails the mod-97 check")
        return canonical

    @field_validator("swift_bic", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_bic(cls, value: object) -> object:
        if not isinstance(value, str):
            raise OwnAccountRegisterValidationError("own account swift_bic must be a string")
        canonical = value.replace(" ", "").upper()
        if canonical and not BIC_SHAPE_RE.match(canonical):
            raise OwnAccountRegisterValidationError("own account swift_bic must be 8 or 11 characters per ISO 9362")
        return canonical

    @field_validator("bank_country_code", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_bank_country(cls, value: object) -> object:
        if not isinstance(value, str):
            raise OwnAccountRegisterValidationError("own account bank_country_code must be a string")
        canonical = value.strip().upper()
        if canonical and (len(canonical) != 2 or not canonical.isascii() or not canonical.isalpha()):
            raise OwnAccountRegisterValidationError("own account bank_country_code must be ISO 3166-1 alpha-2")
        return canonical

    @field_validator("currency", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_currency(cls, value: object) -> object:
        try:
            return normalise_iso_4217_currency(value)
        except CoreValidationError as exc:
            raise OwnAccountRegisterValidationError(str(exc)) from exc

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _bank_block_invariants(self) -> OwnBankAccountDetails:
        faults = _cross_field_faults(
            iban=self.iban,
            swift_bic=self.swift_bic,
            block={name: getattr(self, name) for name in _BANK_BLOCK_FIELDS},
            opened_on=self.opened_on,
            closed_on=self.closed_on,
        )
        if faults:
            raise OwnAccountRegisterValidationError("; ".join(fault.message for fault in faults))
        return self

    @property
    def has_iban(self) -> bool:
        """Whether the account has an IBAN; only such an account can be designated for a modelo role."""
        return bool(self.iban)

    @property
    def country_code(self) -> str:
        """The account country: the IBAN's ISO 3166-1 prefix, else the foreign bank's; empty when neither is known."""
        return self.iban[:2] or self.bank_country_code

    @property
    def sepa_marca(self) -> SepaMarca | None:
        """The DR303 ``Marca SEPA`` the account country derives; ``None`` when the account has no country."""
        if not self.country_code:
            return None
        return derive_sepa_marca(iban=self.iban or None, bank_country_code=self.bank_country_code)

    @property
    def masked_iban(self) -> str:
        """The operator-facing mask: country code and last four characters; empty without an IBAN."""
        return mask_iban(self.iban) if self.iban else ""

    def open_on(self, day: date) -> bool:
        """Whether the account can be used on ``day``: opened by then and not yet closed."""
        if self.opened_on is not None and day < self.opened_on:
            return False
        return self.closed_on is None or day <= self.closed_on


class OwnBankAccount(OwnBankAccountDetails):
    """One own account with its register-assigned identity."""

    own_account_id: OwnAccountId

    def with_details(self, details: OwnBankAccountDetails) -> OwnBankAccount:
        """Return this account with ``details`` replacing every operator-entered fact."""
        return OwnBankAccount.model_validate({**_detail_fields(details), "own_account_id": self.own_account_id})


def _detail_fields(details: OwnBankAccountDetails) -> dict[str, object]:
    return {name: getattr(details, name) for name in OwnBankAccountDetails.model_fields}


class OwnAccountDesignation(BaseModel):
    """One role designation: the account a role resolves to, for one modelo or for all.

    ``modelo`` ``None`` is the ALL scope. A modelo-scoped designation wins over
    the ALL designation of the same role.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    role: OwnAccountRole
    modelo: Modelo | None = None
    own_account_id: OwnAccountId

    @property
    def key(self) -> tuple[OwnAccountRole, str | None]:
        """The designation key ``(role, modelo)``; unique within the register."""
        return (self.role, None if self.modelo is None else self.modelo.value)


def _label_key(label: str) -> str:
    """The form in which two labels are the same label."""
    return " ".join(label.casefold().split())


class OwnAccountRegister(BaseModel):
    """Encrypted register document: the taxpayer's own accounts and their designations.

    ``last_ordinal`` is the highest ordinal ever assigned, so an identity is
    never handed out twice even after its account is removed.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    schema_version: str = OWN_ACCOUNT_REGISTER_SCHEMA_VERSION
    last_ordinal: int = Field(default=0, ge=0)
    accounts: tuple[OwnBankAccount, ...] = ()
    designations: tuple[OwnAccountDesignation, ...] = ()

    @field_validator("schema_version")
    @classmethod
    @pydantic_validation_boundary
    def _schema_version_supported(cls, value: str) -> str:
        if value != OWN_ACCOUNT_REGISTER_SCHEMA_VERSION:
            raise OwnAccountRegisterValidationError(f"unsupported own-account register schema_version {value!r}")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _register_invariants(self) -> OwnAccountRegister:
        ids = [account.own_account_id for account in self.accounts]
        if len(ids) != len(set(ids)):
            raise OwnAccountRegisterValidationError("register carries a repeated own_account_id")
        if any(_ordinal_of(account_id) > self.last_ordinal for account_id in ids):
            raise OwnAccountRegisterValidationError("register carries an own_account_id beyond its last ordinal")
        ibans = [account.iban for account in self.accounts if account.iban]
        if len(ibans) != len(set(ibans)):
            raise OwnAccountRegisterValidationError("register carries the same account number twice")
        labels = [_label_key(account.label) for account in self.accounts if not account.iban]
        if len(labels) != len(set(labels)):
            raise OwnAccountRegisterValidationError(
                "register carries the same label twice for accounts without an IBAN"
            )
        self._validate_designations(frozenset(ids))
        return self

    def _validate_designations(self, account_ids: frozenset[OwnAccountId]) -> None:
        """Require one designation per role/scope and only registered account identities."""
        keys = [designation.key for designation in self.designations]
        if len(keys) != len(set(keys)):
            raise OwnAccountRegisterValidationError("register carries two designations for one role and scope")
        unknown = sorted({designation.own_account_id for designation in self.designations} - account_ids)
        if unknown:
            raise OwnAccountRegisterValidationError(f"designations name unregistered accounts: {unknown}")
        without_iban = sorted(
            {d.own_account_id for d in self.designations if not self.account(d.own_account_id).has_iban}
        )
        if without_iban:
            raise OwnAccountRegisterValidationError(
                f"designations name accounts without an IBAN, which a modelo cannot use: {without_iban}",
            )

    def next_account_id(self) -> str:
        """The identity the next added account receives."""
        return own_account_id_for(self.last_ordinal + 1)

    def account(self, own_account_id: str) -> OwnBankAccount:
        """Return the account ``own_account_id`` or refuse."""
        for account in self.accounts:
            if account.own_account_id == own_account_id:
                return account
        raise OwnAccountRegisterValidationError(f"own account {own_account_id!r} is not registered")

    def distinct_names(self) -> dict[OwnAccountId, str]:
        """Name each account so that no two accounts read alike, by account identity.

        An account whose label no other account has is named by its label. Accounts
        that share one are told apart by their masked numbers, and by their register
        identity when even the masks agree.
        """
        labels = Counter(_label_key(account.label) for account in self.accounts)
        masked = {
            account.own_account_id: (
                f"{account.label} ({account.masked_iban})"
                if labels[_label_key(account.label)] > 1 and account.has_iban
                else account.label
            )
            for account in self.accounts
        }
        names = Counter(_label_key(name) for name in masked.values())
        return {
            account_id: name if names[_label_key(name)] == 1 else f"{name} {account_id}"
            for account_id, name in masked.items()
        }

    def designated(self, role: OwnAccountRole, modelo: Modelo) -> OwnBankAccount | None:
        """Resolve ``role`` for ``modelo``: its scoped designation, else the ALL one, else ``None``."""
        scoped = {designation.key: designation for designation in self.designations}
        designation = scoped.get((role, modelo.value)) or scoped.get((role, None))
        return None if designation is None else self.account(designation.own_account_id)

    def designations_of(self, own_account_id: str) -> tuple[OwnAccountDesignation, ...]:
        """The designations that name ``own_account_id``."""
        return tuple(d for d in self.designations if d.own_account_id == own_account_id)

    def _require_distinct(self, details: OwnBankAccountDetails, *, replacing: str | None = None) -> None:
        """Refuse a duplicate: by IBAN when ``details`` has one, else by label among accounts without an IBAN."""
        others = [account for account in self.accounts if account.own_account_id != replacing]
        if details.iban:
            if any(account.iban == details.iban for account in others):
                raise _duplicate_refusal(
                    "the same account number is already registered",
                    own_account_rule_fault("iban", OwnAccountFaultRule.DUPLICATE_IBAN),
                )
        elif any(not account.iban and _label_key(account.label) == _label_key(details.label) for account in others):
            raise _duplicate_refusal(
                "an account without an IBAN already has the same label; give the account number or another label",
                own_account_rule_fault("label", OwnAccountFaultRule.DUPLICATE_LABEL),
            )

    def with_new_account(self, details: OwnBankAccountDetails) -> OwnAccountRegister:
        """Return a register with ``details`` added under the next ordinal identity."""
        self._require_distinct(details)
        account = OwnBankAccount.model_validate({**_detail_fields(details), "own_account_id": self.next_account_id()})
        return self._replace(last_ordinal=self.last_ordinal + 1, accounts=(*self.accounts, account))

    def with_updated_account(self, own_account_id: str, details: OwnBankAccountDetails) -> OwnAccountRegister:
        """Return a register with the operator-entered facts of ``own_account_id`` replaced."""
        current = self.account(own_account_id)
        self._require_distinct(details, replacing=own_account_id)
        return self._replace(
            accounts=tuple(
                current.with_details(details) if account is current else account for account in self.accounts
            ),
        )

    def with_closed_account(self, own_account_id: str, closed_on: date) -> OwnAccountRegister:
        """Return a register with ``own_account_id`` closed on ``closed_on``."""
        current = self.account(own_account_id)
        if current.closed_on is not None:
            raise OwnAccountRegisterValidationError(f"own account {own_account_id!r} is already closed")
        closed = OwnBankAccountDetails.model_validate({**_detail_fields(current), "closed_on": closed_on})
        return self.with_updated_account(own_account_id, closed)

    def without_account(self, own_account_id: str) -> OwnAccountRegister:
        """Return a register without ``own_account_id``; a designated account is refused.

        The caller refuses removal of an account that transactions reference; such
        an account is closed instead.
        """
        current = self.account(own_account_id)
        if self.designations_of(own_account_id):
            raise OwnAccountRegisterValidationError(
                f"own account {own_account_id!r} is designated for a role; redesignate before removing it",
            )
        return self._replace(accounts=tuple(account for account in self.accounts if account is not current))

    def with_designation(self, designation: OwnAccountDesignation) -> OwnAccountRegister:
        """Return a register where ``designation`` replaces any earlier one for its role and scope."""
        if not self.account(designation.own_account_id).has_iban:
            raise OwnAccountRegisterValidationError(
                f"own account {designation.own_account_id!r} has no IBAN, which a modelo cannot use",
            )
        kept = tuple(existing for existing in self.designations if existing.key != designation.key)
        return self._replace(designations=(*kept, designation))

    def without_designation(self, role: OwnAccountRole, modelo: Modelo | None) -> OwnAccountRegister:
        """Return a register without the designation for ``role`` and ``modelo``; an absent one is refused."""
        key = (role, None if modelo is None else modelo.value)
        kept = tuple(existing for existing in self.designations if existing.key != key)
        if len(kept) == len(self.designations):
            raise OwnAccountRegisterValidationError("no designation exists for that role and scope")
        return self._replace(designations=kept)

    def _replace(
        self,
        *,
        last_ordinal: int | None = None,
        accounts: tuple[OwnBankAccount, ...] | None = None,
        designations: tuple[OwnAccountDesignation, ...] | None = None,
    ) -> OwnAccountRegister:
        # Rebuilt through the constructor, not model_copy, so every invariant reruns.
        return OwnAccountRegister(
            last_ordinal=self.last_ordinal if last_ordinal is None else last_ordinal,
            accounts=self.accounts if accounts is None else accounts,
            designations=self.designations if designations is None else designations,
        )


__all__ = [
    "OWN_ACCOUNT_REGISTER_SCHEMA_VERSION",
    "OwnAccountDesignation",
    "OwnAccountFaultRule",
    "OwnAccountFieldFault",
    "OwnAccountHolding",
    "OwnAccountId",
    "OwnAccountRegister",
    "OwnAccountRegisterError",
    "OwnAccountRegisterValidationError",
    "OwnAccountRole",
    "OwnBankAccount",
    "OwnBankAccountDetails",
    "own_account_detail_faults",
    "own_account_field_fault",
    "own_account_id_for",
    "own_account_rule_fault",
]
