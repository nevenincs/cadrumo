"""The Modelo 296 and 360 producer rows enforce the record designs' widths, read from the registry."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from ....core.errors.hierarchy import CoreValidationError
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.form_codes import resolve_form_codes
from ....domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..producer_snapshot_m296 import Modelo296ProfileFacts
from ..producer_snapshot_m360 import (
    M360AmbitoEstablecimiento,
    M360CausaPresentacion,
    M360NivelCalidadDatos,
    M360TitularEnCalidadDe,
    Modelo360ApartadoCorreos,
    Modelo360CuentaTitularFacts,
    Modelo360DireccionExtranjero,
    Modelo360DomicilioEspana,
    Modelo360EstablecimientoFacts,
    Modelo360RepresentanteFacts,
    Modelo360SolicitanteFacts,
    Modelo360SolicitudFacts,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

# The required facts each model needs to exist at all; the field under test is overlaid on them.
_REQUIRED: dict[type[BaseModel], dict[str, object]] = {
    Modelo296ProfileFacts: {
        "ejercicio": str(filing_year_envelope().horizon),
        "nif_del_declarante": "B12345678",
        "apellidos_y_nombre_o_razon_social_del": "EMPRESA PAGADORA SL",
    },
    Modelo360SolicitudFacts: {
        "nivel_calidad_datos": M360NivelCalidadDatos.MEDIA,
        "pais_destino": "DE",
        "causa_presentacion": M360CausaPresentacion.MODIFICACION,
    },
    Modelo360SolicitanteFacts: {
        "email": "solicitante@example.es",
        "establecimiento": Modelo360EstablecimientoFacts(ambito=M360AmbitoEstablecimiento.TERRITORIO_COMUN),
    },
    Modelo360RepresentanteFacts: {"tax_id": "00000000T", "full_name": "ASESORES PRUEBA SL"},
    Modelo360ApartadoCorreos: {"numero": "0000001234"},
    Modelo360CuentaTitularFacts: {
        "titular_nombre": "PRUEBA EJEMPLO ANA",
        "titular_en_calidad_de": M360TitularEnCalidadDe.SOLICITANTE,
        "divisa": "EUR",
    },
}


def _with_field(model: type[BaseModel], field: str, value: object) -> dict[str, object]:
    return {**_REQUIRED.get(model, {}), field: value}


def _declared(operation: PinnedAuthorityOperation, key: str) -> int:
    return resolve_form_codes("form-row-codes", authority=operation).integer(key)


def _technically_refused(model: type[BaseModel], field: str, value: object) -> bool:
    """Whether the model's own constructor-level bound refuses ``value`` for ``field``."""
    try:
        model.model_validate(_with_field(model, field, value))
    except ValidationError as exc:
        return any(error["loc"][0] == field for error in exc.errors())
    return False


def _field_refused(operation: PinnedAuthorityOperation, model: type[BaseModel], field: str, value: object) -> bool:
    """Whether ``value`` for ``field`` is refused once the model is validated against the pinned authority."""
    if _technically_refused(model, field, value):
        return True
    try:
        validate_governed_model(model.model_validate(_with_field(model, field, value)), authority=operation)
    except CoreValidationError:
        return True
    return False


@pytest.mark.parametrize(
    ("model", "field", "key"),
    [
        (Modelo296ProfileFacts, "telefono", "m296.telefono_max"),
        (Modelo296ProfileFacts, "numero_total_de_perceptores", "m296.numero_total_perceptores_max"),
    ],
)
def test_a_modelo_296_digit_field_fits_the_design(
    operation: PinnedAuthorityOperation, model: type[BaseModel], field: str, key: str
) -> None:
    limit = _declared(operation, key)
    assert not _field_refused(operation, model, field, "1")
    assert not _field_refused(operation, model, field, "1" * limit)
    assert _field_refused(operation, model, field, "1" * (limit + 1))
    assert _field_refused(operation, model, field, "x" * limit)


@pytest.mark.parametrize("model", [Modelo360SolicitanteFacts, Modelo360RepresentanteFacts])
def test_a_modelo_360_email_fits_the_design(operation: PinnedAuthorityOperation, model: type[BaseModel]) -> None:
    limit = _declared(operation, "m360.email_max")
    domain = "@example.test"
    assert not _field_refused(operation, model, "email", "x" * (limit - len(domain)) + domain)
    assert _field_refused(operation, model, "email", "x" * (limit - len(domain) + 1) + domain)


@pytest.mark.parametrize(
    ("model", "field", "key"),
    [
        (Modelo360SolicitudFacts, "numero_registro_declaracion_anterior", "m360.numero_registro_anterior_max"),
        (Modelo360RepresentanteFacts, "full_name", "m360.full_name_max"),
        (Modelo360RepresentanteFacts, "phone", "m360.phone_max"),
        (Modelo360DomicilioEspana, "tipo_via", "m360.address.street_type_max"),
        (Modelo360DomicilioEspana, "nombre_via", "m360.address.street_name_max"),
        (Modelo360DomicilioEspana, "tipo_numeracion", "m360.address.number_type_max"),
        (Modelo360DomicilioEspana, "calificador_numero", "m360.address.number_qualifier_max"),
        (Modelo360DomicilioEspana, "bloque", "m360.address.block_max"),
        (Modelo360DomicilioEspana, "portal", "m360.address.portal_max"),
        (Modelo360DomicilioEspana, "escalera", "m360.address.staircase_max"),
        (Modelo360DomicilioEspana, "planta", "m360.address.floor_max"),
        (Modelo360DomicilioEspana, "puerta", "m360.address.door_max"),
        (Modelo360DomicilioEspana, "datos_complementarios", "m360.address.complement_max"),
        (Modelo360DomicilioEspana, "localidad", "m360.address.locality_max"),
        (Modelo360DomicilioEspana, "nombre_municipio", "m360.address.municipality_max"),
        (Modelo360DomicilioEspana, "provincia", "m360.address.province_max"),
        (Modelo360DireccionExtranjero, "street", "m360.foreign_address.street_max"),
        (Modelo360DireccionExtranjero, "city", "m360.foreign_address.city_max"),
        (Modelo360DireccionExtranjero, "postal_code", "m360.foreign_address.postal_code_max"),
        (Modelo360DireccionExtranjero, "region", "m360.foreign_address.region_max"),
        (Modelo360CuentaTitularFacts, "titular_nombre", "m360.account.holder_name_max"),
    ],
)
def test_a_modelo_360_text_field_fits_the_design(
    operation: PinnedAuthorityOperation, model: type[BaseModel], field: str, key: str
) -> None:
    limit = _declared(operation, key)
    assert not _field_refused(operation, model, field, "X" * limit)
    assert _field_refused(operation, model, field, "X" * (limit + 1))


@pytest.mark.parametrize(
    ("model", "field", "key"),
    [
        (Modelo360DomicilioEspana, "numero_casa", "m360.address.house_number_digits"),
        (Modelo360DomicilioEspana, "codigo_postal", "m360.address.postal_code_digits"),
        (Modelo360ApartadoCorreos, "numero", "m360.po_box.number_digits"),
        (Modelo360ApartadoCorreos, "codigo_postal", "m360.address.postal_code_digits"),
    ],
)
def test_a_modelo_360_digit_field_has_the_full_declared_width(
    operation: PinnedAuthorityOperation, model: type[BaseModel], field: str, key: str
) -> None:
    width = _declared(operation, key)
    assert not _field_refused(operation, model, field, "1" * width)
    assert _field_refused(operation, model, field, "1" * (width + 1))
    assert _field_refused(operation, model, field, "1" * (width - 1))
    assert _field_refused(operation, model, field, "x" * width)


def test_a_client_that_never_validates_against_the_authority_keeps_the_technical_bound_only(
    operation: PinnedAuthorityOperation,
) -> None:
    limit = _declared(operation, "m296.telefono_max")
    assert not _technically_refused(Modelo296ProfileFacts, "telefono", "1" * (limit + 1))
    assert _technically_refused(Modelo296ProfileFacts, "telefono", "x")
