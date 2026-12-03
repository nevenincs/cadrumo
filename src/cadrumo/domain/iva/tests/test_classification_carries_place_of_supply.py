"""A classification carries the provision that placed it, or it refuses.

The decision table's predicates say WHERE an operation lands; until the result
carried its grounding, the article that establishes the landing lived only in
Python prose. These tests exercise the real resolver against the real bundled
table and hold four properties.

The provision is keyed by the RULE and never by the category. Arts. 68, 69 and
70 fork on goods versus services, so two rules can reach one category from
different articles; a category-keyed answer would flatten that.

An absent nature is a finding. A rule whose provisions do not fix whether goods
or services were supplied carries a row that is present, grounded, and silent on
the axis -- which is a claim about the statute, and is readable as different from
both a stamped nature and a resolution that never happened.

A resolution that cannot be performed raises. It does not arrive as an absent
field, because an absent field is what a hand-built result carries and the two
must stay apart.

The resolution consults the transaction date, so a rule whose grounding stops
covering a year stops answering for it.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years

from ..classification import CustomerTaxStatus, IvaInvoiceClassificationCriteria, TransactionKind
from ..errors import IvaCatalogueError
from ..place_of_supply import place_of_supply_rule
from ..schema import EUMemberState, InvoiceKind, IvaCategory, IvaRateKind, IvaTerritorialScope
from ..supply_nature import SupplyNature
from .classification_authority_support import classify_with_registry_rules

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_SUPPORT = published_supported_filing_years()
assert _SUPPORT is not None, "the bundled registry declares no supported filing years"

_GROUNDED_DAY = date(_SUPPORT.horizon, 6, 15)
"""A day inside the authored support span."""

_FIRST_GROUNDED_DAY = date(_SUPPORT.floor, 1, 1)
_LAST_GROUNDED_DAY = date(_SUPPORT.horizon, 12, 31)
_BEFORE_GROUNDING = _FIRST_GROUNDED_DAY - timedelta(days=1)
_AFTER_GROUNDING = _LAST_GROUNDED_DAY + timedelta(days=1)


def _services_b2b_eu_outbound(*, on: date = _GROUNDED_DAY) -> IvaInvoiceClassificationCriteria:
    """A B2B service supplied from the peninsula to a German-identified acquirer (``R12``)."""
    return IvaInvoiceClassificationCriteria(
        transaction_date=on,
        issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_residency=IvaTerritorialScope.from_registry("eu_member"),
        customer_identification_state=EUMemberState.from_registry("de"),
        customer_tax_status=CustomerTaxStatus.from_registry("b2b_iva_registered"),
        kind=TransactionKind("services_general"),
        direction=InvoiceKind.ISSUED,
    )


def _services_b2b_third_country() -> IvaInvoiceClassificationCriteria:
    """A B2B service from the peninsula to a business established outside the Union (``R22``)."""
    return IvaInvoiceClassificationCriteria(
        transaction_date=_GROUNDED_DAY,
        issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_residency=IvaTerritorialScope.from_registry("third_country"),
        customer_tax_status=CustomerTaxStatus.from_registry("b2b_iva_registered"),
        kind=TransactionKind("services_general"),
        direction=InvoiceKind.ISSUED,
    )


def _union_scheme_distance_sale() -> IvaInvoiceClassificationCriteria:
    """A B2C goods distance sale into the Union declared through the Union scheme (``R17``)."""
    return IvaInvoiceClassificationCriteria(
        transaction_date=_GROUNDED_DAY,
        issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_residency=IvaTerritorialScope.from_registry("eu_member"),
        customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
        kind=TransactionKind("oss_union_goods_distance_sale"),
        direction=InvoiceKind.ISSUED,
    )


def _domestic_at_general_rate(*, on: date = _GROUNDED_DAY) -> IvaInvoiceClassificationCriteria:
    """An ES-to-ES supply settled by its rate tier (``R05``)."""
    return IvaInvoiceClassificationCriteria(
        transaction_date=on,
        issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_residency=IvaTerritorialScope.from_registry("es_mainland"),
        customer_tax_status=CustomerTaxStatus.from_registry("b2b_iva_registered"),
        kind=TransactionKind("services_general"),
        direction=InvoiceKind.ISSUED,
        rate_tier=IvaRateKind("general"),
    )


def test_cross_border_result_carries_its_governing_article_and_nature() -> None:
    """``R12`` arrives with art. 69 as its establishing provision and the services nature."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = classify_with_registry_rules(_services_b2b_eu_outbound(), operation=_authority_operation_for_test)

        assert result.matched_rule_id == "R12_services_b2b_eu_outbound"
        grounding = result.place_of_supply
        assert grounding is not None
        assert grounding.rule_id == result.matched_rule_id
        assert grounding.establishing_reference == "ley-37-1992:art-69"
        assert grounding.establishing_reference in grounding.legal_references
        assert grounding.supply_nature is SupplyNature.SERVICES
        # The stamped nature is the table's, not a second opinion assembled in the
        # classifier: it must equal what the owning module answers for the same
        # rule on the same day.
        assert (
            grounding.supply_nature
            == place_of_supply_rule(
                result.matched_rule_id,
                on=_GROUNDED_DAY,
                operation=_authority_operation_for_test,
                projected_year=_GROUNDED_DAY.year,
            ).supply_nature
        )


def test_a_silent_nature_is_present_and_grounded_rather_than_missing() -> None:
    """``R05`` carries a grounded row whose articles say nothing about the nature."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = classify_with_registry_rules(_domestic_at_general_rate(), operation=_authority_operation_for_test)

        assert result.matched_rule_id == "R05_domestic_at_rate_tier"
        grounding = result.place_of_supply
        # Present: something was resolved.
        assert grounding is not None
        # Grounded: it cites articles and names the one that decides, so the
        # silence below is not an unfinished row.
        assert not grounding.legal_basis_exempt
        assert grounding.legal_references
        assert grounding.establishing_reference == "ley-37-1992:art-68"
        # Silent: both placement rules put the operation in the same territory, so
        # the articles fix no nature and the rate tier settles the treatment.
        assert grounding.supply_nature is None


def test_a_resolution_that_cannot_be_performed_raises_instead_of_arriving_absent() -> None:
    """The failure mode is an exception, which is what keeps it apart from a silent nature.

    Run beside :func:`test_a_silent_nature_is_present_and_grounded_rather_than_missing`
    the pair is the whole distinction: there, ``place_of_supply`` is present and
    ``supply_nature`` is ``None``; here nothing is returned at all. Neither
    state can be mistaken for the other, and neither is the ``None`` field a
    hand-assembled result carries.
    """
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        pytest.raises(IvaCatalogueError, match=r"place-of-supply|grounding"),
    ):
        place_of_supply_rule(
            "R_not_declared",
            on=_GROUNDED_DAY,
            operation=_authority_operation_for_test,
            projected_year=_GROUNDED_DAY.year,
        )


def test_the_provision_is_resolved_from_the_rule_and_not_from_the_category() -> None:
    """Two rules reaching one category carry different articles and different natures.

    ``R22`` and ``R17`` both resolve to
    ``IvaCategory("operacion_no_sujeta")``, and they rest
    on different provisions: art. 69 locates the service, art. 68 locates the
    goods. A grounding derived from the category could not tell them apart.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        services = classify_with_registry_rules(_services_b2b_third_country(), operation=_authority_operation_for_test)
        goods = classify_with_registry_rules(_union_scheme_distance_sale(), operation=_authority_operation_for_test)

        assert services.matched_rule_id == "R22_services_outbound_b2b"
        assert goods.matched_rule_id == "R17_oss_union_goods_distance_sale"
        assert services.category == goods.category == IvaCategory("operacion_no_sujeta")
        assert services.matched_rule_id != goods.matched_rule_id

        services_grounding = services.place_of_supply
        goods_grounding = goods.place_of_supply
        assert services_grounding is not None
        assert goods_grounding is not None
        assert services_grounding.establishing_reference == "ley-37-1992:art-69"
        assert goods_grounding.establishing_reference == "ley-37-1992:art-68"
        assert services_grounding.establishing_reference != goods_grounding.establishing_reference
        assert services_grounding.supply_nature is SupplyNature.SERVICES
        assert goods_grounding.supply_nature is SupplyNature.GOODS


def test_the_grounding_is_resolved_against_the_transaction_date() -> None:
    """The same rule answers inside its declared span and refuses outside it.

    Every row in the bundled table declares one span, so there is no year at
    which a rule's provision or nature CHANGES to assert against. What is
    assertable, and what this holds, is that the date is consulted rather than
    ignored: the first and last grounded days resolve, and the days either side
    of them refuse. A row whose span later stops short of a filing year will
    stop answering for it here rather than answering from a rule that no longer
    applies.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        for day in (_FIRST_GROUNDED_DAY, _LAST_GROUNDED_DAY):
            grounding = classify_with_registry_rules(
                _services_b2b_eu_outbound(on=day), operation=_authority_operation_for_test
            ).place_of_supply
            assert grounding is not None
            assert grounding.establishing_reference == "ley-37-1992:art-69"
            assert grounding.window is not None
            assert grounding.window.covers_year(day.year)

        # Below the supported floor the support gate refuses; above the horizon
        # the registry carries the newest authored grounding forward.
        with pytest.raises(RegistryValidationError, match="outside the supported filing years"):
            classify_with_registry_rules(
                _services_b2b_eu_outbound(on=_BEFORE_GROUNDING), operation=_authority_operation_for_test
            )
        carried = classify_with_registry_rules(
            _services_b2b_eu_outbound(on=_AFTER_GROUNDING), operation=_authority_operation_for_test
        ).place_of_supply
        at_horizon = classify_with_registry_rules(
            _services_b2b_eu_outbound(on=_LAST_GROUNDED_DAY), operation=_authority_operation_for_test
        ).place_of_supply
        assert carried is not None
        assert carried == at_horizon


def test_the_fallthrough_carries_the_row_that_says_it_grounds_nothing() -> None:
    """``R99`` is stamped too, with the exempt row rather than with an absence.

    An unclassifiable operation codifies no treatment, so its row cites no
    provision by declaration. Carrying that row is what lets a consumer read
    "the table says there is nothing to cite here" instead of guessing at an
    empty field.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        unclassifiable = IvaInvoiceClassificationCriteria(
            transaction_date=_GROUNDED_DAY,
            issuer_residency=IvaTerritorialScope.from_registry("third_country"),
            customer_residency=IvaTerritorialScope.from_registry("third_country"),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("services_general"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(unclassifiable, operation=_authority_operation_for_test)

        assert result.category == IvaCategory("unknown")
        grounding = result.place_of_supply
        assert grounding is not None
        assert grounding.rule_id == "R99_fallthrough"
        assert grounding.legal_basis_exempt
        assert grounding.legal_references == ()
        assert grounding.supply_nature is None
