"""Tests for the Modelo 111 retenciones aggregator."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....core.aggregation import BindingSourceKind, RetencionScheme
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.retenciones_bindings import resolve_retenciones_aggregation_binding_row_values
from ....domain.calculations.registry.tests.authored_editions import revision_covering
from ....domain.calculations.registry.withholding_party_rows import DeclaredWithholdingParty
from ....domain.filing.declared_party_name import DeclaredPartyFilingName, DeclaredPartyKind
from ....domain.filing.declared_party_name_filing import PartyNameRefusals
from ....domain.filing.errors import FilingExportDeclaredPartyNameMissingError
from ..retenciones import (
    Modelo180PropertyEvidence,
    Modelo180StructuredAddress,
    RetencionesAggregation,
    RetencionObservation,
    aggregate_retenciones_111,
    aggregate_retenciones_115,
    aggregate_retenciones_123,
    aggregate_retenciones_180,
    aggregate_retenciones_190,
    aggregate_retenciones_193,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_P_2025_Q1 = Period.from_year_and_code(2025, "1T")
_P_2025_ANNUAL = Period.from_year_and_code(2025, "0A")


def _obs(
    *,
    nif: str,
    scheme: RetencionScheme,
    base: str,
    retencion: str,
    name: str = "",
    source_kind: BindingSourceKind = BindingSourceKind.LEDGER_TRANSACTION,
    source_id: str = "tx-001",
    accrued: str = "2025-03-15",
    property_detail: Modelo180PropertyEvidence | None = None,
) -> RetencionObservation:
    return RetencionObservation(
        source_kind=source_kind,
        source_object_id=source_id,
        perceptor_nif=nif,
        perceptor_name=name,
        scheme=scheme,
        taxable_base=Decimal(base),
        retencion_amount=Decimal(retencion),
        accrued_on=accrued,
        modelo_180_property=property_detail,
    )


def _property(key: str, cadastral_reference: str) -> Modelo180PropertyEvidence:
    return Modelo180PropertyEvidence(
        property_key=key,
        situation="1",
        cadastral_reference=cadastral_reference,
        recipient_province_code="28",
        modality="1",
        accrual_year=2025,
        withholding_percentage=Decimal("19.00"),
        address=Modelo180StructuredAddress(
            province_code="28",
            municipality_code="28079",
            municipality="Madrid",
            locality="Madrid",
            postal_code="28001",
            street_type="CL",
            street_name="Ejemplo",
            number_type="NUM",
            house_number="1",
        ),
    )


class TestObservationContract:
    def test_observation_rejects_bare_invoice_source_kind(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="source_kind"):
            RetencionObservation.model_validate(
                {
                    "source_kind": "invoice",
                    "source_object_id": "x",
                    "perceptor_nif": "A1",
                    "scheme": RetencionScheme("rendimientos_trabajo"),
                    "taxable_base": Decimal("0"),
                    "retencion_amount": Decimal("0"),
                    "accrued_on": "2025-01-01",
                },
            )

    def test_observation_rejects_non_retenciones_source_kind_member(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="unsupported"):
            RetencionObservation(
                source_kind=BindingSourceKind.RETENCIONES_AGGREGATION,
                source_object_id="x",
                perceptor_nif="A1",
                scheme=RetencionScheme("rendimientos_trabajo"),
                taxable_base=Decimal("0"),
                retencion_amount=Decimal("0"),
                accrued_on="2025-01-01",
            )

    def test_observation_accepts_canonical_source_kinds(self) -> None:
        expected = {
            BindingSourceKind.LEDGER_TRANSACTION,
            BindingSourceKind.PURCHASE_INVOICE_EVIDENCE,
            BindingSourceKind.PAYABLE_INVOICE,
            BindingSourceKind.COLLECTIBLE_INVOICE,
        }
        observed: set[BindingSourceKind] = set()
        for kind in expected:
            obs = _obs(
                nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="0", retencion="0", source_kind=kind
            )
            observed.add(obs.source_kind)
            from_string = _obs(
                nif="A1",
                scheme=RetencionScheme("rendimientos_trabajo"),
                base="0",
                retencion="0",
                source_kind=kind,
            )
            assert from_string.source_kind is kind
        assert observed == expected


class TestAggregate111:
    def test_empty_observations_produces_zero_totals(self, operation: PinnedAuthorityOperation) -> None:
        result = aggregate_retenciones_111((), period=_P_2025_Q1, operation=operation)
        assert result.modelo == "111"
        assert result.period == _P_2025_Q1
        assert result.rollups == ()
        assert result.total_perceptors == 0
        assert result.total_taxable_base == Decimal("0")
        assert result.total_retencion == Decimal("0")

    def test_single_observation_creates_one_rollup(self, operation: PinnedAuthorityOperation) -> None:
        obs = _obs(
            nif="B12345678",
            name="Acme S.L.",
            scheme=RetencionScheme("actividades_economicas"),
            base="1000.00",
            retencion="150.00",
        )
        result = aggregate_retenciones_111((obs,), period=_P_2025_Q1, operation=operation)
        assert len(result.rollups) == 1
        row = result.rollups[0]
        assert row.source_kind is BindingSourceKind.LEDGER_TRANSACTION
        assert row.perceptor_nif == "B12345678"
        assert row.perceptor_name == "Acme S.L."
        assert row.scheme == RetencionScheme("actividades_economicas")
        assert row.observations_count == 1
        assert row.total_taxable_base == Decimal("1000.00")
        assert row.total_retencion == Decimal("150.00")
        assert result.total_perceptors == 1

    def test_multiple_observations_same_perceptor_and_scheme_sum(self, operation: PinnedAuthorityOperation) -> None:
        obs_a = _obs(
            nif="B1",
            scheme=RetencionScheme("rendimientos_trabajo"),
            base="500.00",
            retencion="75.00",
            source_id="tx-1",
        )
        obs_b = _obs(
            nif="B1",
            scheme=RetencionScheme("rendimientos_trabajo"),
            base="700.00",
            retencion="105.00",
            source_id="tx-2",
        )
        result = aggregate_retenciones_111((obs_a, obs_b), period=_P_2025_Q1, operation=operation)
        assert len(result.rollups) == 1
        assert result.rollups[0].observations_count == 2
        assert result.rollups[0].total_taxable_base == Decimal("1200.00")
        assert result.rollups[0].total_retencion == Decimal("180.00")

    def test_same_perceptor_different_schemes_yield_separate_rollups(self, operation: PinnedAuthorityOperation) -> None:
        obs_work = _obs(
            nif="B1",
            scheme=RetencionScheme("rendimientos_trabajo"),
            base="500.00",
            retencion="75.00",
            source_id="tx-1",
        )
        obs_econ = _obs(
            nif="B1",
            scheme=RetencionScheme("actividades_economicas"),
            base="700.00",
            retencion="105.00",
            source_id="tx-2",
        )
        result = aggregate_retenciones_111((obs_work, obs_econ), period=_P_2025_Q1, operation=operation)
        assert len(result.rollups) == 2
        schemes = {row.scheme for row in result.rollups}
        assert schemes == {RetencionScheme("rendimientos_trabajo"), RetencionScheme("actividades_economicas")}
        # Same perceptor counted once
        assert result.total_perceptors == 1

    def test_distinct_perceptors_count_separately(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="100", retencion="15", source_id="t1"),
            _obs(nif="A2", scheme=RetencionScheme("rendimientos_trabajo"), base="200", retencion="30", source_id="t2"),
            _obs(nif="A3", scheme=RetencionScheme("rendimientos_trabajo"), base="300", retencion="45", source_id="t3"),
        )
        result = aggregate_retenciones_111(observations, period=_P_2025_Q1, operation=operation)
        assert result.total_perceptors == 3
        assert result.total_taxable_base == Decimal("600")
        assert result.total_retencion == Decimal("90")

    def test_rollups_sort_deterministically_by_perceptor_then_scheme(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="Z1", scheme=RetencionScheme("rendimientos_trabajo"), base="100", retencion="15", source_id="t1"),
            _obs(
                nif="A1", scheme=RetencionScheme("actividades_economicas"), base="200", retencion="30", source_id="t2"
            ),
            _obs(nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="300", retencion="45", source_id="t3"),
        )
        result = aggregate_retenciones_111(observations, period=_P_2025_Q1, operation=operation)
        keys = [(row.perceptor_nif, row.scheme.value) for row in result.rollups]
        assert keys == sorted(keys)

    def test_aggregation_is_input_order_invariant(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="100", retencion="15", source_id="t1"),
            _obs(nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="200", retencion="30", source_id="t2"),
        )
        forward = aggregate_retenciones_111(observations, period=_P_2025_Q1, operation=operation)
        reverse = aggregate_retenciones_111(tuple(reversed(observations)), period=_P_2025_Q1, operation=operation)
        assert forward.model_dump_json() == reverse.model_dump_json()

    def test_unregistered_modelo_raises_domain_error(self) -> None:
        from ..errors import AggregationUnsupportedModeloError
        from ..grouping import filter_observations_for_modelo

        with pytest.raises(AggregationUnsupportedModeloError):
            filter_observations_for_modelo(
                (),
                modelo="347",
                catalogue={"111": frozenset()},
                attribute_fn=lambda obs: obs.scheme,
                aggregator_label="retenciones aggregator",
            )


class TestAggregate123:
    def test_123_aggregates_capital_income_schemes(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="B1", scheme=RetencionScheme("intereses"), base="500", retencion="95", source_id="c1"),
            _obs(nif="B1", scheme=RetencionScheme("dividendos"), base="1000", retencion="190", source_id="c2"),
            _obs(nif="B1", scheme=RetencionScheme("rendimientos_trabajo"), base="999", retencion="150", source_id="c3"),
        )
        result = aggregate_retenciones_123(observations, period=_P_2025_Q1, operation=operation)
        assert result.modelo == "123"
        # WORK_INCOME observation is filtered out (not in 123 catalogue)
        assert len(result.rollups) == 2
        schemes = {row.scheme for row in result.rollups}
        assert schemes == {RetencionScheme("intereses"), RetencionScheme("dividendos")}

    def test_123_other_scheme_included(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(
                nif="B1", scheme=RetencionScheme("otros_capital_mobiliario"), base="300", retencion="57", source_id="c1"
            ),
        )
        result = aggregate_retenciones_123(observations, period=_P_2025_Q1, operation=operation)
        assert len(result.rollups) == 1
        assert result.rollups[0].scheme == RetencionScheme("otros_capital_mobiliario")


class TestAggregate180190193:
    def test_180_widens_115_observations_to_annual_period(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(
                nif="L1",
                scheme=RetencionScheme("arrendamiento_urbano"),
                base="2000",
                retencion="380",
                source_id="r1",
                property_detail=_property("office-a", "1234567VK4713S0001AA"),
            ),
            _obs(
                nif="L1",
                scheme=RetencionScheme("arrendamiento_urbano"),
                base="2000",
                retencion="380",
                source_id="r2",
                property_detail=_property("office-b", "1234567VK4713S0002BB"),
            ),
        )
        result = aggregate_retenciones_180(observations, period=_P_2025_ANNUAL, operation=operation)
        assert result.modelo == "180"
        assert result.period == _P_2025_ANNUAL
        assert result.total_taxable_base == Decimal("4000")
        assert result.total_retencion == Decimal("760")
        assert result.total_perceptors == 1
        assert result.type2_record_count == 2
        assert {row.property_detail.property_key for row in result.type2_rows} == {"office-a", "office-b"}

    def test_180_groups_repeated_property_allocations_and_refuses_missing_detail(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        detail = _property("office-a", "1234567VK4713S0001AA")
        observations = (
            _obs(
                nif="L1",
                scheme=RetencionScheme("arrendamiento_urbano"),
                base="500",
                retencion="95",
                source_id="q1",
                property_detail=detail,
            ),
            _obs(
                nif="L1",
                scheme=RetencionScheme("arrendamiento_urbano"),
                base="700",
                retencion="133",
                source_id="q2",
                property_detail=detail,
            ),
        )
        result = aggregate_retenciones_180(observations, period=_P_2025_ANNUAL, operation=operation)
        assert result.type2_record_count == 1
        assert result.type2_rows[0].observations_count == 2
        assert result.type2_rows[0].taxable_base == Decimal("1200")
        assert result.type2_rows[0].retencion_amount == Decimal("228")

        with pytest.raises(ValueError, match="annual detail is incomplete"):
            aggregate_retenciones_180(
                (observations[0].model_copy(update={"modelo_180_property": None}),),
                period=_P_2025_ANNUAL,
                operation=operation,
            )

    def test_190_widens_111_observations_to_annual_period(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(
                nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="1000", retencion="150", source_id="t1"
            ),
            _obs(
                nif="A2",
                scheme=RetencionScheme("actividades_profesionales"),
                base="500",
                retencion="75",
                source_id="t2",
            ),
        )
        result = aggregate_retenciones_190(observations, period=_P_2025_ANNUAL, operation=operation)
        assert result.modelo == "190"
        assert result.total_perceptors == 2

    def test_193_widens_123_observations_to_annual_period(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="B1", scheme=RetencionScheme("dividendos"), base="800", retencion="152", source_id="c1"),
            _obs(nif="B2", scheme=RetencionScheme("intereses"), base="200", retencion="38", source_id="c2"),
        )
        result = aggregate_retenciones_193(observations, period=_P_2025_ANNUAL, operation=operation)
        assert result.modelo == "193"
        assert result.total_perceptors == 2
        assert result.total_retencion == Decimal("190")


class TestAggregate115:
    def test_115_filters_to_urban_rental_only(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="L1", scheme=RetencionScheme("arrendamiento_urbano"), base="800", retencion="152", source_id="r1"),
            _obs(nif="L1", scheme=RetencionScheme("rendimientos_trabajo"), base="100", retencion="15", source_id="r2"),
        )
        result = aggregate_retenciones_115(observations, period=_P_2025_Q1, operation=operation)
        assert result.modelo == "115"
        assert len(result.rollups) == 1
        row = result.rollups[0]
        assert row.scheme == RetencionScheme("arrendamiento_urbano")
        assert row.total_taxable_base == Decimal("800")
        assert row.total_retencion == Decimal("152")

    def test_115_sums_per_landlord_nif(self, operation: PinnedAuthorityOperation) -> None:
        observations = (
            _obs(nif="L1", scheme=RetencionScheme("arrendamiento_urbano"), base="500", retencion="95", source_id="r1"),
            _obs(nif="L1", scheme=RetencionScheme("arrendamiento_urbano"), base="500", retencion="95", source_id="r2"),
            _obs(nif="L2", scheme=RetencionScheme("arrendamiento_urbano"), base="700", retencion="133", source_id="r3"),
        )
        result = aggregate_retenciones_115(observations, period=_P_2025_Q1, operation=operation)
        assert result.total_perceptors == 2
        l1 = next(row for row in result.rollups if row.perceptor_nif == "L1")
        assert l1.observations_count == 2
        assert l1.total_taxable_base == Decimal("1000")
        assert l1.total_retencion == Decimal("190")

    def test_115_empty_input_returns_zero_totals(self, operation: PinnedAuthorityOperation) -> None:
        result = aggregate_retenciones_115((), period=_P_2025_Q1, operation=operation)
        assert result.modelo == "115"
        assert result.rollups == ()
        assert result.total_perceptors == 0


class TestAggregationInvariants:
    def test_totals_must_match_rollups(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="!= sum of rollups"):
            RetencionesAggregation(
                modelo="111",
                period=_P_2025_Q1,
                rollups=(),
                total_perceptors=0,
                total_taxable_base=Decimal("999"),
                total_retencion=Decimal("0"),
            )

    def test_combined_period_string_is_not_coerced(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="Period"):
            RetencionesAggregation.model_validate(
                {
                    "modelo": "111",
                    "period": "2025Q1",
                    "rollups": (),
                    "total_perceptors": 0,
                    "total_taxable_base": Decimal("0"),
                    "total_retencion": Decimal("0"),
                },
            )

    def test_period_dict_is_not_coerced(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="Period"):
            RetencionesAggregation.model_validate(
                {
                    "modelo": "111",
                    "period": {"filing_year": 2025, "code": "1T"},
                    "rollups": (),
                    "total_perceptors": 0,
                    "total_taxable_base": Decimal("0"),
                    "total_retencion": Decimal("0"),
                },
            )

    def test_perceptor_count_must_match_distinct_nifs(self, operation: PinnedAuthorityOperation) -> None:
        from pydantic import ValidationError

        row = aggregate_retenciones_111(
            (
                _obs(
                    nif="A1", scheme=RetencionScheme("rendimientos_trabajo"), base="100", retencion="15", source_id="t1"
                ),
            ),
            period=_P_2025_Q1,
            operation=operation,
        ).rollups[0]
        with pytest.raises(ValidationError, match="distinct perceptor"):
            RetencionesAggregation(
                modelo="111",
                period=_P_2025_Q1,
                rollups=(row,),
                total_perceptors=99,
                total_taxable_base=row.total_taxable_base,
                total_retencion=row.total_retencion,
            )


ValidationError = __import__("pydantic").ValidationError


class TestAccruedDateAuthority:
    """``accrued_on`` is admitted by the canonical date authority, not a length bound."""

    @pytest.mark.parametrize("impossible", ["2026-99-99", "2026-02-30", "2025-13-01"])
    def test_impossible_accrued_dates_are_refused(self, impossible: str) -> None:
        """An impossible calendar date never reaches a rollup or the encrypted store.

        ``accrued_on`` was bounded by string length alone, so a ten-character
        non-date was summed and counted exactly like a real accrual, and the
        per-perceptor store persisted it as declared evidence.
        """
        with pytest.raises(ValidationError):
            _obs(
                nif="00001500M",
                scheme=RetencionScheme("actividades_economicas"),
                base="100",
                retencion="15",
                accrued=impossible,
            )

    @pytest.mark.parametrize("malformed", ["20260301", "2026-3-1", "01-03-2026"])
    def test_non_extended_iso_accrued_dates_are_refused(self, malformed: str) -> None:
        """Only the extended ``YYYY-MM-DD`` wire form is admitted."""
        with pytest.raises(ValidationError):
            _obs(
                nif="00001500M",
                scheme=RetencionScheme("actividades_economicas"),
                base="100",
                retencion="15",
                accrued=malformed,
            )

    def test_valid_accrued_date_is_admitted_and_aggregates(self, operation: PinnedAuthorityOperation) -> None:
        """The positive control: a real accrual date is admitted and rolls up."""
        observation = _obs(
            nif="00001500M",
            scheme=RetencionScheme("actividades_economicas"),
            base="100",
            retencion="15",
            accrued="2026-03-01",
        )
        assert observation.accrued_on == "2026-03-01"
        aggregation = aggregate_retenciones_111(
            (observation,), period=Period.from_year_and_code(2026, "1T"), operation=operation
        )
        assert aggregation.total_perceptors == 1


class TestModelo180ProvinceAndPostcodeShape:
    """The diseño's provincia fields carry the closed 01-52 table, not any two digits."""

    @staticmethod
    def _address(**overrides: str) -> Modelo180StructuredAddress:
        fields = {
            "province_code": "28",
            "municipality_code": "28079",
            "municipality": "Madrid",
            "locality": "Madrid",
            "postal_code": "28001",
            "street_type": "CL",
            "street_name": "Ejemplo",
            "number_type": "NUM",
            "house_number": "1",
        }
        return Modelo180StructuredAddress.model_validate({**fields, **overrides})

    @pytest.mark.parametrize("province", ["01", "09", "10", "49", "50", "52"])
    def test_every_boundary_province_is_admitted(self, province: str) -> None:
        assert (
            self._address(
                province_code=province, municipality_code=f"{province}079", postal_code=f"{province}001"
            ).province_code
            == province
        )

    @pytest.mark.parametrize("province", ["00", "53", "99", "٢٨", "2", "028"])
    def test_a_province_outside_the_table_is_refused(self, province: str) -> None:
        with pytest.raises(ValidationError, match="province_code"):
            self._address(province_code=province)

    @pytest.mark.parametrize("postcode", ["00001", "53001", "99999", "2800", "٢٨٠٠١"])
    def test_a_postcode_outside_the_province_table_is_refused(self, postcode: str) -> None:
        with pytest.raises(ValidationError, match="postal_code"):
            self._address(postal_code=postcode)

    @pytest.mark.parametrize("province", ["00", "53", "99"])
    def test_a_recipient_province_outside_the_table_is_refused(self, province: str) -> None:
        with pytest.raises(ValidationError, match="recipient_province_code"):
            Modelo180PropertyEvidence.model_validate(
                {**_property("p1", "1234567AB1234C0001DE").model_dump(), "recipient_province_code": province}
            )


class TestModelo180PerceptorName:
    """The Modelo 180 perceptor record files the declared filing name, never the name the source printed."""

    _NAME_BINDING = "modelo-180-perceptor-row-name"

    def _aggregation(self, operation: PinnedAuthorityOperation, *, nif: str = "L1") -> RetencionesAggregation:
        return aggregate_retenciones_180(
            (
                _obs(
                    nif=nif,
                    scheme=RetencionScheme("arrendamiento_urbano"),
                    base="1900",
                    retencion="361",
                    source_id="r1",
                    name="NOMBRE IMPRESO SL",
                    property_detail=_property("office-a", "1234567VK4713S0001AA"),
                ),
            ),
            period=_P_2025_ANNUAL,
            operation=operation,
        )

    def _name_cells(
        self,
        operation: PinnedAuthorityOperation,
        parties: tuple[DeclaredWithholdingParty, ...],
        refusals: PartyNameRefusals | None = None,
    ) -> dict[int, object]:
        revision = operation.revision_with_export_layouts(
            "180", str(revision_covering("180", _P_2025_ANNUAL.filing_year).id)
        )
        rows = resolve_retenciones_aggregation_binding_row_values(
            revision, self._aggregation(operation), parties=parties, party_name_refusals=refusals, authority=operation
        )
        return {index: value for (binding, index), value in rows.items() if binding == self._NAME_BINDING}

    def test_the_landlord_row_files_its_declared_razon_social(self, operation: PinnedAuthorityOperation) -> None:
        entity = DeclaredPartyFilingName(kind=DeclaredPartyKind.ENTITY, razon_social="INMUEBLES OLMO SL")
        party = DeclaredWithholdingParty(
            country_code="", party_tax_id="L1", party_handle="a1b2c3d4e5f6", party_filing_name=entity
        )

        assert self._name_cells(operation, (party,)) == {1: "INMUEBLES OLMO SL"}

    def test_a_landlord_with_no_declared_name_is_refused_not_filed_under_the_printed_name(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        refusals = PartyNameRefusals(modelo="180")
        party = DeclaredWithholdingParty(
            country_code="", party_tax_id="L1", party_handle="a1b2c3d4e5f6", party_filing_name=None
        )

        assert self._name_cells(operation, (party,), refusals) == {}
        assert [type(item) for item in refusals.refusals] == [FilingExportDeclaredPartyNameMissingError]
