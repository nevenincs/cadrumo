"""Unit tests for the EU IVA rate table exposed by :mod:`cadrumo.domain.iva`.

Covers the 27-state coverage invariant, the Spanish multi-tier expansion, the
:func:`cadrumo.domain.iva.lookup_rate` happy and error paths, and the per-record
window well-orderedness invariant.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from pydantic import TypeAdapter, ValidationError

from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.eu_member_state_catalogue import resolve_eu_member_state_catalogue
from cadrumo.domain.calculations.registry.governed_fact_boundary import validate_governed_model
from cadrumo.domain.calculations.registry.tests.fact_scope import outside_governed_fact_validation

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..errors import IvaRateNotFoundError, IvaValidationError
from ..lookup import lookup_rate
from ..rates import load_iva_rate_table
from ..schema import (
    EUMemberState,
    IvaRateKind,
    IvaRateRecord,
    create_iva_rate_record,
    validate_eu_member_state,
    validate_iva_rate_record,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_rate_table_covers_all_27_member_states() -> None:
    """The rate table carries entries for EU member states, not the XI prefix."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        catalogue = resolve_eu_member_state_catalogue(
            effective_date=date(_HORIZON - 1, 6, 1),
            authority=_authority_operation_for_test,
        )
        northern_ireland = catalogue.require("xi")
        expected = set(catalogue.all_states) - {northern_ireland}
        assert set(load_iva_rate_table(operation=_authority_operation_for_test).keys()) == expected
        assert northern_ireland not in load_iva_rate_table(operation=_authority_operation_for_test)


def test_lookup_rate_raises_for_northern_ireland_prefix() -> None:
    """XI is a Modelo 349 goods prefix, not a rate-table jurisdiction.

    Pinned on the refusal's key and machine facts rather than on rendered
    prose: the offending jurisdiction reaches the operator through
    ``context``, which every locale carries identically, while a substring of
    an English sentence is readable in one locale only.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        with pytest.raises(IvaRateNotFoundError) as caught:
            lookup_rate(
                EUMemberState.from_registry("xi"),
                IvaRateKind("general"),
                date(_HORIZON - 1, 6, 1),
                operation=_authority_operation_for_test,
            )

        assert caught.value.translated_message == "errors.iva.rate_member_state_unregistered"
        assert caught.value.context == {
            "member_state": "xi",
            "member_state_registered": False,
            "rate_kind": IvaRateKind("general").value,
            "on_date": f"{_HORIZON - 1}-06-01",
        }


def test_rate_table_has_at_least_50_entries() -> None:
    """Aggregate rate count must meet the at-least-50-entries acceptance threshold."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        total = sum(len(rates) for rates in load_iva_rate_table(operation=_authority_operation_for_test).values())
        assert total >= 50


def test_es_rate_table_fully_expanded() -> None:
    """Spain must expose general / reduced / super_reduced / zero tiers."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        es_kinds = {
            rate.kind
            for rate in load_iva_rate_table(operation=_authority_operation_for_test)[EUMemberState.from_registry("es")]
        }
        assert {
            IvaRateKind("general"),
            IvaRateKind("reduced"),
            IvaRateKind("super_reduced"),
            IvaRateKind("zero"),
        } <= es_kinds


def test_lookup_rate_returns_spain_general_21() -> None:
    """`lookup_rate` resolves the Spanish general rate for mid-2025."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        rate = lookup_rate(
            EUMemberState.from_registry("es"),
            IvaRateKind("general"),
            date(_HORIZON - 1, 6, 1),
            operation=_authority_operation_for_test,
        )
        assert rate.pct == Decimal("21")


def test_lookup_rate_raises_for_unknown_kind() -> None:
    """Denmark has no reduced rate; lookup must raise.

    ``member_state_registered`` is the fact that separates this refusal from
    the XI one above: Denmark IS in the table and simply carries no reducido
    tier, while XI is absent from the table outright. The two conditions must
    stay separable by machine fact, not only by prose.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        with pytest.raises(IvaRateNotFoundError) as caught:
            lookup_rate(
                EUMemberState.from_registry("dk"),
                IvaRateKind("reduced"),
                date(_HORIZON - 1, 6, 1),
                operation=_authority_operation_for_test,
            )

        assert caught.value.translated_message == "errors.error.error_financial_iva_rate_not_found"
        assert caught.value.context == {
            "member_state": "dk",
            "member_state_registered": True,
            "rate_kind": IvaRateKind("reduced").value,
            "on_date": f"{_HORIZON - 1}-06-01",
        }


def test_lookup_rate_answers_a_date_below_the_supported_floor() -> None:
    """A rate stands below the floor: the ES general window of RDL 20/2012 art. 23.Dos holds that day."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        floor = _authority_operation_for_test.supported_filing_years().date_envelope().floor
        record = lookup_rate(
            EUMemberState.from_registry("es"),
            IvaRateKind("general"),
            floor - timedelta(days=1),
            operation=_authority_operation_for_test,
        )

    assert record.pct == Decimal("21")
    assert record.published_on_date


def test_every_rate_window_is_well_ordered() -> None:
    """Every :class:`IvaRateRecord` with both bounds set must satisfy ``effective_from <= effective_until``."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        for rates in load_iva_rate_table(operation=_authority_operation_for_test).values():
            for rate in rates:
                if rate.effective_until is not None:
                    assert rate.effective_from <= rate.effective_until


def test_eu_member_state_and_rate_record_validate_structurally_and_govern_explicitly(
    operation: PinnedAuthorityOperation,
) -> None:
    """Structural parsing runs outside scope; governed checks require explicit authority."""
    adapter = TypeAdapter(EUMemberState)
    with outside_governed_fact_validation():
        de = adapter.validate_python("DE")
        assert de.value == "de"
        unknown = adapter.validate_python("XX")
        assert unknown.value == "xx"
        with pytest.raises(ValidationError):
            adapter.validate_python("D1")

        assert validate_eu_member_state("DE", authority=operation) == de
        assert validate_governed_model(de, authority=operation) is de
        with pytest.raises(RegistryValidationError):
            validate_eu_member_state(unknown, authority=operation)
        with pytest.raises(InternalInvariantError, match="explicit GovernedFactSource"):
            validate_eu_member_state(de, authority=cast(Any, None))

        legal_ref = "boe-a-1992-28740:art-90-uno"
        structural_es = IvaRateRecord(
            member_state=EUMemberState.from_registry("es"),
            kind=IvaRateKind("general"),
            pct=Decimal("21"),
            effective_from=date(_HORIZON - 1, 1, 1),
            legal_refs=(legal_ref,),
        )
        assert validate_iva_rate_record(structural_es, authority=operation) is structural_es

        created = create_iva_rate_record(
            authority=operation,
            member_state="ES",
            kind=IvaRateKind("general"),
            pct=Decimal("21"),
            effective_from=date(_HORIZON - 1, 1, 1),
            legal_refs=(legal_ref,),
        )
        assert created == structural_es

        with pytest.raises(IvaValidationError, match="Spanish rates require binding registry legal_refs"):
            create_iva_rate_record(
                authority=operation,
                member_state="ES",
                kind=IvaRateKind("general"),
                pct=Decimal("21"),
                effective_from=date(_HORIZON - 1, 1, 1),
                source_refs=("iva.rate-source",),
            )
