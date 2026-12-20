"""The own-account operation: request shape per action, masked results and action semantics.

The register logic itself is the real domain document; only its encrypted store is
replaced by an in-memory holder that applies changes exactly as the guarded store
does (load, apply, keep the result). The encrypted store and the supervised
execution are proven in the persistence roundtrip and executor conformance tests.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Generator, Iterable
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast, get_args, override
from uuid import UUID

import pydantic
import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.errors.error_codes import resolve_error_message
from ....core.i18n.render import tr
from ....core.operations import OperationEffect, OperationFrontendProjection, profile_operation_subject
from ....core.request_faults import request_faults
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.own_accounts import (
    OwnAccountHolding,
    OwnAccountRegister,
    OwnAccountRegisterValidationError,
    OwnAccountRole,
)
from ....domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...operations.access_resolution import (
    OperationAccessContext,
    ResolvedOperationAccess,
    resolve_operation_access,
)
from ...operations.error_detail import build_operation_error_detail
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ...operations.registry import OperationRegistry
from ..own_account_operation import (
    LedgerOwnAccountExecutor,
    LedgerOwnAccountRequest,
    LedgerOwnAccountResult,
    OwnAccountAction,
    apply_own_account_request,
    build_ledger_own_account_definition,
    build_ledger_own_account_registration,
)
from ..own_account_ports import OwnAccountRepositoryProtocol
from ..transaction_repository import bind_transaction_catalogue_repository_factory
from .in_memory_plain_counts import InMemoryPlainCounts

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_PROFILE = UUID("7a1c0e52-3b64-4d85-9e96-0acc00000a01")
_DESTINATION = UUID("7a1c0e52-3b64-4d85-9e96-0acc00000a02")
_ES_IBAN = "ES9121000418450200051332"
_ES_IBAN_2 = "ES7921000813610123456789"
_READS = ("list", "show")
_ACTION_FIELDS: dict[str, dict[str, object]] = {
    "add": {"label": "synthetic account", "holding": OwnAccountHolding.TITULAR, "iban": _ES_IBAN, "currency": "EUR"},
    "list": {},
    "show": {"own_account_id": "acc-01"},
    "update": {"own_account_id": "acc-01", "label": "renamed"},
    "close": {"own_account_id": "acc-01", "closed_on": date(2026, 6, 30)},
    "remove": {"own_account_id": "acc-01"},
    "designate": {"own_account_id": "acc-01", "role": OwnAccountRole.CHARGE},
    "undesignate": {"role": OwnAccountRole.CHARGE},
}
"""One well-formed request for every action the operation declares."""
_CHANGES = tuple(sorted(set(_ACTION_FIELDS) - set(_READS)))


class _Register:
    """In-memory holder with the guarded store's load/apply/keep contract."""

    def __init__(self) -> None:
        self.document = OwnAccountRegister()

    def load(self) -> OwnAccountRegister:
        return self.document

    def mutate(self, change: Callable[[OwnAccountRegister], OwnAccountRegister]) -> OwnAccountRegister:
        self.document = change(self.document)
        return self.document


class _Catalogue(InMemoryPlainCounts):
    def __init__(self, catalogue: TransactionCatalogue) -> None:
        self._catalogue = catalogue

    @property
    def bucket_id(self) -> str:
        return str(_PROFILE)

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        return True

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return self._catalogue

    @override
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        raise AssertionError(f"own-account removal reads the account index, not {start}..{end}")

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        raise AssertionError(f"own-account removal reads the account index, not {list(transaction_ids)}")

    @override
    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        raise AssertionError(f"own-account removal reads the account index, not {start}..{end}")

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        raise AssertionError(f"own-account actions never write the catalogue ({len(catalogue.transactions)} rows)")


@contextmanager
def _transactions(*transactions: Transaction, authority: GovernedFactSource) -> Generator[None]:
    catalogue = TransactionCatalogue.from_transactions(transactions, authority=authority)

    def factory(*, bucket_id: str) -> TransactionCatalogueRepositoryProtocol:
        assert bucket_id == str(_PROFILE)
        return _Catalogue(catalogue)

    with bind_transaction_catalogue_repository_factory(factory):
        yield


def _request(action: str, **fields: object) -> LedgerOwnAccountRequest:
    return LedgerOwnAccountRequest.model_validate({"profile_id": _PROFILE, "action": action, **fields})


def _apply(
    register: _Register, action: str, *, authority: PinnedAuthorityOperation, **fields: object
) -> LedgerOwnAccountResult:
    with _transactions(authority=authority):
        return apply_own_account_request(
            _request(action, **fields), bucket_id=str(_PROFILE), repository=register, authority=authority
        )


def _add(
    register: _Register, iban: str = _ES_IBAN, label: str = "synthetic account", *, authority: PinnedAuthorityOperation
) -> LedgerOwnAccountResult:
    return _apply(
        register, "add", label=label, holding=OwnAccountHolding.TITULAR, iban=iban, currency="EUR", authority=authority
    )


def _add_without_iban(
    register: _Register, label: str = "Wise USD", *, authority: PinnedAuthorityOperation
) -> LedgerOwnAccountResult:
    return _apply(register, "add", label=label, holding=OwnAccountHolding.TITULAR, currency="USD", authority=authority)


def _unused_repository(*, bucket_id: str) -> OwnAccountRepositoryProtocol:
    raise AssertionError(f"unexpected repository access for {bucket_id}")


def test_the_public_schemas_bind_and_round_trip(operation: PinnedAuthorityOperation) -> None:
    definition = build_ledger_own_account_definition(_unused_repository)
    registration = build_ledger_own_account_registration(definition)
    assert registration.contract.definition_id == definition.definition_id == "ledger.own_account"

    request = _request("add", label="synthetic", holding=OwnAccountHolding.TITULAR, iban=_ES_IBAN, currency="EUR")
    assert LedgerOwnAccountRequest.model_validate_json(request.model_dump_json()) == request
    result = _add(_Register(), authority=operation)
    assert LedgerOwnAccountResult.model_validate_json(result.model_dump_json()) == result


def test_an_add_without_a_label_holding_or_currency_names_each_field_and_words_it_from_its_key() -> None:
    with pytest.raises(pydantic.ValidationError) as caught:
        _request("add")

    faults = request_faults(caught.value)
    assert [fault.location for fault in faults] == [("label",), ("holding",), ("currency",)]
    assert [fault.message for fault in faults] == [
        tr("transactions.own_account.fault.label_required"),
        tr("transactions.own_account.fault.holding_required"),
        tr("transactions.own_account.fault.currency_required"),
    ]
    assert [fault.type for fault in faults] == ["own_account_fault"] * 3


def test_an_add_with_an_iban_but_no_currency_is_refused_for_the_currency() -> None:
    """A Spanish IBAN can hold a euro or a foreign-currency account, so its country states no currency."""
    with pytest.raises(pydantic.ValidationError) as caught:
        _request("add", label="synthetic", holding=OwnAccountHolding.TITULAR, iban=_ES_IBAN)

    assert [fault.location for fault in request_faults(caught.value)] == [("currency",)]


@pytest.mark.parametrize(
    ("action", "fields", "reason"),
    [
        ("show", {}, "requires account id"),
        ("list", {"own_account_id": "acc-01"}, "takes no account id"),
        ("close", {"own_account_id": "acc-01"}, "closed_on"),
        ("update", {"own_account_id": "acc-01"}, "at least one detail"),
        ("designate", {"own_account_id": "acc-01"}, "role and modelo"),
        ("show", {"own_account_id": "acc-01", "iban": _ES_IBAN}, "takes no account details"),
        ("undesignate", {"role": OwnAccountRole.CHARGE, "own_account_id": "acc-01"}, "takes no account id"),
    ],
)
def test_each_action_admits_only_its_own_fields(action: str, fields: dict[str, object], reason: str) -> None:
    with pytest.raises(pydantic.ValidationError, match=reason) as caught:
        _request(action, **fields)

    assert _ES_IBAN not in str(caught.value)


def test_add_assigns_the_next_id_and_publishes_only_the_mask(operation: PinnedAuthorityOperation) -> None:
    register = _Register()

    result = _add(register, authority=operation)

    assert result.changed is True
    assert result.own_account_id == "acc-01"
    (account,) = result.accounts
    assert account.masked_iban == "ES ···· 1332"
    assert account.sepa_marca == "1"
    serialized = result.model_dump_json()
    assert _ES_IBAN not in serialized
    assert _ES_IBAN[4:-4] not in serialized
    assert register.document.account("acc-01").iban == _ES_IBAN


def test_invalid_details_refuse_at_the_request_with_the_field_and_no_account_material(
    operation: PinnedAuthorityOperation,
) -> None:
    register = _Register()

    with pytest.raises(pydantic.ValidationError) as caught:
        _add(register, iban="ES9121000418450200051333", authority=operation)

    assert "0418450200051333" not in str(caught.value)
    (fault,) = request_faults(caught.value)
    # The refusal says what the IBAN field takes, worded from its own locale key.
    assert (fault.location, fault.message) == (("iban",), tr("transactions.own_account.fault.field.iban"))
    assert register.document == OwnAccountRegister()


def test_add_without_an_iban_registers_by_label_and_holding_and_publishes_no_mask(
    operation: PinnedAuthorityOperation,
) -> None:
    register = _Register()

    result = _add_without_iban(register, authority=operation)

    assert result.changed is True
    (account,) = result.accounts
    assert (account.label, account.holding, account.currency) == ("Wise USD", OwnAccountHolding.TITULAR, "USD")
    assert (account.masked_iban, account.country_code, account.sepa_marca) == (None, None, None)
    assert register.document.account("acc-01").iban == ""
    assert LedgerOwnAccountResult.model_validate_json(result.model_dump_json()) == result


def test_duplicates_are_found_by_iban_when_present_else_by_label(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)
    _add_without_iban(register, authority=operation)

    with pytest.raises(OwnAccountRegisterValidationError, match="same account number is already"):
        _add(register, label="another label", authority=operation)
    with pytest.raises(OwnAccountRegisterValidationError, match="already has the same label"):
        _add_without_iban(register, label="  wise usd ", authority=operation)
    _add_without_iban(register, label="Sabadell", authority=operation)
    _add(register, iban=_ES_IBAN_2, label="Wise USD", authority=operation)

    assert [account.own_account_id for account in register.document.accounts] == [
        "acc-01",
        "acc-02",
        "acc-03",
        "acc-04",
    ]


def test_an_account_without_an_iban_cannot_be_designated(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add_without_iban(register, authority=operation)

    with pytest.raises(OwnAccountRegisterValidationError, match="has no IBAN"):
        _apply(register, "designate", own_account_id="acc-01", role=OwnAccountRole.REFUND, authority=operation)


_BANK_BLOCK = {
    "bank_name": "Synthetic Bank",
    "bank_address": "1 Synthetic Street",
    "bank_city": "Synthetic City",
    "bank_country_code": "ES",
}


@pytest.mark.parametrize("action", ["add", "update"])
def test_a_partial_bank_block_is_refused_with_one_fault_per_missing_field(action: str) -> None:
    fields: dict[str, object] = {"bank_name": "Synthetic Bank", "bank_city": "Synthetic City"}
    if action == "add":
        fields |= {"label": "x", "holding": OwnAccountHolding.TITULAR, "iban": _ES_IBAN, "currency": "EUR"}
    else:
        fields |= {"own_account_id": "acc-01"}

    with pytest.raises(pydantic.ValidationError) as caught:
        _request(action, **fields)

    faults = request_faults(caught.value)
    assert [fault.location for fault in faults] == [("bank_address",), ("bank_country_code",)]
    assert all(fault.message == tr("transactions.own_account.fault.bank_block_incomplete") for fault in faults)
    assert _ES_IBAN not in str(caught.value)


def test_a_whole_bank_block_is_accepted(operation: PinnedAuthorityOperation) -> None:
    register = _Register()

    result = _apply(
        register,
        "add",
        label="x",
        holding=OwnAccountHolding.TITULAR,
        iban=_ES_IBAN,
        currency="EUR",
        **_BANK_BLOCK,
        authority=operation,
    )

    assert result.accounts[0].has_bank_block is True


def test_each_offending_field_of_an_add_gets_its_own_fault() -> None:
    with pytest.raises(pydantic.ValidationError) as caught:
        _request(
            "add",
            label="x",
            holding=OwnAccountHolding.TITULAR,
            iban=_ES_IBAN,
            swift_bic="NOT A BIC",
            bank_name="Synthetic Bank",
            bank_address="1 Synthetic Street",
            bank_city="Synthetic City",
            bank_country_code="FR",
            currency="EUR",
        )

    assert sorted(fault.location for fault in request_faults(caught.value)) == [("bank_country_code",), ("swift_bic",)]


class _Effects:
    """The operation host's executor surface: effects announced before and after the fence."""

    def __init__(self, operation: PinnedAuthorityOperation) -> None:
        self.effects: list[OperationEffect] = []
        self._operation = operation

    def context(self) -> OperationExecutorContext:
        recorder = self

        class Cancellation:
            @asynccontextmanager
            async def irreversible_section(self) -> AsyncGenerator[None]:
                yield

        class Events:
            async def phase(self, phase: str) -> None:
                assert phase == "ledger.own_account"

            async def effect(self, effect: OperationEffect) -> None:
                recorder.effects.append(effect)

        class Operands:
            async def put(self, operand: BaseModel, *, written_at: datetime) -> str:
                return "d" * 64

        return cast(
            OperationExecutorContext,
            SimpleNamespace(
                identity=SimpleNamespace(
                    definition_id="ledger.own_account", subject_ref=profile_operation_subject(str(_PROFILE))
                ),
                authority_operation=self._operation,
                cancellation=Cancellation(),
                events=Events(),
                operands=Operands(),
            ),
        )


@pytest.mark.asyncio
async def test_a_refused_change_announces_no_effect_and_an_applied_one_does(
    operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    register = _Register()
    effects = _Effects(operation)
    executor = LedgerOwnAccountExecutor(lambda *, bucket_id: register)

    def request(**fields: object) -> OperationRequest[LedgerOwnAccountRequest]:
        return OperationRequest[LedgerOwnAccountRequest](
            definition_id="ledger.own_account",
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request("add", label="Wise USD", holding=OwnAccountHolding.TITULAR, currency="USD", **fields),
        )

    with _transactions(authority=operation):
        await executor.execute(request(), effects.context())
        assert effects.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
        effects.effects.clear()
        with pytest.raises(OwnAccountRegisterValidationError, match="already has the same label"):
            await executor.execute(request(), effects.context())

    assert effects.effects == []
    assert len(register.document.accounts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second", "field", "rule"),
    [
        pytest.param(
            {"label": "Main", "iban": _ES_IBAN},
            {"label": "Another name", "iban": _ES_IBAN},
            "iban",
            "transactions.own_account.fault.duplicate_iban",
            id="duplicate_iban",
        ),
        pytest.param(
            {"label": "Wise USD", "currency": "USD"},
            {"label": " wise usd ", "currency": "USD"},
            "label",
            "transactions.own_account.fault.duplicate_label",
            id="duplicate_label",
        ),
    ],
)
async def test_a_duplicate_account_is_refused_before_any_write_naming_its_field_in_words(
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    first: dict[str, object],
    second: dict[str, object],
    field: str,
    rule: str,
) -> None:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    register = _Register()
    effects = _Effects(operation)
    executor = LedgerOwnAccountExecutor(lambda *, bucket_id: register)

    def request(**fields: object) -> OperationRequest[LedgerOwnAccountRequest]:
        return OperationRequest[LedgerOwnAccountRequest](
            definition_id="ledger.own_account",
            subject_ref=profile_operation_subject(str(_PROFILE)),
            payload=_request("add", holding=OwnAccountHolding.TITULAR, **{"currency": "EUR", **fields}),
        )

    with _transactions(authority=operation):
        await executor.execute(request(**first), effects.context())
        effects.effects.clear()
        with pytest.raises(OwnAccountRegisterValidationError) as caught:
            await executor.execute(request(**second), effects.context())

    assert effects.effects == []
    assert len(register.document.accounts) == 1
    (fault,) = caught.value.faults
    assert fault.field == field
    assert fault.key == rule
    # The faults are worded in the active output language, as every own-account refusal's are.
    words = resolve_error_message(caught.value)
    assert tr(rule) in words
    assert words != tr(rule)
    assert _ES_IBAN not in words
    assert fault.message == tr(rule)
    assert all(tr(rule, locale=locale) != rule for locale in ("en", "es", "ca", "hu"))
    # The definition records the refusal's public detail, so a frontend in another process reads these words.
    assert build_ledger_own_account_definition(_unused_repository).public_error_detail
    detail = build_operation_error_detail(caught.value)
    assert detail is not None
    assert detail.refusal_words is not None
    assert tr(rule) in detail.refusal_words
    assert _ES_IBAN not in detail.refusal_words


def test_list_and_show_read_without_changing_anything(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)
    _add(register, iban=_ES_IBAN_2, label="second", authority=operation)
    before = register.document

    listed = _apply(register, "list", authority=operation)
    shown = _apply(register, "show", own_account_id="acc-02", authority=operation)

    assert [account.own_account_id for account in listed.accounts] == ["acc-01", "acc-02"]
    assert [account.label for account in shown.accounts] == ["second"]
    assert listed.changed is shown.changed is False
    assert register.document is before


def test_update_replaces_only_the_named_details(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)

    result = _apply(
        register, "update", own_account_id="acc-01", label="renamed", opened_on=date(2020, 2, 1), authority=operation
    )

    stored = register.document.account("acc-01")
    assert result.changed is True
    assert (stored.label, stored.iban, stored.opened_on) == ("renamed", _ES_IBAN, date(2020, 2, 1))


def test_an_unchanged_update_reports_no_change(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)

    result = _apply(register, "update", own_account_id="acc-01", label="synthetic account", authority=operation)

    assert result.changed is False


def test_close_then_designations_and_their_removal(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)
    _add(register, iban=_ES_IBAN_2, label="second", authority=operation)

    _apply(register, "designate", own_account_id="acc-01", role=OwnAccountRole.CHARGE, authority=operation)
    scoped = _apply(
        register, "designate", own_account_id="acc-02", role=OwnAccountRole.REFUND, modelo="303", authority=operation
    )
    closed = _apply(register, "close", own_account_id="acc-02", closed_on=date(2026, 6, 30), authority=operation)

    assert [(item.role, item.modelo) for item in scoped.designations] == [(OwnAccountRole.REFUND, "303")]
    assert closed.accounts[0].closed_on == date(2026, 6, 30)
    assert len(register.document.designations) == 2

    with pytest.raises(OwnAccountRegisterValidationError, match="redesignate before removing"):
        _apply(register, "remove", own_account_id="acc-01", authority=operation)
    _apply(register, "undesignate", role=OwnAccountRole.CHARGE, authority=operation)
    removed = _apply(register, "remove", own_account_id="acc-01", authority=operation)

    assert removed.changed is True
    assert removed.accounts == ()
    assert [account.own_account_id for account in register.document.accounts] == ["acc-02"]


def test_an_unknown_account_is_refused(operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(OwnAccountRegisterValidationError, match="acc-04"):
        _apply(_Register(), "show", own_account_id="acc-04", authority=operation)


def test_an_account_referenced_by_transactions_is_refused_removal(operation: PinnedAuthorityOperation) -> None:
    register = _Register()
    _add(register, authority=operation)
    booked = date(2026, 1, 5)
    with bundled_indexed_authority().operation() as operation:
        referencing = Transaction.model_validate(
            {
                "raw": RawTransaction(
                    provider_transaction_id="own-account-reference",
                    booked_date=booked,
                    value_date=booked,
                    amount=Decimal("10.00"),
                    currency="EUR",
                    counterparty="Synthetic Supplier SL",
                    description="synthetic movement",
                    provenance=RawProvenance(
                        source_path=Path(__file__),
                        source_sha256="c" * 64,
                        source_row_index=1,
                        source_format=SourceFormat.CSV,
                        ingested_at=datetime(2026, 1, 6, 9, 0, tzinfo=UTC),
                        provider_name="synthetic provider",
                    ),
                    raw_fields={},
                ),
                "direction": TransactionDirection.OUTGOING,
                "business_classification": BusinessClassification.BUSINESS,
                "source_jurisdiction": "ES",
                "group_label": None,
                "own_account_id": "acc-01",
            },
        )
        with (
            _transactions(referencing, authority=operation),
            pytest.raises(OwnAccountRegisterValidationError, match="close it instead"),
        ):
            apply_own_account_request(
                _request("remove", own_account_id="acc-01"),
                bucket_id=str(_PROFILE),
                repository=register,
                authority=operation,
            )

    assert [account.own_account_id for account in register.document.accounts] == ["acc-01"]


def _resolve(
    action: str, frontend: OperationFrontendProjection, access: AccessAction = AccessAction.SUBMIT
) -> ResolvedOperationAccess:
    """Ask the registered resolver, through the registry's own door, for one action on one frontend."""
    definition = build_ledger_own_account_definition(_unused_repository)
    registry = OperationRegistry(
        definitions=(definition,),
        public_registrations=(build_ledger_own_account_registration(definition),),
    )
    request = OperationRequest[pydantic.BaseModel](
        definition_id=definition.definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=_request(action, **_ACTION_FIELDS[action]),
    )
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=_DESTINATION,
        action=access,
        frontend=frontend,
        contract=registry.lookup_public_contract(definition.definition_id),
        published_authority=Availability.AVAILABLE,
    )
    return resolve_operation_access(registry=registry, request=request, context=context)


def test_the_access_cases_cover_every_declared_action() -> None:
    assert set(_ACTION_FIELDS) == set(get_args(OwnAccountAction))
    assert set(_READS) < set(_ACTION_FIELDS)
    assert _CHANGES


@pytest.mark.parametrize(
    "access",
    [AccessAction.SUBMIT, AccessAction.START, AccessAction.COMMIT, AccessAction.OBSERVE, AccessAction.RESULT],
)
@pytest.mark.parametrize("action", sorted(_ACTION_FIELDS))
def test_every_action_is_granted_the_same_policy_on_every_frontend_and_commits_only_a_change(
    action: str, access: AccessAction
) -> None:
    resolved = {frontend: _resolve(action, frontend, access) for frontend in OperationFrontendProjection}

    assert len(resolved) == len(OperationFrontendProjection)
    assert len({answer.policy for answer in resolved.values()}) == 1
    for frontend, answer in resolved.items():
        assert answer.request.frontend is frontend
        assert answer.request.action is access
        assert answer.request.profile_id == _PROFILE
        assert (AccessAction.COMMIT in answer.policy.actions) is (action in _CHANGES)
