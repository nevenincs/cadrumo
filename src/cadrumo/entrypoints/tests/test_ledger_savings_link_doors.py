"""A ledger row names a stored savings position and its concept through the add, classify and CSV doors.

The profile is a real encrypted profile and the ledger ports are the production composition, so each
case reads the row back from storage. The admission reads the stored positions; the profile keeps a
position a ledger row names from being removed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from ...adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from ...application.ledger.action_ports import LedgerActionPorts
from ...application.ledger.classify_correlation import classification_selected_fields_match
from ...application.ledger.classify_patch import (
    build_bulk_row_classification_patch,
    resolve_classification_patch_values,
)
from ...application.ledger.classify_requests import LedgerClassifyPatch
from ...application.ledger.classify_result_projection import classification_result_from_action
from ...application.ledger.ledger_add_command import prepare_ledger_add_command
from ...application.ledger.ledger_add_contracts import LedgerAddRequest
from ...application.ledger.manual_update import update_manual_transaction_fields
from ...application.ledger.models import (
    BulkClassifyRow,
    ManualLedgerTransactionCommand,
    ManualLedgerTransactionPatch,
    ManualLedgerTransactionResult,
)
from ...application.ledger.rental_link_admission import rental_ledger_references
from ...application.ledger.savings_link_admission import CONCEPT_DOOR, POSITION_LIST_DOOR
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.user_profile.login_session import authenticate_profile_for_invocation
from ...application.user_profile.registration import register_profile_with_credentials
from ...application.user_profile.section_rows import (
    add_profile_repeatable_section_row,
    remove_profile_repeatable_section_row,
)
from ...core.config import override_settings
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.capital_mobiliario_facts import resolve_capital_mobiliario_concept_vocabulary
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.contribuyente.posicion_facts import POSICION_SECTION
from ...domain.transactions.enums import BusinessClassification, TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.transactions.models import Transaction
from ...domain.transactions.savings_link import SAVINGS_LINK_IRPF_CATEGORY
from ...domain.user_profile.errors import UserProfileValidationError
from ..ledger_action_composition import compose_ledger_action_ports, load_ledger_rows_for_rental_references

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_YEAR = filing_year_envelope().horizon
_DEPOSIT = "0"
_SECURITIES = "1"
_POSITION = _DEPOSIT
_PAYER = "B00010009"
_REFUSED = (TransactionValidationError, ValidationError)
_LINK_FIELDS = ("business_classification", "irpf_category", "posicion_ref", "concepto_capital_mobiliario")


class _World(NamedTuple):
    profile_id: str
    operation: PinnedAuthorityOperation


def _add_position(world: _World, *, tipo: str) -> str:
    decode = world.operation.profile_decode_context()
    outcome = add_profile_repeatable_section_row(
        profile_id=world.profile_id,
        section_key=POSICION_SECTION,
        values={
            "tipo": tipo,
            "pagador_nif": _PAYER,
            "pagador_nombre": "Banco Sintetico",
            "pais_origen": "ES",
            "porcentaje_titularidad": "100",
            "fecha_inicio": date(_YEAR - 2, 3, 1).isoformat(),
        },
        schema=decode.schema,
        profile_decode_context=decode,
        authority=world.operation,
    )
    return str(outcome.row_index)


def _remove_position(world: _World, row: str, *, authority: PinnedAuthorityOperation) -> None:
    decode = world.operation.profile_decode_context()
    remove_profile_repeatable_section_row(
        profile_id=world.profile_id,
        section_key=POSICION_SECTION,
        row_key=row,
        schema=decode.schema,
        profile_decode_context=decode,
        rental_ledger_references=rental_ledger_references(load_ledger_rows_for_rental_references),
        authority=authority,
    )


def _row(
    world: _World, ports: LedgerActionPorts, *, operation: PinnedAuthorityOperation, **fields: object
) -> Transaction:
    values: dict[str, object] = {
        "bucket_id": world.profile_id,
        "booked_date": date(_YEAR, 5, 2),
        "amount": Decimal("40.00"),
        "direction": TransactionDirection.INCOMING,
        "description": "interest",
        "business_classification": BusinessClassification.NOT_YET_PROCESSED,
        **fields,
    }
    return create_manual_transaction(
        ManualLedgerTransactionCommand.model_validate(values), ports=ports, operation=operation
    ).transaction


def _concept(world: _World, ports: LedgerActionPorts, token: str, *, operation: PinnedAuthorityOperation) -> object:
    seed = _row(world, ports, description=f"seed {token}", operation=operation)
    return resolve_classification_patch_values(
        LedgerClassifyPatch(concepto_capital_mobiliario=token),
        ("concepto_capital_mobiliario",),
        current=seed,
        operation=world.operation,
    )["concepto_capital_mobiliario"]


def _update_result(
    world: _World, ports: LedgerActionPorts, transaction: Transaction, **fields: object
) -> ManualLedgerTransactionResult:
    return update_manual_transaction_fields(
        bucket_id=world.profile_id,
        transaction_id=transaction.transaction_id,
        patch=ManualLedgerTransactionPatch.model_validate(fields),
        actor="tester",
        source_command="aeat app ledger classify",
        ports=ports,
    )


def _update(world: _World, ports: LedgerActionPorts, transaction: Transaction, **fields: object) -> Transaction:
    return _update_result(world, ports, transaction, **fields).transaction


def _stored(ports: LedgerActionPorts, transaction: Transaction, *, operation: PinnedAuthorityOperation) -> Transaction:
    return every_transaction(ports.transaction_repository, operation=operation).transactions[transaction.transaction_id]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[_World]:
    secret = f"ledger-savings-{tmp_path.name}"
    with (
        override_settings(cadrumo_output_language="", cadrumo_secret_passphrase=secret),
        isolated_profile_storage_root(tmp_path=tmp_path),
        bundled_indexed_authority().operation() as operation,
    ):
        outcome = register_profile_with_credentials(
            label="Ledger savings links",
            passphrase=secret,
            profile_create_context=operation.profile_create_context(),
            profile_decode_context=operation.profile_decode_context(),
            authority=pinned_operation_for_tests(),
        )
        authenticate_profile_for_invocation(
            name=outcome.label,
            passphrase_callback=secret.__str__,
            profile_decode_context=operation.profile_decode_context(),
        )
        register_minimal_profile(profile_id=outcome.profile_id)
        world = _World(outcome.profile_id, operation)
        assert _add_position(world, tipo="deposito") == _DEPOSIT
        assert _add_position(world, tipo="valores_negociables") == _SECURITIES
        yield world


@pytest.fixture
def ports(world: _World) -> LedgerActionPorts:
    return compose_ledger_action_ports(bucket_id=world.profile_id, operation=world.operation)


def test_an_income_row_added_with_a_position_and_concept_keeps_both(world: _World, ports: LedgerActionPorts) -> None:
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    created = _row(
        world,
        ports,
        business_classification=BusinessClassification.BUSINESS,
        irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
        posicion_ref=_POSITION,
        concepto_capital_mobiliario=concept,
        operation=pinned_operation_for_tests(),
    )

    stored = _stored(ports, created, operation=pinned_operation_for_tests())
    assert stored.posicion_ref == _POSITION
    assert str(stored.concepto_capital_mobiliario) == "intereses"


def test_every_declared_concept_can_be_linked_through_classification(world: _World, ports: LedgerActionPorts) -> None:
    for token in resolve_capital_mobiliario_concept_vocabulary(authority=world.operation).tokens:
        created = _row(world, ports, description=f"row {token}", operation=pinned_operation_for_tests())
        patch = resolve_classification_patch_values(
            LedgerClassifyPatch(
                business_classification="BUSINESS",
                irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
                posicion_ref=f"  {_SECURITIES}  ",
                concepto_capital_mobiliario=token,
            ),
            _LINK_FIELDS,
            current=created,
            operation=world.operation,
        )

        updated = _update(world, ports, created, **patch)

        stored = _stored(ports, updated, operation=pinned_operation_for_tests())
        assert stored.posicion_ref == _SECURITIES
        assert str(stored.concepto_capital_mobiliario) == token


def test_a_concept_the_registry_does_not_declare_is_refused(world: _World, ports: LedgerActionPorts) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())

    with pytest.raises(RegistryValidationError, match="bogus_concepto"):
        resolve_classification_patch_values(
            LedgerClassifyPatch(concepto_capital_mobiliario="bogus_concepto"),
            ("concepto_capital_mobiliario",),
            current=created,
            operation=world.operation,
        )


@pytest.mark.parametrize("category", [None, "trabajo", "capital_inmobiliario"])
def test_a_linked_business_row_not_under_the_savings_category_is_refused(
    world: _World, ports: LedgerActionPorts, category: str | None
) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    with pytest.raises(_REFUSED):
        _update(
            world,
            ports,
            created,
            business_classification=BusinessClassification.BUSINESS,
            irpf_category=category,
            posicion_ref=_POSITION,
            concepto_capital_mobiliario=concept,
        )

    assert _stored(ports, created, operation=pinned_operation_for_tests()).posicion_ref is None


def test_a_linked_personal_row_carries_no_category(world: _World, ports: LedgerActionPorts) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    linked = _update(
        world,
        ports,
        created,
        business_classification=BusinessClassification.PERSONAL,
        posicion_ref=_POSITION,
        concepto_capital_mobiliario=concept,
    )
    assert _stored(ports, linked, operation=pinned_operation_for_tests()).posicion_ref == _POSITION


def test_a_position_without_a_concept_and_a_concept_without_a_position_are_refused(
    world: _World, ports: LedgerActionPorts
) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    with pytest.raises(_REFUSED):
        _update(world, ports, created, business_classification=BusinessClassification.PERSONAL, posicion_ref=_POSITION)
    with pytest.raises(_REFUSED):
        _update(
            world,
            ports,
            created,
            business_classification=BusinessClassification.PERSONAL,
            concepto_capital_mobiliario=concept,
        )


def test_a_row_naming_a_position_and_a_lease_is_refused(world: _World, ports: LedgerActionPorts) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    with pytest.raises(_REFUSED):
        _update(
            world,
            ports,
            created,
            business_classification=BusinessClassification.PERSONAL,
            posicion_ref=_POSITION,
            concepto_capital_mobiliario=concept,
            arrendamiento_ref="1",
        )


def test_clearing_both_fields_removes_the_link(world: _World, ports: LedgerActionPorts) -> None:
    concept = _concept(world, ports, "dividendos", operation=pinned_operation_for_tests())
    created = _row(
        world,
        ports,
        business_classification=BusinessClassification.BUSINESS,
        irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
        posicion_ref=_POSITION,
        concepto_capital_mobiliario=concept,
        operation=pinned_operation_for_tests(),
    )
    cleared = resolve_classification_patch_values(
        LedgerClassifyPatch(posicion_ref="  ", concepto_capital_mobiliario=""),
        ("posicion_ref", "concepto_capital_mobiliario"),
        current=created,
        operation=world.operation,
    )
    assert cleared == {"posicion_ref": None, "concepto_capital_mobiliario": None}

    updated = _update(world, ports, created, **cleared)

    stored = _stored(ports, updated, operation=pinned_operation_for_tests())
    assert stored.posicion_ref is None
    assert stored.concepto_capital_mobiliario is None


def test_the_csv_table_links_a_row_and_refuses_a_wrong_category(world: _World, ports: LedgerActionPorts) -> None:
    good = _row(world, ports, operation=pinned_operation_for_tests())
    bad = _row(world, ports, description="other", operation=pinned_operation_for_tests())
    columns = frozenset({"irpf_category", "posicion_ref", "concepto_capital_mobiliario"})

    patch = build_bulk_row_classification_patch(
        BulkClassifyRow(
            transaction_id=good.transaction_id,
            classification=BusinessClassification.BUSINESS,
            irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
            posicion_ref=_POSITION,
            concepto_capital_mobiliario="intereses",
        ),
        columns,
        current=good,
        operation=world.operation,
    )
    updated = _update(world, ports, good, **{name: getattr(patch, name) for name in patch.model_fields_set})
    assert _stored(ports, updated, operation=pinned_operation_for_tests()).posicion_ref == _POSITION

    wrong = build_bulk_row_classification_patch(
        BulkClassifyRow(
            transaction_id=bad.transaction_id,
            classification=BusinessClassification.BUSINESS,
            irpf_category="trabajo",
            posicion_ref=_POSITION,
            concepto_capital_mobiliario="intereses",
        ),
        columns,
        current=bad,
        operation=world.operation,
    )
    with pytest.raises(_REFUSED):
        _update(world, ports, bad, **{name: getattr(wrong, name) for name in wrong.model_fields_set})


def _add_request(world: _World, *, irpf_category: str) -> LedgerAddRequest:
    return LedgerAddRequest(
        profile_id=UUID(world.profile_id),
        booked_date=date(_YEAR, 5, 2).isoformat(),
        amount="40.00",
        direction="INCOMING",
        description="interest",
        business_classification="BUSINESS",
        irpf_category=irpf_category,
        posicion_ref=_POSITION,
        concepto_capital_mobiliario="intereses",
    )


def test_the_add_request_resolves_the_concept_into_the_command(world: _World) -> None:
    command = prepare_ledger_add_command(
        _add_request(world, irpf_category=SAVINGS_LINK_IRPF_CATEGORY), operation=world.operation, actor="tester"
    )

    assert command.posicion_ref == _POSITION
    assert str(command.concepto_capital_mobiliario) == "intereses"


def test_the_add_request_refuses_a_business_row_under_another_category(world: _World) -> None:
    with pytest.raises(_REFUSED):
        prepare_ledger_add_command(
            _add_request(world, irpf_category="trabajo"), operation=world.operation, actor="tester"
        )


def test_a_settled_classification_is_correlated_with_the_savings_link(world: _World, ports: LedgerActionPorts) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    patch = LedgerClassifyPatch(
        business_classification="BUSINESS",
        irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
        posicion_ref=_POSITION,
        concepto_capital_mobiliario="intereses",
    )
    resolved = resolve_classification_patch_values(patch, _LINK_FIELDS, current=created, operation=world.operation)
    result = classification_result_from_action(
        UUID(world.profile_id),
        _update_result(world, ports, created, **resolved),
        language=DEFAULT_OUTPUT_LANGUAGE,
        authority=pinned_operation_for_tests(),
    )

    assert result.posicion_ref == _POSITION
    assert result.concepto_capital_mobiliario == "intereses"
    assert classification_selected_fields_match(patch=patch, fields=_LINK_FIELDS, m210=None, result=result)
    stale = patch.model_copy(update={"posicion_ref": "otra"})
    assert not classification_selected_fields_match(patch=stale, fields=_LINK_FIELDS, m210=None, result=result)


def _link(
    world: _World, ports: LedgerActionPorts, position: str, token: str, *, operation: PinnedAuthorityOperation
) -> Transaction:
    created = _row(world, ports, description=f"{token} on {position}", operation=operation)
    return _update(
        world,
        ports,
        created,
        business_classification=BusinessClassification.BUSINESS,
        irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
        posicion_ref=position,
        concepto_capital_mobiliario=_concept(world, ports, token, operation=operation),
    )


def test_a_position_the_profile_does_not_hold_is_refused_naming_the_listing_door(
    world: _World, ports: LedgerActionPorts
) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "intereses", operation=pinned_operation_for_tests())

    with pytest.raises(TransactionValidationError) as refused:
        _update(
            world,
            ports,
            created,
            business_classification=BusinessClassification.BUSINESS,
            irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
            posicion_ref="9",
            concepto_capital_mobiliario=concept,
        )

    assert refused.value.context == {"ref": "9", "door": POSITION_LIST_DOOR}
    assert _stored(ports, created, operation=pinned_operation_for_tests()).posicion_ref is None


def test_a_position_added_through_the_add_door_must_be_held(world: _World, ports: LedgerActionPorts) -> None:
    with pytest.raises(TransactionValidationError) as refused:
        _row(
            world,
            ports,
            business_classification=BusinessClassification.BUSINESS,
            irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
            posicion_ref="9",
            concepto_capital_mobiliario=_concept(world, ports, "intereses", operation=pinned_operation_for_tests()),
            operation=pinned_operation_for_tests(),
        )

    assert (refused.value.context or {})["door"] == POSITION_LIST_DOOR


def test_a_concept_the_position_kind_cannot_carry_is_refused(world: _World, ports: LedgerActionPorts) -> None:
    created = _row(world, ports, operation=pinned_operation_for_tests())
    concept = _concept(world, ports, "gasto_administracion_deposito", operation=pinned_operation_for_tests())

    with pytest.raises(TransactionValidationError) as refused:
        _update(
            world,
            ports,
            created,
            business_classification=BusinessClassification.BUSINESS,
            irpf_category=SAVINGS_LINK_IRPF_CATEGORY,
            posicion_ref=_DEPOSIT,
            concepto_capital_mobiliario=concept,
        )

    context = refused.value.context or {}
    assert context["ref"] == _DEPOSIT
    assert context["kind"] == "valores_negociables"
    assert context["door"] == CONCEPT_DOOR
    assert _stored(ports, created, operation=pinned_operation_for_tests()).posicion_ref is None


def test_a_concept_the_position_kind_carries_is_accepted(world: _World, ports: LedgerActionPorts) -> None:
    linked = _link(world, ports, _SECURITIES, "gasto_administracion_deposito", operation=pinned_operation_for_tests())

    assert _stored(ports, linked, operation=pinned_operation_for_tests()).posicion_ref == _SECURITIES


def test_a_position_a_ledger_row_names_is_kept_until_the_link_is_cleared(
    world: _World, ports: LedgerActionPorts
) -> None:
    linked = _link(world, ports, _DEPOSIT, "intereses", operation=pinned_operation_for_tests())

    with pytest.raises(UserProfileValidationError) as refused:
        _remove_position(world, _DEPOSIT, authority=pinned_operation_for_tests())
    context = refused.value.context or {}
    assert context["door"] == CONCEPT_DOOR
    assert context["rows"] == 1

    _remove_position(world, _SECURITIES, authority=pinned_operation_for_tests())

    cleared = resolve_classification_patch_values(
        LedgerClassifyPatch(posicion_ref="", concepto_capital_mobiliario=""),
        ("posicion_ref", "concepto_capital_mobiliario"),
        current=linked,
        operation=world.operation,
    )
    _update(world, ports, linked, **cleared)
    _remove_position(world, _DEPOSIT, authority=pinned_operation_for_tests())
