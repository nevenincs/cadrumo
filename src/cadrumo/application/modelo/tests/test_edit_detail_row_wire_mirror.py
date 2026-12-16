"""Every detail-row wire mirror translates back to a byte-identical domain row.

The mirrors exist so a detail-row edit can cross an operation payload, which
means the only thing that makes them safe is that nothing changes on the way
across. Each of the five is built from a real row, translated back, and compared
field by field against the row it came from.

The registry codes are the part worth guarding. Two of the five row types hydrate
their codes through validator metadata, and the mirrors deliberately carry those
codes unhydrated so the row type's own hydration runs during translation. That
only holds while there is exactly one hydration: the refusal parity below fails
the moment the wire path starts accepting a code the direct construction path
rejects.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from ....core.irnr import M210PayerMode
from ....core.models import STRICT_FROZEN_CONFIG
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.m156_rows import Modelo156AfiliadoRow, Modelo156MonthlyContribution
from ....domain.modelos.row_models import (
    Modelo184MemberRow,
    Modelo210AgrupacionRentaRow,
    Modelo232VinculadaRow,
    Modelo349OperadorRow,
    Modelo349RectificacionRow,
)
from ...operations.registry_schema_validation import strict_model_json_schema, validate_credential_free_schema
from ..edit_apply_contracts import (
    ModeloEditApplyDetailRowAddressV1,
    ModeloEditApplyDetailRowIntentV1,
    ModeloEditApplySubmissionV1,
)
from ..edit_apply_row_contracts import (
    Modelo156AfiliadoRowWireV1,
    Modelo156MonthlyContributionWireV1,
    Modelo184MemberRowWireV1,
    Modelo210AgrupacionRentaRowWireV1,
    Modelo232VinculadaRowWireV1,
    Modelo349OperadorRowWireV1,
    Modelo349RectificacionRowWireV1,
)
from ..edit_models import ModeloEditDetailRowIntentKind
from ..edit_services import DETAIL_ROW_NATURAL_KEY_SEPARATOR, detail_row_natural_key

_YEAR = filing_year_envelope().horizon
_M210_EFFECTIVE_DATE = date(_YEAR, 1, 1)
_SINGLE_PAYER = M210PayerMode.from_registry("single_payer")

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _m184_pair() -> tuple[Modelo184MemberRowWireV1, Modelo184MemberRow]:
    """Build one M184 member row and the wire mirror carrying the same values."""
    mirror = Modelo184MemberRowWireV1(
        nif="00001500M",
        nombre="MIEMBRO UNO",
        pais="ES",
        porcentaje="33.33",
        importe="1234.56",
        clave="C",
        codigo_provincia="28",
        miembro_a_31_diciembre=True,
        dias_miembro=365,
        domicilio_fiscal="CALLE MAYOR 1",
        referencia_catastral="1234567AB1234C0001XY",
        porcentaje_titularidad_inmueble="50.00",
        dias_arrendamiento=120,
        reduccion="60.00",
        rendimiento_neto_previo_eo="900.10",
        rendimiento_neto_minorado_agricola_eo="800.20",
    )
    row = Modelo184MemberRow(
        nif="00001500M",
        nombre="MIEMBRO UNO",
        pais="ES",
        porcentaje=Decimal("33.33"),
        importe=Decimal("1234.56"),
        clave="C",
        codigo_provincia="28",
        miembro_a_31_diciembre=True,
        dias_miembro=365,
        domicilio_fiscal="CALLE MAYOR 1",
        referencia_catastral="1234567AB1234C0001XY",
        porcentaje_titularidad_inmueble=Decimal("50.00"),
        dias_arrendamiento=120,
        reduccion=Decimal("60.00"),
        rendimiento_neto_previo_eo=Decimal("900.10"),
        rendimiento_neto_minorado_agricola_eo=Decimal("800.20"),
    )
    return mirror, row


def _m232_pair() -> tuple[Modelo232VinculadaRowWireV1, Modelo232VinculadaRow]:
    """Build one M232 row whose three codes cross the wire unhydrated."""
    mirror = Modelo232VinculadaRowWireV1(
        nif="B00015016",
        nombre="VINCULADA SL",
        pais="ES",
        tipo_vinculacion="A",
        tipo_operacion="01",
        metodo="1A",
        importe="98765.43",
    )
    row = Modelo232VinculadaRow(
        nif="B00015016",
        nombre="VINCULADA SL",
        pais="ES",
        tipo_vinculacion="A",
        tipo_operacion="01",
        metodo="1A",
        importe=Decimal("98765.43"),
    )
    return mirror, row


def _m349_operador_pair() -> tuple[Modelo349OperadorRowWireV1, Modelo349OperadorRow]:
    """Build one M349 operador row and its wire mirror."""
    mirror = Modelo349OperadorRowWireV1(
        codigo_pais="DE",
        nif_comunitario="123456789",
        razon_social="OPERADOR GMBH",
        clave_operacion="E",
        importe="4500.00",
    )
    row = Modelo349OperadorRow(
        codigo_pais="DE",
        nif_comunitario="123456789",
        razon_social="OPERADOR GMBH",
        clave_operacion="E",
        importe=Decimal("4500.00"),
    )
    return mirror, row


def _m349_rectificacion_pair() -> tuple[Modelo349RectificacionRowWireV1, Modelo349RectificacionRow]:
    """Build one M349 rectificación row and its wire mirror."""
    mirror = Modelo349RectificacionRowWireV1(
        codigo_pais="FR",
        nif_comunitario="987654321",
        razon_social="RECTIFICADA SARL",
        clave_operacion="A",
        ejercicio=str(_YEAR),
        periodo="2T",
        base_rectificada="1500.00",
        base_anterior="1200.00",
    )
    row = Modelo349RectificacionRow(
        codigo_pais="FR",
        nif_comunitario="987654321",
        razon_social="RECTIFICADA SARL",
        clave_operacion="A",
        ejercicio=str(_YEAR),
        periodo="2T",
        base_rectificada=Decimal("1500.00"),
        base_anterior=Decimal("1200.00"),
    )
    return mirror, row


def _m210_pair() -> tuple[Modelo210AgrupacionRentaRowWireV1, Modelo210AgrupacionRentaRow]:
    """Build one M210 agrupación row and its wire mirror."""
    mirror = Modelo210AgrupacionRentaRowWireV1(
        source_id=f"alquiler-{_YEAR}-01",
        tipo_renta_code="01",
        importe="7500.00",
        tipo_gravamen="0.19",
        pagador_mode=_SINGLE_PAYER,
        pagador_id="00001500M",
        deriva_de_bien_derecho=True,
        bien_derecho_id="inmueble-1",
    )
    row = Modelo210AgrupacionRentaRow(
        source_id=f"alquiler-{_YEAR}-01",
        tipo_renta_code="01",
        importe=Decimal("7500.00"),
        tipo_gravamen=Decimal("0.19"),
        pagador_mode=_SINGLE_PAYER,
        pagador_id="00001500M",
        deriva_de_bien_derecho=True,
        bien_derecho_id="inmueble-1",
    )
    return mirror, row


def _m156_pair() -> tuple[Modelo156AfiliadoRowWireV1, Modelo156AfiliadoRow]:
    mirror = Modelo156AfiliadoRowWireV1(
        nif="12345678Z",
        nombre="Persona ficticia",
        numero_afiliacion="001234567890",
        cotizaciones=tuple(
            Modelo156MonthlyContributionWireV1(
                month=month,
                status="S" if month == 1 else None,
                amount="10.50" if month == 1 else None,
            )
            for month in range(1, 13)
        ),
    )
    expected = Modelo156AfiliadoRow(
        nif="12345678Z",
        nombre="Persona ficticia",
        numero_afiliacion="001234567890",
        cotizaciones=tuple(
            Modelo156MonthlyContribution(
                month=month,
                status="S" if month == 1 else None,
                amount=Decimal("10.50") if month == 1 else None,
            )
            for month in range(1, 13)
        ),
    )
    return mirror, expected


PAIRS = {
    "m156_afiliado": _m156_pair,
    "m184_miembro": _m184_pair,
    "m232_vinculada": _m232_pair,
    "m349_operador": _m349_operador_pair,
    "m349_rectificacion": _m349_rectificacion_pair,
    "m210_agrupacion_renta": _m210_pair,
}


@pytest.mark.parametrize("kind", sorted(PAIRS), ids=sorted(PAIRS))
def test_each_detail_row_mirror_translates_to_an_identical_domain_row(kind: str) -> None:
    """Translation reproduces the domain row exactly, field for field."""
    mirror, expected = PAIRS[kind]()

    translated = mirror.to_row()

    assert translated == expected
    assert translated.model_dump() == expected.model_dump()
    assert type(translated) is type(expected)


@pytest.mark.parametrize("kind", sorted(PAIRS), ids=sorted(PAIRS))
def test_every_domain_row_field_is_carried_by_its_mirror(kind: str) -> None:
    """No field is silently dropped: the mirror covers the row's whole shape."""
    mirror, expected = PAIRS[kind]()

    missing = set(type(expected).model_fields) - set(type(mirror).model_fields)

    assert missing == set(), f"{kind} mirror omits domain row field(s): {sorted(missing)}"


def test_a_decimal_amount_crosses_the_wire_without_being_renormalised() -> None:
    """The exact characters submitted reach the domain row's Decimal unchanged.

    A trailing zero is significant to ``Decimal``: ``Decimal("10.50")`` and
    ``Decimal("10.5")`` compare equal but are distinguishable, so this is the
    assertion that catches a mirror that reformats an amount in passing.
    """
    mirror = Modelo349OperadorRowWireV1(
        codigo_pais="IT",
        nif_comunitario="55555555",
        razon_social="ESATTO SRL",
        clave_operacion="E",
        importe="10.50",
    )

    translated = mirror.to_row()

    assert str(translated.importe) == "10.50"
    assert translated.importe.as_tuple() == Decimal("10.50").as_tuple()


def test_the_wire_and_direct_paths_refuse_the_same_malformed_registry_code(
    operation: PinnedAuthorityOperation,
) -> None:
    """One malformed M232 code is refused identically however it is supplied.

    The wire mirror accepts the raw characters, so the refusal must come from
    the row type's own governed validation after translation - the same
    validation the CLI path runs. If the wire ever grew its own copy, this is
    where the two would start disagreeing.
    """
    malformed = "not-a-declared-code"

    direct_row = Modelo232VinculadaRow(
        nif="B00015016",
        nombre="VINCULADA SL",
        pais="ES",
        tipo_vinculacion=malformed,
        tipo_operacion="01",
        metodo="1A",
        importe=Decimal("1.00"),
    )
    mirror = Modelo232VinculadaRowWireV1(
        nif="B00015016",
        nombre="VINCULADA SL",
        pais="ES",
        tipo_vinculacion=malformed,
        tipo_operacion="01",
        metodo="1A",
        importe="1.00",
    )
    wire_row = mirror.to_row()
    assert wire_row == direct_row

    with pytest.raises(ValueError, match="tipo_vinculacion must be blank or one of") as direct:
        validate_governed_model(direct_row, authority=operation)
    with pytest.raises(ValueError, match="tipo_vinculacion must be blank or one of") as through_wire:
        validate_governed_model(wire_row, authority=operation)

    assert str(through_wire.value) == str(direct.value)


def test_the_address_derives_the_exact_natural_key_the_domain_derives() -> None:
    """The key built from carried components equals the one built from the row.

    This is the assertion that makes carrying components safe rather than
    merely convenient: the wire never sends the key, so the only thing that
    could go wrong is deriving a different one.
    """
    _, row = _m349_operador_pair()

    address = ModeloEditApplyDetailRowAddressV1(
        detail_row_kind="operador",
        identity_components=(row.nif_comunitario, row.clave_operacion),
    )

    assert address.to_address().natural_key == detail_row_natural_key(row)


@pytest.mark.parametrize("kind", sorted(PAIRS), ids=sorted(PAIRS))
def test_every_row_kind_addresses_itself_through_carried_components(kind: str) -> None:
    """Each kind's own identity fields reconstruct its domain address key."""
    _, row = PAIRS[kind]()
    expected = detail_row_natural_key(row)

    address = ModeloEditApplyDetailRowAddressV1(
        detail_row_kind=row.row_type,
        identity_components=tuple(expected.split(DETAIL_ROW_NATURAL_KEY_SEPARATOR)),
    )

    assert address.to_address().natural_key == expected
    assert address.to_address().detail_row_kind == row.row_type


def test_a_delete_intent_carries_only_the_address_and_still_translates() -> None:
    """Removal names the row by its components and carries no row at all."""
    intent = ModeloEditApplyDetailRowIntentV1(
        address=ModeloEditApplyDetailRowAddressV1(
            detail_row_kind="operador",
            identity_components=("DE111111111", "E"),
        ),
        kind=ModeloEditDetailRowIntentKind.DELETE_ROW,
    )

    translated = intent.to_intent()

    assert translated.row is None
    assert translated.address.natural_key == "DE111111111|E"


def test_a_component_carrying_the_separator_is_unambiguous_on_the_wire() -> None:
    """Components survive a value that the joined form could not express.

    A joined key cannot distinguish a separator inside a component from a
    component boundary. Carrying the components keeps that distinction, which
    is why this is not merely an equivalent way to say the same thing.
    """
    with_separator = ModeloEditApplyDetailRowAddressV1(
        detail_row_kind="agrupacion_renta",
        identity_components=(f"alquiler|{_YEAR}",),
    )
    as_two_parts = ModeloEditApplyDetailRowAddressV1(
        detail_row_kind="agrupacion_renta",
        identity_components=("alquiler", str(_YEAR)),
    )

    assert with_separator.identity_components != as_two_parts.identity_components
    assert with_separator.to_address().natural_key == as_two_parts.to_address().natural_key


def test_the_credential_free_check_still_refuses_a_free_form_key_field() -> None:
    """Nothing was widened: the gate that refused ``natural_key`` still refuses it.

    The whole point of carrying components is that no exemption was spent, so
    a bounded free-form string named for a forbidden token must still be
    refused exactly as before.
    """

    class AddressCarryingTheJoinedKey(BaseModel):
        model_config = STRICT_FROZEN_CONFIG

        natural_key: Annotated[str, Field(min_length=1, max_length=256)]

    with pytest.raises(ValueError, match="forbidden security meaning"):
        validate_credential_free_schema(strict_model_json_schema(AddressCarryingTheJoinedKey))


def test_the_public_request_is_amount_free_and_the_operator_input_carries_detail_rows() -> None:
    """Native input has the batch; only safe coordinates enter the public request."""
    from ..edit_operation_requests import ModeloEditApplyOperationRequestV2

    schema = strict_model_json_schema(ModeloEditApplyOperationRequestV2)
    validate_credential_free_schema(schema)

    assert isinstance(schema["properties"], dict)
    assert "submission" not in schema["properties"]
    submission = ModeloEditApplySubmissionV1.model_fields
    assert "detail_row_intents" in submission
