"""Real public-surface tests for typed filing producer snapshots."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.deadlines.models import IVARegime, M303RegimeComposition, M303TaxTerritory

from ....core.errors.hierarchy import CoreValidationError
from ....core.field_origin import FieldOrigin
from ....core.filing_producer_key import FilingProducerKey
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_boundary import load_governed_model_json, validate_governed_model
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....domain.deadlines.models import (
    ChargeAccount,
    ModeloIVAProfile,
    RefundAccount,
    TaxpayerProfile,
)
from ....domain.filing.schema import ModeloDraft, compute_modelo_draft_id, registry_schema_version
from ....domain.modelos.filing_record import FilingDeclarationKind
from ....domain.submission.models import ModeloDraftStatus
from ..export_producer import filing_producer_values
from ..producer_snapshot import (
    AmendmentEvidence,
    ChargeAccountSelection,
    FilingProducerSnapshotError,
    GeneralFilingProfileFacts,
    Modelo111ProfileFacts,
    Modelo202ActivityFacts,
    Modelo202ProducerProfile,
    RefundAccountSelection,
    build_filing_producer_snapshot,
)
from ..producer_snapshot_m200 import Modelo200ProfileFacts
from ..record_field_renderer import (
    m303_complementaria_marker,
    m303_no_activity_marker,
)
from .producer_snapshot_support import (
    PRESENTER_TAX_ID,
    TAXPAYER_TAX_ID,
    elections,
    m303_filing_facts,
    m303_profile,
    producer_snapshot_presenter,
    taxpayer_identity,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


_CHARGE_IBAN = "ES9121000418450200051332"


_REFUND_IBAN = "GB82WEST12345698765432"


@pytest.fixture(autouse=True)
def _generation_pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Run every test inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _marker_draft() -> ModeloDraft:
    """Provide the typed draft context required by computed marker producers."""
    year = filing_year_envelope().horizon
    period = Period.from_year_and_code(year, "1T")
    revision_id = str(revision_serving_period("303", year, "1T").id)
    snapshot_ref = RegistrySnapshotRef(
        modelo="303",
        revision_id=revision_id,
        modelo_year=year,
        period="1T",
    )
    values = ()
    return ModeloDraft(
        draft_id=compute_modelo_draft_id(
            modelo="303",
            period=period,
            profile_tax_id=TAXPAYER_TAX_ID,
            snapshot_ref=snapshot_ref,
            values=values,
        ),
        modelo="303",
        period=period,
        profile_tax_id=TAXPAYER_TAX_ID,
        subject_tax_id=TAXPAYER_TAX_ID,
        snapshot_ref=snapshot_ref,
        status=ModeloDraftStatus.BORRADOR,
        values=values,
        created_at=datetime(1980, 1, 1, tzinfo=UTC),
        updated_at=datetime(1980, 1, 1, tzinfo=UTC),
        schema_version=registry_schema_version(modelo="303", revision_id=revision_id),
    )


def test_presenter_is_required_and_never_derived_from_taxpayer() -> None:
    presenter = producer_snapshot_presenter()
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=presenter,
        model_profile=Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )
    assert snapshot.presenter.tax_id == PRESENTER_TAX_ID
    assert snapshot.taxpayer_tax_id == TAXPAYER_TAX_ID
    producer_values = filing_producer_values(snapshot, authority=pinned_operation_for_tests())
    assert producer_values[FilingProducerKey.PRESENTER_TAX_ID] == PRESENTER_TAX_ID
    assert producer_values[FilingProducerKey.TAXPAYER_TAX_ID] == TAXPAYER_TAX_ID
    with pytest.raises(ValidationError, match="frozen"):
        snapshot.presenter.__setattr__("full_name", "Mutated")


def test_taxpayer_name_facts_are_required_and_not_derived_from_presenter() -> None:
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )
    assert snapshot.taxpayer_identity.full_name == "María García López"
    assert snapshot.taxpayer_identity.full_name != snapshot.presenter.full_name


def test_modelo_111_unknown_profile_fact_refuses_snapshot_but_false_is_valid() -> None:
    operation = pinned_operation_for_tests()
    with pytest.raises(FilingProducerSnapshotError, match="colegio_concertado"):
        build_filing_producer_snapshot(
            modelo=Modelo("111"),
            taxpayer_tax_id=TAXPAYER_TAX_ID,
            taxpayer_identity=taxpayer_identity(),
            presenter=producer_snapshot_presenter(),
            model_profile=Modelo111ProfileFacts(colegio_concertado=None),
            elections=elections(ResultDisposition.NEGATIVA),
            amendment_evidence=None,
            refund_account=None,
            charge_account=None,
            m303_filing_facts=None,
            authority=operation,
        )
    declared_no = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=operation,
    )
    assert declared_no.model_profile == Modelo111ProfileFacts(
        colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR
    )


def test_a_derived_colegio_concertado_no_is_accepted_and_emits_blank() -> None:
    """The no a declarant never had to answer still files, and files as nothing.

    The header is about a concertado teaching centre's payroll. Where the
    profile's conditions for it are positively absent -- no employees, or no
    teaching activity -- the mark follows as a no that nobody attested, carried
    with :attr:`core.field_origin.FieldOrigin.DERIVED`. The producer must accept
    it and the layout must render blank, not an ``X`` and not a refusal.
    """
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo111ProfileFacts(
            colegio_concertado=False,
            colegio_concertado_origin=FieldOrigin.DERIVED,
        ),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )

    assert (
        filing_producer_values(snapshot, authority=pinned_operation_for_tests())[
            FilingProducerKey.M111_COLEGIO_CONCERTADO
        ]
        is False
    )


def test_an_attested_colegio_concertado_is_never_derived() -> None:
    """A yes is the declarant's own statement; nothing concludes it for them."""
    with pytest.raises(ValidationError, match="never derived"):
        Modelo111ProfileFacts(colegio_concertado=True, colegio_concertado_origin=FieldOrigin.DERIVED)


def test_an_answered_colegio_concertado_records_how_it_was_reached() -> None:
    with pytest.raises(ValidationError, match="how it was reached"):
        Modelo111ProfileFacts(colegio_concertado=False)


def test_modelo_202_uses_canonical_taxpayer_profile_without_scalarising_repeatable_cnae() -> None:
    with bundled_indexed_authority().operation():
        taxpayer_profile = TaxpayerProfile(
            tax_id=TAXPAYER_TAX_ID,
            iva=m303_profile(),
            iva_regime=IVARegime("GENERAL"),
            incn_prior_12_months=Decimal("999999.99"),
        )
        facts = Modelo202ProducerProfile(
            taxpayer_profile=taxpayer_profile,
            activities=(Modelo202ActivityFacts(cnae="6201"), Modelo202ActivityFacts(cnae="6202")),
        )
        round_tripped = load_governed_model_json(
            Modelo202ProducerProfile, facts.model_dump_json(), authority=pinned_operation_for_tests()
        )
    assert round_tripped == facts
    assert facts.taxpayer_profile is taxpayer_profile
    assert tuple(activity.cnae for activity in facts.activities) == ("6201", "6202")
    assert "principal" not in facts.model_dump()
    assert "selected" not in facts.model_dump()

    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("202"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=facts,
        elections=elections(ResultDisposition.INGRESO),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )
    # Repeatable activities never become the declared principal CNAE.
    assert (
        filing_producer_values(snapshot, authority=pinned_operation_for_tests())[
            FilingProducerKey.M202_CNAE_ACTIVIDAD_PRINCIPAL
        ]
        is None
    )


def test_modelo_iva_profile_refuses_absent_tax_territory() -> None:
    with pytest.raises(ValidationError, match="tax_territory"):
        ModeloIVAProfile.model_validate({})


def test_modelo_without_specific_producers_requires_explicit_general_profile() -> None:
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("131"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=GeneralFilingProfileFacts(),
        elections=elections(ResultDisposition.INGRESO),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )
    assert type(snapshot.model_profile) is GeneralFilingProfileFacts


def test_disposition_selects_only_the_secure_account_with_the_matching_role() -> None:
    refund_account = RefundAccount(iban=_REFUND_IBAN)
    charge_account = ChargeAccount(iban=_CHARGE_IBAN)
    source_profile = ModeloIVAProfile(
        tax_territory=M303TaxTerritory.from_registry("common_regime"),
        regime_composition=M303RegimeComposition.from_registry("general"),
        redeme_enrolled=False,
        cash_accounting_regime_enrolled=False,
        voluntary_sii_enrolled=False,
        hydrocarbon_deposit_advance_payment_deduction_entitled=False,
    )
    refund_snapshot = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=source_profile,
        elections=elections(ResultDisposition.DEVOLUCION),
        amendment_evidence=None,
        refund_account=refund_account,
        charge_account=charge_account,
        m303_filing_facts=m303_filing_facts(),
        authority=pinned_operation_for_tests(),
    )
    assert isinstance(refund_snapshot.selected_account, RefundAccountSelection)
    assert isinstance(refund_snapshot.model_profile, ModeloIVAProfile)
    assert _REFUND_IBAN in refund_snapshot.model_dump_json()
    assert _CHARGE_IBAN not in refund_snapshot.model_dump_json()
    refund_values = filing_producer_values(refund_snapshot, authority=pinned_operation_for_tests())
    assert refund_values[FilingProducerKey.SELECTED_ACCOUNT_IBAN] == _REFUND_IBAN
    assert refund_values[FilingProducerKey.SELECTED_ACCOUNT_SWIFT_BIC] == ""

    charge_snapshot = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=source_profile,
        elections=elections(ResultDisposition.DOMICILIACION),
        amendment_evidence=None,
        refund_account=refund_account,
        charge_account=charge_account,
        m303_filing_facts=m303_filing_facts(),
        authority=pinned_operation_for_tests(),
    )
    assert isinstance(charge_snapshot.selected_account, ChargeAccountSelection)
    assert _CHARGE_IBAN in charge_snapshot.model_dump_json()
    assert _REFUND_IBAN not in charge_snapshot.model_dump_json()
    charge_values = filing_producer_values(charge_snapshot, authority=pinned_operation_for_tests())
    assert charge_values[FilingProducerKey.SELECTED_ACCOUNT_IBAN] == _CHARGE_IBAN
    assert charge_values[FilingProducerKey.SELECTED_ACCOUNT_SWIFT_BIC] is None


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        pytest.param(
            ResultDisposition.DEVOLUCION,
            {
                FilingProducerKey.M200_CUENTA_BANCARIA_MARCA_SEPA: "2",
                FilingProducerKey.M200_NUMERO_DE_CUENTA_IBAN: _REFUND_IBAN,
                FilingProducerKey.M200_CUENTA_BANCARIA_CODIGO_SWIFT_BIC: "",
                FilingProducerKey.M200_NUMERO_DE_CUENTA_IBAN_2: None,
            },
            id="refund-fills-the-devolucion-block",
        ),
        pytest.param(
            ResultDisposition.DOMICILIACION,
            {
                FilingProducerKey.M200_CUENTA_BANCARIA_MARCA_SEPA: None,
                FilingProducerKey.M200_NUMERO_DE_CUENTA_IBAN: None,
                FilingProducerKey.M200_CUENTA_BANCARIA_CODIGO_SWIFT_BIC: None,
                FilingProducerKey.M200_NUMERO_DE_CUENTA_IBAN_2: _CHARGE_IBAN,
            },
            id="charge-fills-the-ingreso-iban",
        ),
    ],
)
def test_modelo_200_account_fields_follow_the_selected_account_role(
    disposition: ResultDisposition,
    expected: dict[FilingProducerKey, object],
) -> None:
    """DR200 page DID: devolución block at 242-424 from the refund role, ingreso IBAN at 443 from the charge role."""
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("200"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo200ProfileFacts(),
        elections=elections(disposition),
        amendment_evidence=None,
        refund_account=RefundAccount(iban=_REFUND_IBAN),
        charge_account=ChargeAccount(iban=_CHARGE_IBAN),
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )

    values = filing_producer_values(snapshot, authority=pinned_operation_for_tests())

    assert {key: values[key] for key in expected} == expected


def test_modelo_200_slots_a_later_design_reshapes_resolve_only_from_their_own_facts() -> None:
    """DR200-2023 Cuota Cero, matriz NIF o equivalente and INCN bands stay apart from DR200-2024's reshaped slots."""
    profile = Modelo200ProfileFacts(
        cuota_cero="1",
        datos_de_la_sociedad_matriz_ultima_nif_o_equivalente="FR123456789",
        datos_de_la_sociedad_matriz_ultima_codigo_pais="FR",
        datos_de_la_sociedad_matriz_ultima_pais_o_jurisdiccion="FR",
        importe_neto_de_la_cifra_de_negocios_de_al_menos_20_millones="1",
        regimen_de_cooperativas_incn_de_al_menos_60_millones="1",
    )
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("200"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=profile,
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )

    values = filing_producer_values(snapshot, authority=pinned_operation_for_tests())

    assert values[FilingProducerKey.M200_CUOTA_CERO] == "1"
    assert values[FilingProducerKey.M200_DATOS_DE_LA_SOCIEDAD_MATRIZ_ULTIMA_NIF_O_EQUIVALENTE] == "FR123456789"
    assert values[FilingProducerKey.M200_DATOS_DE_LA_SOCIEDAD_MATRIZ_ULTIMA_CODIGO_PAIS] == "FR"
    assert values[FilingProducerKey.M200_DATOS_DE_LA_SOCIEDAD_MATRIZ_ULTIMA_PAIS_O_JURISDICCION] == "FR"
    assert values[FilingProducerKey.M200_IMPORTE_NETO_DE_LA_CIFRA_DE_NEGOCIOS_DE_AL_MENOS_20_MILLONES] == "1"
    assert values[FilingProducerKey.M200_REGIMEN_DE_COOPERATIVAS_INCN_DE_AL_MENOS_60_MILLONES] == "1"
    assert (
        values[FilingProducerKey.M200_REGIMEN_DE_COOPERATIVAS_INCN_DE_AL_MENOS_20_MILLONES_PERO_INFERIOR_A_60] is None
    )
    for reshaped in (
        FilingProducerKey.M200_RESULTADO_CERO,
        FilingProducerKey.M200_DATOS_DE_LA_SOCIEDAD_MATRIZ_ULTIMA_NIF,
        FilingProducerKey.M200_PAIS_DE_RESIDENCIA,
        FilingProducerKey.M200_IMPORTE_NETO_DE_LA_CIFRA_DE_NEGOCIOS_DE_LOS_2,
        FilingProducerKey.M200_IMPORTE_NETO_DE_LA_CIFRA_DE_NEGOCIOS_DE_LOS_3,
    ):
        assert values[reshaped] is None


def test_missing_required_account_refuses_and_unneeded_accounts_are_not_retained() -> None:
    with pytest.raises(FilingProducerSnapshotError, match="charge account"):
        build_filing_producer_snapshot(
            modelo=Modelo("303"),
            taxpayer_tax_id=TAXPAYER_TAX_ID,
            taxpayer_identity=taxpayer_identity(),
            presenter=producer_snapshot_presenter(),
            model_profile=m303_profile(),
            elections=elections(ResultDisposition.DOMICILIACION),
            amendment_evidence=None,
            refund_account=None,
            charge_account=None,
            m303_filing_facts=m303_filing_facts(),
            authority=pinned_operation_for_tests(),
        )
    with pytest.raises(FilingProducerSnapshotError, match="refund account"):
        build_filing_producer_snapshot(
            modelo=Modelo("303"),
            taxpayer_tax_id=TAXPAYER_TAX_ID,
            taxpayer_identity=taxpayer_identity(),
            presenter=producer_snapshot_presenter(),
            model_profile=m303_profile(),
            elections=elections(ResultDisposition.DEVOLUCION),
            amendment_evidence=None,
            refund_account=RefundAccount(iban=None),
            charge_account=None,
            m303_filing_facts=m303_filing_facts(),
            authority=pinned_operation_for_tests(),
        )

    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=RefundAccount(iban=_REFUND_IBAN),
        charge_account=ChargeAccount(iban=_CHARGE_IBAN),
        m303_filing_facts=m303_filing_facts(),
        authority=pinned_operation_for_tests(),
    )
    assert snapshot.selected_account is None
    assert _REFUND_IBAN not in snapshot.model_dump_json()
    assert _CHARGE_IBAN not in snapshot.model_dump_json()


@pytest.mark.parametrize("receipt", ["123456789012", "12345678901234"])
def test_amendment_evidence_requires_original_aeat_thirteen_digit_receipt(receipt: str) -> None:
    evidence = AmendmentEvidence(
        kind=FilingDeclarationKind.RECTIFICATIVA,
        m303_rectificativa_motive=None,
        original_aeat_receipt=receipt,
    )
    with pytest.raises(CoreValidationError, match=r"aeat\.receipt_digits"):
        build_filing_producer_snapshot(
            modelo=Modelo("111"),
            taxpayer_tax_id=TAXPAYER_TAX_ID,
            taxpayer_identity=taxpayer_identity(),
            presenter=producer_snapshot_presenter(),
            model_profile=Modelo111ProfileFacts(
                colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR
            ),
            elections=elections(ResultDisposition.NEGATIVA),
            amendment_evidence=evidence,
            refund_account=None,
            charge_account=None,
            m303_filing_facts=None,
            authority=pinned_operation_for_tests(),
        )


def test_amendment_evidence_refuses_a_receipt_that_is_not_digits() -> None:
    with pytest.raises(ValidationError, match="string_pattern_mismatch"):
        AmendmentEvidence(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            m303_rectificativa_motive=None,
            original_aeat_receipt="123456789012A",
        )


def test_amendment_evidence_refuses_a_receipt_that_misses_the_declared_digit_width(
    operation: PinnedAuthorityOperation,
) -> None:
    short = AmendmentEvidence(
        kind=FilingDeclarationKind.COMPLEMENTARIA,
        m303_rectificativa_motive=None,
        original_aeat_receipt="123456789012",
    )

    with pytest.raises(CoreValidationError, match=r"aeat\.receipt_digits"):
        validate_governed_model(short, authority=operation)


def test_amendment_flags_are_derived_from_one_typed_kind() -> None:
    evidence = AmendmentEvidence(
        kind=FilingDeclarationKind.COMPLEMENTARIA,
        m303_rectificativa_motive=None,
        original_aeat_receipt="1234567890123",
    )
    assert evidence.is_complementaria
    assert not evidence.is_sustitutiva
    assert not evidence.is_rectificativa
    assert set(evidence.model_dump()) == {"kind", "m303_rectificativa_motive", "original_aeat_receipt"}

    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=evidence,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )
    values = filing_producer_values(snapshot, authority=pinned_operation_for_tests())
    assert values[FilingProducerKey.AMENDMENT_IS_COMPLEMENTARIA] is True
    assert values[FilingProducerKey.AMENDMENT_IS_RECTIFICATIVA] is False
    assert values[FilingProducerKey.AMENDMENT_ORIGINAL_AEAT_RECEIPT] == "1234567890123"


def test_m303_source_markers_share_immutable_amendment_and_disposition_evidence(
    operation: PinnedAuthorityOperation,
) -> None:
    """The 303 complementaria and no-activity markers read one immutable amendment and disposition state."""
    amendment = AmendmentEvidence(
        kind=FilingDeclarationKind.COMPLEMENTARIA,
        m303_rectificativa_motive=None,
        original_aeat_receipt="1234567890123",
    )
    complemented = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=amendment,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=m303_filing_facts(),
        authority=operation,
    )
    ordinary = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.INGRESO),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=m303_filing_facts(),
        authority=operation,
    )

    draft = _marker_draft()
    assert m303_complementaria_marker(draft, complemented, authority=operation) == "X"
    assert m303_no_activity_marker(draft, complemented, authority=operation) == "X"
    assert m303_complementaria_marker(draft, ordinary, authority=operation) is None
    assert m303_no_activity_marker(draft, ordinary, authority=operation) is None


def test_taxpayer_tax_id_is_a_distinct_producer_without_presenter_fallback() -> None:
    snapshot = build_filing_producer_snapshot(
        modelo=Modelo("111"),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=Modelo111ProfileFacts(colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=None,
        authority=pinned_operation_for_tests(),
    )

    values = filing_producer_values(snapshot, authority=pinned_operation_for_tests())

    assert values[FilingProducerKey.TAXPAYER_TAX_ID] == TAXPAYER_TAX_ID
    assert values[FilingProducerKey.PRESENTER_TAX_ID] == PRESENTER_TAX_ID
