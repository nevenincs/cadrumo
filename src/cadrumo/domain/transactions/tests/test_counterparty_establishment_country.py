"""A ledger row must be able to say WHERE a counterparty is established.

The establishment fact on a transaction used to be an ``EUMemberState``, a set
closed over the Union. Such a field can record "established in Germany" and
cannot record "established in the United States", so the only representation a
third country ever had was the ABSENCE of a member state -- and absence is also
what an unrecorded establishment looks like, and what a typo looks like.

That collapse is what let a gate read "not recorded" as "outside the Union". On
the issued side outside the Union is export treatment, zero-rated, so a supply
could be exempted from a fact nobody had stated. Storing the country and
DERIVING the member state -- the shape :class:`~domain.invoices.Invoice` has
always used -- is what separates the four situations again.

These tests pin that separation. They assert on the country authority's own
verdicts rather than on a hand-written list of third countries, so a code moving
between the catalogues moves here with it.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.core.errors.hierarchy import InternalInvariantError
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.iva.classification import require_iva_territorial_scope

from ....tests.country_vocabulary_specimens import an_uncatalogued_alpha2
from ...calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ...iva.establishment import StatedCountryCodeStatus, stated_country_code_status, territorial_scope_for_country
from ...iva.schema import IvaTerritorialScope
from ..enums import TransactionDirection
from ..models import Transaction, load_transaction, load_transaction_json
from ..raw_transaction import RawProvenance, RawTransaction, SourceFormat

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    """Validate every ledger row inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as active:
        yield active


def _transaction(
    *,
    counterparty_country: str | None,
    booked: date = date(2026, 4, 10),
    authority: PinnedAuthorityOperation,
) -> Transaction:
    return load_transaction(
        {
            "raw": RawTransaction(
                provider_transaction_id="row-1",
                booked_date=booked,
                value_date=booked,
                amount=Decimal("100.00"),
                currency="EUR",
                counterparty="Acme Inc",
                description="Consultancy",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="a" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.CSV,
                    ingested_at=datetime(2026, 4, 14, 9, 0, tzinfo=UTC),
                    provider_name="CSV provider",
                ),
                raw_fields={},
            ),
            "direction": TransactionDirection.INCOMING,
            "source_jurisdiction": None,
            "group_label": None,
            "counterparty_country": counterparty_country,
        },
        authority=authority,
    )


def test_a_third_country_establishment_is_recordable_at_all(operation: PinnedAuthorityOperation) -> None:
    """The capability the enum-typed field structurally lacked.

    Asserted against :func:`territorial_scope_for_country` rather than against
    the string ``"US"``, because the claim is not that the code round-trips --
    it is that the stored value RESOLVES to a third country, which is what a
    gate downstream has to be able to ask.
    """
    transaction = _transaction(counterparty_country="US", authority=operation)

    assert transaction.counterparty_country == "US"
    assert territorial_scope_for_country(
        transaction.counterparty_country, operation=operation, effective_date=_ON_DATE
    ) == require_iva_territorial_scope("third_country", operation=operation, effective_date=_ON_DATE)


def test_the_member_state_is_derived_and_never_stored_twice(operation: PinnedAuthorityOperation) -> None:
    """One establishment fact, one home.

    Two stored copies of one fact can disagree, and the disagreement is silent.
    ``counterparty_eu_member_state`` is therefore a read-only projection: this
    asserts it derives correctly AND that it cannot be set independently.
    """
    assert _transaction(counterparty_country="DE", authority=operation).counterparty_eu_member_state_for(
        operation
    ) == require_eu_member_state("DE", authority=operation)
    assert (
        _transaction(counterparty_country="US", authority=operation).counterparty_eu_member_state_for(operation) is None
    )

    with pytest.raises(ValidationError):
        load_transaction(
            {
                **_transaction(counterparty_country="DE", authority=operation).model_dump(),
                "counterparty_eu_member_state": "fr",
            },
            authority=operation,
        )


def test_the_membership_is_decided_on_the_rows_own_date_across_the_support_envelope(
    operation: PinnedAuthorityOperation,
) -> None:
    """A row at the envelope's floor and one at its horizon both resolve their membership."""
    envelope = operation.supported_filing_years().date_envelope()
    for booked in (envelope.floor, envelope.horizon):
        row = _transaction(counterparty_country="DE", booked=booked, authority=operation)
        assert row.counterparty_eu_member_state_for(operation) == require_eu_member_state(
            "DE", effective_date=booked, authority=operation
        )


def test_a_row_dated_outside_the_envelope_is_not_decided_on_the_run_date(operation: PinnedAuthorityOperation) -> None:
    """The membership read takes the row's date: a date below the floor is answered from the nearest edition."""
    envelope = operation.supported_filing_years().date_envelope()
    below_floor = date(envelope.floor.year - 1, 6, 1)
    row = _transaction(counterparty_country="DE", booked=below_floor, authority=operation)

    assert row.counterparty_eu_member_state_for(operation) == require_eu_member_state(
        "DE", effective_date=below_floor, authority=operation
    )


@pytest.mark.parametrize("country", ("US", "XX"))
def test_a_country_that_names_no_member_state_derives_none(country: str, operation: PinnedAuthorityOperation) -> None:
    assert (
        _transaction(counterparty_country=country, authority=operation).counterparty_eu_member_state_for(operation)
        is None
    )


def test_a_missing_authority_scope_is_refused_rather_than_read_as_outside_the_union(
    operation: PinnedAuthorityOperation,
) -> None:
    """``None`` claims the country names no Member State; without a scope nobody knows.

    Read in an empty context, the accessor must surface the missing scope. Turning
    it into ``None`` would let an EU counterparty look like a third-country one.
    """
    transaction = _transaction(counterparty_country="DE", authority=operation)

    with pytest.raises(InternalInvariantError, match="requires an explicit generation-pinned governed-fact scope"):
        contextvars.Context().run(lambda: transaction.counterparty_eu_member_state)


@pytest.mark.parametrize(
    ("country", "scope", "status"),
    (
        ("DE", IvaTerritorialScope.from_registry("eu_member"), StatedCountryCodeStatus.CATALOGUED),
        ("US", IvaTerritorialScope.from_registry("third_country"), StatedCountryCodeStatus.CATALOGUED),
        ("XX", None, StatedCountryCodeStatus.UNASSIGNED),
        (an_uncatalogued_alpha2(), None, StatedCountryCodeStatus.UNCATALOGUED),
        (None, None, None),
    ),
)
def test_the_four_ways_a_row_can_fail_to_name_a_third_country_stay_distinct(
    country: str | None,
    scope: IvaTerritorialScope | None,
    status: StatedCountryCodeStatus | None,
    operation: PinnedAuthorityOperation,
) -> None:
    """Every one of these used to be the same value: ``None``.

    ``XX`` is a reserved ISO pair that denotes nothing by construction, so it is
    the operator's typo. The derived specimen is a REAL third country the bundled
    vocabulary does not carry, so it is this codebase's catalogue gap -- and it
    is the case that stops "does not resolve" from being read as "not a third
    country". Derived rather than named, because which country is outside the
    vocabulary changes as rows are written and the property is what is under
    test.
    ``None`` is an unrecorded fact. Only ``US`` may license export treatment.
    """
    transaction = _transaction(counterparty_country=country, authority=operation)

    assert transaction.counterparty_country == country
    assert (
        territorial_scope_for_country(transaction.counterparty_country, operation=operation, effective_date=_ON_DATE)
        == scope
    )
    assert stated_country_code_status(transaction.counterparty_country, operation=operation) is status


@pytest.mark.parametrize("malformed", ("USA", "us", "1E", "U", ""))
def test_a_code_that_is_not_a_well_formed_alpha_2_pair_is_refused(
    malformed: str,
    operation: PinnedAuthorityOperation,
) -> None:
    """Shape is refused at construction; MEMBERSHIP deliberately is not.

    The uncatalogued case above proves why: a membership check here would make a
    genuine third country unrecordable the moment the bundled vocabulary lagged
    reality, which trades a silent wrong answer for a silent missing one.
    """
    with pytest.raises(ValidationError):
        _transaction(counterparty_country=malformed, authority=operation)


def test_the_stored_country_survives_a_strict_json_round_trip(operation: PinnedAuthorityOperation) -> None:
    """The fact must survive the persistence boundary, not just construction.

    A field that validates and then does not persist would leave the gate
    reading ``None`` again on every reload -- the same blank, one layer down.
    """
    original = _transaction(counterparty_country="US", authority=operation)

    restored = load_transaction_json(original.model_dump_json(), authority=operation)

    assert restored == original
    assert restored.counterparty_country == "US"
    assert territorial_scope_for_country(
        restored.counterparty_country, operation=operation, effective_date=_ON_DATE
    ) == require_iva_territorial_scope("third_country", operation=operation, effective_date=_ON_DATE)
