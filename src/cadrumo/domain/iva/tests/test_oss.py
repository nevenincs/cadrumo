"""Tests for the OSS / IOSS regime substrate."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from ...calculations.registry.eu_member_state_catalogue import require_eu_member_state
from ..classification import CustomerTaxStatus, IvaInvoiceClassificationCriteria, TransactionKind
from ..errors import IvaValidationError
from ..oss import OssIossRegime, resolve_oss_ioss_regime_catalogue
from ..schema import InvoiceKind, IvaCategory, IvaTerritorialScope
from .classification_authority_support import classify_with_registry_rules

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(scope="module", autouse=True)
def _registry_authority_scope() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def test_oss_ioss_regime_catalogue_covers_all_three_esquemas(
    operation: PinnedAuthorityOperation,
) -> None:
    catalogue = resolve_oss_ioss_regime_catalogue(effective_date=date(2025, 6, 15), authority=operation)
    assert len(catalogue.all_regimes) == 3


def test_oss_ioss_regime_string_values_match_registry_selector_keys() -> None:
    assert OssIossRegime("external_scheme").value == "external_scheme"
    assert OssIossRegime("union_scheme").value == "union_scheme"
    assert OssIossRegime("import_scheme").value == "import_scheme"


def test_classifier_routes_oss_union_goods_distance_sale_to_r17() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria(
            transaction_date=date(2025, 6, 15),
            issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
            customer_residency=IvaTerritorialScope.from_registry("eu_member"),
            customer_identification_state=require_eu_member_state("DE", authority=_authority_operation_for_test),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("oss_union_goods_distance_sale"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
        assert result.matched_rule_id == "R17_oss_union_goods_distance_sale"
        assert result.category == IvaCategory("operacion_no_sujeta")


def test_classifier_routes_oss_union_goods_interface_facilitated_to_r18() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria(
            transaction_date=date(2025, 6, 15),
            issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
            customer_residency=IvaTerritorialScope.from_registry("eu_member"),
            customer_identification_state=require_eu_member_state("FR", authority=_authority_operation_for_test),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("oss_union_goods_interface_facilitated"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
        assert result.matched_rule_id == "R18_oss_union_goods_interface_facilitated"
        assert result.category == IvaCategory("operacion_no_sujeta")


def test_classifier_routes_oss_union_services_to_r19() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria(
            transaction_date=date(2025, 6, 15),
            issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
            customer_residency=IvaTerritorialScope.from_registry("eu_member"),
            customer_identification_state=require_eu_member_state("IT", authority=_authority_operation_for_test),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("oss_union_services"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
        assert result.matched_rule_id == "R19_oss_union_services"
        assert result.category == IvaCategory("operacion_no_sujeta")


def test_classifier_routes_external_scheme_services_to_r16() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria(
            transaction_date=date(2025, 6, 15),
            issuer_residency=IvaTerritorialScope.from_registry("third_country"),
            customer_residency=IvaTerritorialScope.from_registry("eu_member"),
            customer_identification_state=require_eu_member_state("ES", authority=_authority_operation_for_test),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("external_scheme_services"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
        assert result.matched_rule_id == "R16_external_scheme_services"
        assert result.category == IvaCategory("operacion_no_sujeta")


def test_classifier_routes_ioss_low_value_distance_sale_to_r23() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria(
            transaction_date=date(2025, 6, 15),
            issuer_residency=IvaTerritorialScope.from_registry("es_mainland"),
            customer_residency=IvaTerritorialScope.from_registry("eu_member"),
            customer_identification_state=require_eu_member_state("DE", authority=_authority_operation_for_test),
            customer_tax_status=CustomerTaxStatus.from_registry("b2c_consumer"),
            kind=TransactionKind("ioss_distance_sale_low_value"),
            direction=InvoiceKind.ISSUED,
        )
        result = classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
        assert result.matched_rule_id == "R23_ioss_distance_sale_low_value"
        assert result.category == IvaCategory("operacion_no_sujeta")


def test_classifier_rejects_retired_digital_b2c_oss_alias() -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        criteria = IvaInvoiceClassificationCriteria.model_validate(
            {
                "transaction_date": date(2025, 6, 15),
                "issuer_residency": IvaTerritorialScope.from_registry("es_mainland"),
                "customer_residency": IvaTerritorialScope.from_registry("eu_member"),
                "customer_identification_state": require_eu_member_state("DE", authority=_authority_operation_for_test),
                "customer_tax_status": CustomerTaxStatus.from_registry("b2c_consumer"),
                "kind": "services_digital_b2c_oss",
                "direction": InvoiceKind.ISSUED,
            },
        )
        with pytest.raises(IvaValidationError, match="services_digital_b2c_oss"):
            classify_with_registry_rules(criteria, operation=_authority_operation_for_test)
