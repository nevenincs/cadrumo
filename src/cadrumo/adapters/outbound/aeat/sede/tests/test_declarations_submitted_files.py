"""Adapter contract tests for submitted-file and declaration-PDF capture and browser routes."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import AnyHttpUrl
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ......application.live.expedientes_ports import ExpedientesDeclaration
from ......core.casilla_id import CasillaId, validated_casilla_id, validated_casilla_id_map
from ......core.casilla_value_kind import CasillaValueKind
from ......core.period import Period
from ......domain.calculations.registry.bindings_previous_filing import previous_filing_source_reference
from ......domain.calculations.registry.errors import RegistryValidationError
from ......domain.calculations.registry.export import resolve_export_layout
from ......domain.calculations.registry.export_parse import parse_export_payload
from ......domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ......domain.calculations.registry.schema import RegistrySnapshot
from ......domain.calculations.registry.schema_input_kind import InputKind
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope, newest_authored_edition
from .....inbound.declaracion.filed_fichero import (
    observed_header_facts_from_submitted_file,
)
from .....persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from ..declarations_fetch import assert_declarations_read_browser_action, assert_declarations_read_http
from ..declarations_observations import (
    non_numeric_observed_casillas,
    observed_casillas_from_declaration_pdf,
    observed_casillas_from_submitted_file,
    read_guard_policy_from_snapshot,
    registry_observation_from_filed_declaration,
    submitted_file_coverage_for_casillas,
)
from ..errors import SedeParseError
from ..observation_store import FiledDeclaracionObservationStore
from ..schema import FiledDeclaracionArtefact, FiledDeclaracionObservation, ObservedCasillaValue
from .declarations_support import (
    COTEJO_DOCUMENT_URL,
    DECLARATIONS_LISTING_BASE_PATH,
    DECLARATIONS_LISTING_URL,
    FIXTURE_ROOT,
    MODELO_130_COMPUTED_CASILLAS,
    REGISTER_DOWNLOAD_URL,
    SUBMITTED_FILE_100_2023_0A,
    SUBMITTED_FILE_130_2026_1T,
    declaration_pdf_payload,
    filed_observation,
    modelo_130_snapshot,
    modelo_snapshot,
    resolve_previous_filing_from_observations,
    specimen_exercise,
    submitted_file_payload,
    value_valid_m100_submitted_payload,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.hex_outbound_adapter,
    pytest.mark.usefixtures("_isolate_secure_object_backend"),
]

_BUCKET_ID = "2ffddd8e-61e6-4ea7-81b2-73f08392183d"

# Prevents filed-observation store tests from writing into the active profile DB.
_isolate_secure_object_backend = bucket_scoped_runtime_profile_fixture(
    _BUCKET_ID, autouse=False, name="_isolate_secure_object_backend"
)
_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: CasillaId = validated_casilla_id(
    "0224",
    surface="_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA",
)
_M100_CASILLA_0180: CasillaId = validated_casilla_id("0180", surface="_M100_CASILLA_0180")
_M100_CASILLA_0695: CasillaId = validated_casilla_id("0695", surface="_M100_CASILLA_0695")
_M100_CASILLA_RESINGDEV: CasillaId = validated_casilla_id("RESINGDEV", surface="_M100_CASILLA_RESINGDEV")
_M100_CASILLA_0067: CasillaId = validated_casilla_id("0067", surface="_M100_CASILLA_0067")
_M130_PAGOS_FRACCIONADOS_ANTERIORES_CASILLA: CasillaId = validated_casilla_id(
    "05",
    surface="_M130_PAGOS_FRACCIONADOS_ANTERIORES_CASILLA",
)
_M130_RESULTADOS_NEGATIVOS_ANTERIORES_CASILLA: CasillaId = validated_casilla_id(
    "15",
    surface="_M130_RESULTADOS_NEGATIVOS_ANTERIORES_CASILLA",
)
_M130_SALDO_NEGATIVO_FIN_PERIODO_CASILLA: CasillaId = validated_casilla_id(
    "saldo-negativo-fin-periodo",
    surface="_M130_SALDO_NEGATIVO_FIN_PERIODO_CASILLA",
)
_SUBMITTED_FILE_111_2025_1T = FIXTURE_ROOT / "submitted-files" / "modelo-111-2025-1T-redacted.txt"
_YEAR = filing_year_envelope().horizon
# The redacted specimens are filings of fixed exercises, which each prints in its own header.
_M100_EJERCICIO = specimen_exercise(SUBMITTED_FILE_100_2023_0A)
_M111_EJERCICIO = specimen_exercise(_SUBMITTED_FILE_111_2025_1T)
_M130_EJERCICIO = specimen_exercise(SUBMITTED_FILE_130_2026_1T)
_M100_NEWEST = newest_authored_edition("100")
_M111_RETENCIONES_CASILLA: CasillaId = validated_casilla_id("28", surface="_M111_RETENCIONES_CASILLA")
_M111_RESULTADO_CASILLA: CasillaId = validated_casilla_id("30", surface="_M111_RESULTADO_CASILLA")


def _casilla_values(values: Mapping[object, Decimal]) -> dict[CasillaId, Decimal]:
    return validated_casilla_id_map(values, surface="sede submitted-file casilla values")


def _submitted_file_artefact(body: bytes) -> FiledDeclaracionArtefact:
    return FiledDeclaracionArtefact(
        kind="submitted_file",
        source_url=AnyHttpUrl(DECLARATIONS_LISTING_URL),
        content_type="application/octet-stream",
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        captured_at=datetime(_YEAR, 4, 20, 10, 0, 0, tzinfo=UTC),
    )


def _previous_net_income_source(snapshot: RegistrySnapshot):
    """The previous-year net-income binding's source reference, with a distinct value for each source casilla."""
    binding = next(
        binding
        for binding in snapshot.revision.bindings
        if binding.id == "irpf.previous_year_economic_activity_net_income"
    )
    source_reference = previous_filing_source_reference(binding)
    casilla_values: dict[CasillaId, Decimal] = {
        casilla_id: Decimal(index + 1) for index, casilla_id in enumerate(source_reference.source_casilla_ids)
    }
    return source_reference, casilla_values


def _m130_submitted_file_record(body: bytes) -> tuple[ExpedientesDeclaration, FiledDeclaracionArtefact]:
    declaration = ExpedientesDeclaration(
        modelo="130",
        ejercicio=_M130_EJERCICIO,
        period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
        expediente_id=f"{_M130_EJERCICIO}10013522222A",
        estado="ALTA",
        presented_at=datetime(_M130_EJERCICIO, 4, 20, 10, 0, 0, tzinfo=UTC),
        justificante_link_text="Ver",
        archive_link_text="Ver",
    )
    artefact = _submitted_file_artefact(body)
    return declaration, artefact


def _m100_submitted_file_record(body: bytes) -> tuple[ExpedientesDeclaration, FiledDeclaracionArtefact]:
    declaration = ExpedientesDeclaration(
        modelo="100",
        ejercicio=_M100_EJERCICIO,
        period=Period.from_year_and_code(_M100_EJERCICIO, "0A"),
        expediente_id=f"{_M100_EJERCICIO}10013522222A",
        estado="ALTA",
        presented_at=datetime(_M100_EJERCICIO + 1, 2, 1, 19, 15, 34, tzinfo=UTC),
        justificante_link_text="Ver",
        archive_link_text="Ver",
    )
    artefact = FiledDeclaracionArtefact(
        kind="submitted_file",
        source_url=AnyHttpUrl(DECLARATIONS_LISTING_URL),
        content_type="application/xml",
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        captured_at=datetime(_YEAR, 5, 5, 10, 0, 0, tzinfo=UTC),
    )
    return declaration, artefact


class TestSubmittedFileObservation:
    """Verify submitted-file artefacts are interpreted through the registry layout."""

    def test_redacted_submitted_file_values_become_observed_casillas(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            body = submitted_file_payload()
            declaration, artefact = _m130_submitted_file_record(body)

            observed = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )

            assert {item.casilla_id: Decimal(item.value) for item in observed} == _casilla_values(
                {
                    "01": Decimal("100"),
                    "02": Decimal("25"),
                    "03": Decimal("75"),
                    "04": Decimal("15"),
                    "05": Decimal("0"),
                    "06": Decimal("0"),
                    "07": Decimal("15"),
                    "08": Decimal("0"),
                    "09": Decimal("0"),
                    "10": Decimal("0"),
                    "11": Decimal("0"),
                    "12": Decimal("15"),
                    "13": Decimal("0"),
                    "14": Decimal("15"),
                    "15": Decimal("0"),
                    "16": Decimal("0"),
                    "17": Decimal("15"),
                    "18": Decimal("0"),
                    "19": Decimal("15"),
                },
            )

    def test_low_numbered_identifiers_survive_submitted_file_capture(self) -> None:
        """Keep text identifiers exact and numeric province codes canonical.

        Province fields use the registry's enumerated-digits policy: wire 01
        means numeric enum 1. NIF, municipality and postal identifiers remain
        text, including their significant leading zeros.
        """
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot("180", filing_year=_YEAR, period="0A", operation=_authority_operation_for_test)
            declarante_fields: dict[tuple[int, int], str] = {
                (1, 1): "1",
                (2, 4): "180",
                (5, 8): str(_YEAR),
                (9, 17): "00011111Z",
                (18, 57): "DECLARANTE EJEMPLO".ljust(40),
                (58, 58): "T",
                (136, 144): "000000001",
                (145, 160): " " + "100050".zfill(15),
                (161, 175): "19010".zfill(15),
            }
            perceptor_fields: dict[tuple[int, int], str] = {
                (1, 1): "2",
                (2, 4): "180",
                (5, 8): str(_YEAR),
                (9, 17): "00011111Z",
                (18, 26): "00098765Z",
                (27, 35): "00087654X",
                (36, 75): "ARRENDADOR EJEMPLO".ljust(40),
                (76, 77): "01",
                (78, 78): "1",
                (79, 92): "N" + "2500".zfill(13),
                (93, 96): "0000",
                (97, 109): "475".zfill(13),
                (110, 113): str(_YEAR - 1),
                (114, 114): "1",
                (115, 134): "1234567VK4713C0001XY",
                (135, 139): "CL".ljust(5),
                (140, 189): "CALLE MAYOR".ljust(50),
                (190, 192): "NUM",
                (193, 197): "12".ljust(5),
                (198, 200): "BIS",
                (201, 203): "A".ljust(3),
                (204, 206): "1".ljust(3),
                (207, 209): "2".ljust(3),
                (210, 212): "03".ljust(3),
                (213, 215): "B".ljust(3),
                (216, 255): "EDIFICIO CENTRAL".ljust(40),
                (256, 285): "MADRID".ljust(30),
                (286, 315): "MADRID".ljust(30),
                (316, 320): "01001",
                (321, 322): "01",
                (323, 327): "01001",
            }

            def _record(length: int, fields: dict[tuple[int, int], str]) -> str:
                buffer = [" "] * length
                for (start, end), value in fields.items():
                    buffer[start - 1 : end] = value
                return "".join(buffer)

            body = (_record(500, declarante_fields) + _record(500, perceptor_fields)).encode("latin-1")
            declaration = ExpedientesDeclaration(
                modelo="180",
                ejercicio=_YEAR,
                period=Period.from_year_and_code(_YEAR, "0A"),
                expediente_id=f"{_YEAR}10013522222B",
                estado="ALTA",
                presented_at=datetime(_YEAR, 4, 20, 10, 0, 0, tzinfo=UTC),
                justificante_link_text="Ver",
                archive_link_text="Ver",
            )
            artefact = _submitted_file_artefact(body)

            observed_casillas = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )
            observed_by_casilla = {item.casilla_id: item.value for item in observed_casillas}
            assert observed_by_casilla["perc.nif"] == "00098765Z"
            assert observed_by_casilla["perc.nif-representante-legal"] == "00087654X"
            assert observed_by_casilla["perc.provincia"] == "1"
            assert observed_by_casilla["perc.inmueble-provincia"] == "1"
            kinds = {item.casilla_id: item.value_kind for item in observed_casillas}
            assert kinds["perc.provincia"] is CasillaValueKind.NUMERIC
            assert kinds["perc.inmueble-provincia"] is CasillaValueKind.NUMERIC
            assert kinds["perc.inmueble-codigo-municipio"] is CasillaValueKind.TEXT
            assert kinds["perc.inmueble-codigo-postal"] is CasillaValueKind.TEXT
            parsed = parse_export_payload(resolve_export_layout(snapshot).layout, body)
            province_fields = {field.field_id: field for field in parsed.fields}
            for field_id in ("modelo-180-perc-provincia", "modelo-180-perc-inmueble-provincia"):
                assert province_fields[field_id].raw == "01"
                assert province_fields[field_id].value == Decimal("1")
            assert observed_by_casilla["perc.inmueble-codigo-municipio"] == "01001"
            assert observed_by_casilla["perc.inmueble-codigo-postal"] == "01001"

            header_facts = observed_header_facts_from_submitted_file(
                snapshot=snapshot, body=body, operation=_authority_operation_for_test
            )
            declarant_tax_id_values = {fact.value for fact in header_facts if fact.header_key == "taxpayer.tax_id"}
            assert declarant_tax_id_values == {"00011111Z"}

    def test_modelo_130_redacted_submitted_file_matches_registry_calculation(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            body = submitted_file_payload()
            declaration, artefact = _m130_submitted_file_record(body)
            observed = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )
            observed_values = {item.casilla_id: Decimal(item.value) for item in observed}
            # Casillas 05 (pagos fraccionados anteriores) and 15
            # (resultados-negativos-anteriores) are previous-filing bound registry
            # casillas; they must route through binding_values keyed by the binding
            # id, not through inputs alone. The _formula_runtime smuggle guard
            # refuses inputs["05"]/inputs["15"] without matching binding entries.
            prior_payments_value = observed_values.get(_M130_PAGOS_FRACCIONADOS_ANTERIORES_CASILLA, Decimal("0"))
            carry_forward_value = observed_values.get(_M130_RESULTADOS_NEGATIVOS_ANTERIORES_CASILLA, Decimal("0"))
            # A casilla the AEAT design prints no box for, such as the working figure behind the
            # art. 32.1 reduction, has no observation in the file and claims nothing.
            input_values = {
                casilla.id: observed_values[casilla.id]
                for casilla in snapshot.revision.casillas
                if casilla.input_kind != InputKind.COMPUTED
                and casilla.id != _M130_RESULTADOS_NEGATIVOS_ANTERIORES_CASILLA
                and casilla.id in observed_values
            }
            # Box 02 is computed from the expenses behind it plus the simplified-modality provision.
            # The file prints only the total, so the replay states it as the expenses of a
            # normal-modality filer, whose box 02 has no provision and recomputes to the printed box.
            input_values[validated_casilla_id("gastos-deducibles-previos")] = observed_values[
                validated_casilla_id("02")
            ]
            binding = next(
                item
                for item in snapshot.revision.bindings
                if item.id == "irpf.previous_year_economic_activity_net_income"
            )
            source_reference = previous_filing_source_reference(binding)
            source_casilla_ids = source_reference.source_casilla_ids
            previous_year_values: dict[CasillaId, Decimal] = {
                casilla_id: value
                for casilla_id, value in zip(
                    source_casilla_ids,
                    (Decimal("3000"), Decimal("4000"), Decimal("2000"), Decimal("4000")),
                    strict=True,
                )
            }
            binding_values = resolve_previous_filing_from_observations(
                snapshot.revision,
                (
                    filed_observation(
                        modelo=source_reference.source_modelo,
                        ejercicio=_M130_EJERCICIO - 1,
                        period=source_reference.required_periods[0],
                        casilla_values=previous_year_values,
                    ),
                ),
                filing_year=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                operation=_authority_operation_for_test,
            )
            binding_values["modelo-130-pagos-fraccionados-anteriores"] = prior_payments_value
            binding_values["modelo-130-resultados-negativos-anteriores"] = carry_forward_value
            computed_casillas = {
                casilla.id for casilla in snapshot.revision.casillas if casilla.input_kind == InputKind.COMPUTED
            }
            assert computed_casillas == MODELO_130_COMPUTED_CASILLAS | {
                _M130_SALDO_NEGATIVO_FIN_PERIODO_CASILLA,
                validated_casilla_id("provisiones-gastos-dificil-justificacion"),
            }

            calculated = calculate_registry_snapshot(
                snapshot,
                operation=pinned_operation_for_tests(),
                inputs=input_values,
                date_context={"filing_period": date(_M130_EJERCICIO, 3, 31)},
                binding_values=binding_values,
                enum_binding_values={"modelo-130-estimacion-directa-modalidad": "directa_normal"},
            )

            assert {casilla_id: calculated.values[casilla_id] for casilla_id in MODELO_130_COMPUTED_CASILLAS} == {
                casilla_id: observed_values[casilla_id] for casilla_id in MODELO_130_COMPUTED_CASILLAS
            }
            assert calculated.values[_M130_SALDO_NEGATIVO_FIN_PERIODO_CASILLA] == Decimal("0.00")

    def test_submitted_file_coverage_scores_fully_extracted_modelo_130_filing(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            # The extracted coverage helper resolves the export layout and scores the
            # observed casillas against the registry-expected set. The M130 redacted
            # submitted file yields every expected result casilla, so coverage is 1.0.
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            body = submitted_file_payload()
            declaration, artefact = _m130_submitted_file_record(body)
            casillas = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )

            coverage = submitted_file_coverage_for_casillas(
                snapshot=snapshot, body=body, casillas=casillas, operation=_authority_operation_for_test
            )

            # The helper must agree with the leaf coverage scorer it composes.
            resolved = resolve_export_layout(snapshot)
            parsed = parse_export_payload(resolved.layout, body)
            expected = {
                casilla_id
                for casilla_id, fields in resolved.fields_by_casilla.items()
                if any(field.id in {f.field_id for f in parsed.fields} for field in fields)
            }
            observed_ids = {casilla.casilla_id for casilla in casillas}
            assert coverage == len(observed_ids & expected) / len(expected)
            assert coverage == pytest.approx(1.0)

    def test_modelo_111_live_redacted_submitted_file_values_become_observed_casillas(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot(
                "111", filing_year=_M111_EJERCICIO, period="1T", operation=_authority_operation_for_test
            )
            resolved = resolve_export_layout(snapshot)
            body = submitted_file_payload(_SUBMITTED_FILE_111_2025_1T)
            declaration = ExpedientesDeclaration(
                modelo="111",
                ejercicio=_M111_EJERCICIO,
                period=Period.from_year_and_code(_M111_EJERCICIO, "1T"),
                expediente_id=f"{_M111_EJERCICIO}11113520436S",
                estado="ALTA",
                presented_at=datetime(_M111_EJERCICIO, 7, 21, 20, 15, 9, tzinfo=UTC),
                justificante_link_text="Ver",
                archive_link_text="Ver",
            )
            artefact = FiledDeclaracionArtefact(
                kind="submitted_file",
                source_url=AnyHttpUrl(DECLARATIONS_LISTING_URL),
                content_type="application/octet-stream",
                byte_count=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                captured_at=datetime(_YEAR, 5, 5, 6, 9, 7, tzinfo=UTC),
            )

            observed = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )
            observed_values = {item.casilla_id: Decimal(item.value) for item in observed}
            calculated = calculate_registry_snapshot(
                snapshot,
                operation=pinned_operation_for_tests(),
                inputs={
                    casilla_id: value
                    for casilla_id, value in observed_values.items()
                    if casilla_id not in {_M111_RETENCIONES_CASILLA, _M111_RESULTADO_CASILLA}
                },
                date_context={},
            )
            parsed = parse_export_payload(resolved.layout, body)
            parsed_fields = {field.field_id: field.value for field in parsed.fields}
            # AEAT record design aeat-dr-111-2019-v18 (dr111e16v18.xls, sheet "dr M11101",
            # ejercicios 2019 y siguientes) declares thirty numeric page fields, ordinals
            # 12-41 at positions 109-537; the instructions in aeat-modelo-111-instructions
            # number those same amounts, in that order, as casillas 01 to 30.
            official_page_casillas = {validated_casilla_id(f"{number:02d}") for number in range(1, 31)}

            assert set(observed_values) == official_page_casillas
            assert parsed_fields["modelo-111-page-01-nif"] == "Y0001006P"
            assert parsed_fields["modelo-111-page-01-apellidos"] == "SANITIZED SURNAME"
            assert observed_values[_M111_RETENCIONES_CASILLA] == calculated.values[_M111_RETENCIONES_CASILLA]
            assert observed_values[_M111_RESULTADO_CASILLA] == calculated.values[_M111_RESULTADO_CASILLA]

    def test_modelo_100_redacted_xml_dictionary_values_become_observed_casillas(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot(
                "100", filing_year=_M100_EJERCICIO, period="0A", operation=_authority_operation_for_test
            )
            body = value_valid_m100_submitted_payload()
            declaration, artefact = _m100_submitted_file_record(body)

            observed = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=artefact,
                operation=_authority_operation_for_test,
            )
            observed_values = {item.casilla_id: item.value for item in observed}
            body_text = body.decode("utf-8")

            # The dictionary now reads attribute paths as well as element text.
            element_values = tuple(item for item in observed if "/@" not in item.source_locator)
            attribute_values = tuple(item for item in observed if "/@" in item.source_locator)
            assert len(element_values) == 77
            assert len(attribute_values) == 35
            titular = next(item for item in attribute_values if item.casilla_id == "0001")
            assert titular.source_locator.endswith("/TomaDatosAmpliada/@titular:1")
            assert titular.value == "2"
            assert titular.value_kind is CasillaValueKind.TEXT
            assert observed_values[_M100_CASILLA_0180] == "26.26"
            assert observed_values[_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA] == "37.37"
            # The edition prints [0695] on the RESINGDEV row as well as on the TCPP112 and TCNN112 rows;
            # each row reads the casilla its edition declares for it, so the settlement result lands on
            # RESINGDEV and never on the remainder box 0695, which the specimen leaves unprinted.
            assert observed_values[_M100_CASILLA_RESINGDEV] == "87.87"
            assert _M100_CASILLA_0695 not in observed_values
            # `0067` (CURBA, "Urbana") is an `LGC` row, so the parser hands back a
            # bool; the observation records the artefact's own token, never a
            # Python repr such as "True".
            assert observed_values[_M100_CASILLA_0067] == "1"
            assert "True" not in observed_values.values(), (
                "a Python bool repr reached filed-artefact evidence; observations record the "
                "artefact's own token, so nothing here may spell a value the way Python does"
            )
            assert 'nif="Y' not in body_text
            assert 'nif="00000000T"' in body_text
            assert "CL SANITIZADA 0000 LOCALIDAD" in body_text

    def test_modelo_100_redacted_xml_observation_roundtrips_through_encrypted_store(self, tmp_path: Path) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot(
                "100", filing_year=_M100_EJERCICIO, period="0A", operation=_authority_operation_for_test
            )
            body = value_valid_m100_submitted_payload()
            declaration, artefact = _m100_submitted_file_record(body)
            store = FiledDeclaracionObservationStore(
                tmp_path / "observations",
            )
            encrypted_artefact = store.persist_artefact(
                (declaration.modelo, declaration.ejercicio, declaration.period, declaration.expediente_id),
                artefact,
                body,
            )
            observed = observed_casillas_from_submitted_file(
                snapshot=snapshot,
                declaration=declaration,
                body=body,
                artefact=encrypted_artefact,
                operation=_authority_operation_for_test,
            )
            observation = FiledDeclaracionObservation(
                modelo=declaration.modelo,
                ejercicio=declaration.ejercicio,
                period=declaration.period,
                expediente_id=declaration.expediente_id,
                status=declaration.estado,
                presented_at=declaration.presented_at,
                authenticated_identity="00000000T",
                artefacts=(encrypted_artefact,),
                casillas=observed,
                extraction_coverage={"submitted_file": 1.0},
                registry_snapshot_ref=snapshot.snapshot_ref,
            )
            with bundled_indexed_authority().operation() as operation:
                manifest_path = store.persist_observation(observation, operation=operation)
            loaded = store.load_observation(manifest_path)

            assert loaded == observation
            assert encrypted_artefact.storage_ref is not None
            assert store.load_artefact(encrypted_artefact.storage_ref) == body


class TestDeclaracionPdfObservation:
    """Verify declaration-copy PDFs are interpreted through registry profiles.

    The bbox-anchored extraction path is exercised entirely in memory: the
    decrypted declaration bytes are parsed via ``parse_declaracion_bytes`` and
    never written to a plaintext scratch file
    (sensitive-financial-data-secure-storage-only).
    """

    def test_declaration_pdf_values_become_observed_casillas(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            profile = snapshot.extraction_profiles["modelo-130-declaracion-pdf"]
            values = {
                target.casilla_id: Decimal(index).quantize(Decimal("0.01"))
                for index, target in enumerate(profile.target_casillas, start=1)
            }
            declaration = ExpedientesDeclaration(
                modelo="130",
                ejercicio=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                expediente_id=f"{_M130_EJERCICIO}10013522222A",
                estado="ALTA",
                presented_at=datetime(_M130_EJERCICIO, 4, 20, 10, 0, 0, tzinfo=UTC),
                justificante_link_text="Ver",
                declaration_copy_link_text="Ver",
            )

            observed = observed_casillas_from_declaration_pdf(
                snapshot=snapshot,
                declaration=declaration,
                body=declaration_pdf_payload(values, profile=profile),
                operation=_authority_operation_for_test,
            )

            assert {item.casilla_id: Decimal(item.value) for item in observed} == values

    def test_declaration_pdf_parse_failure_redacts_identifier_and_chained_error(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            declaration = ExpedientesDeclaration(
                modelo="130",
                ejercicio=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                expediente_id=f"{_M130_EJERCICIO}9999CANARY123",
                estado="ALTA",
                presented_at=datetime(_M130_EJERCICIO, 4, 20, 10, 0, 0, tzinfo=UTC),
                justificante_link_text="Ver",
                declaration_copy_link_text="Ver",
            )

            with pytest.raises(SedeParseError) as exc_info:
                observed_casillas_from_declaration_pdf(
                    snapshot=snapshot,
                    declaration=declaration,
                    body=b"not a declaration PDF",
                    operation=_authority_operation_for_test,
                )

            err = exc_info.value
            assert err.__cause__ is None
            assert err.__context__ is None
            assert f"{_M130_EJERCICIO}9999CANARY123" not in str(err)
            assert f"{_M130_EJERCICIO}9999CANARY123" not in str(getattr(err, "context", {}))

    def test_modelo_111_declaration_pdf_values_become_observed_casillas(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot(
                "111", filing_year=_M111_EJERCICIO, period="1T", operation=_authority_operation_for_test
            )
            profile = snapshot.extraction_profiles["modelo-111-declaracion-pdf"]
            values = {
                target.casilla_id: Decimal(index).quantize(Decimal("0.01"))
                for index, target in enumerate(profile.target_casillas, start=1)
            }
            declaration = ExpedientesDeclaration(
                modelo="111",
                ejercicio=_M111_EJERCICIO,
                period=Period.from_year_and_code(_M111_EJERCICIO, "1T"),
                expediente_id=f"{_M111_EJERCICIO}11113520436S",
                estado="ALTA",
                presented_at=datetime(_M111_EJERCICIO, 7, 21, 20, 15, 9, tzinfo=UTC),
                justificante_link_text="Ver",
                declaration_copy_link_text="Ver",
            )

            observed = observed_casillas_from_declaration_pdf(
                snapshot=snapshot,
                declaration=declaration,
                body=declaration_pdf_payload(values, modelo="111", ejercicio=_M111_EJERCICIO, profile=profile),
                operation=_authority_operation_for_test,
            )

            assert {item.casilla_id: Decimal(item.value) for item in observed} == values


class TestReadOperationGuard:
    """Verify declaration-reader remote operations are fail-closed."""

    def test_modelo_100_declaration_reader_uses_snapshot_guard(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_snapshot(
                "100", filing_year=_M100_NEWEST, period="0A", operation=_authority_operation_for_test
            )
            policy = read_guard_policy_from_snapshot(snapshot)

            assert policy.classification == "authenticated_read_surface"
            assert policy.requires_authentication is True
            assert policy.requires_aeat_authorization is True
            assert_declarations_read_http(
                "GET",
                DECLARATIONS_LISTING_URL,
                policy=policy,
            )
            with pytest.raises(RegistryValidationError, match="remote write method"):
                assert_declarations_read_http(
                    "POST",
                    DECLARATIONS_LISTING_URL,
                    policy=policy,
                )

    @pytest.mark.parametrize(
        "url",
        (
            f"{COTEJO_DOCUMENT_URL}?CSV=S3RASL6U73H49Y83",
            REGISTER_DOWNLOAD_URL,
        ),
    )
    def test_allowed_get_read_surfaces(self, url: str) -> None:
        assert_declarations_read_http("GET", url)

    @pytest.mark.parametrize("action", ("open-cotejo-pdf", "download-filed-data-file"))
    def test_allowed_browser_actions(self, action: str) -> None:
        assert_declarations_read_browser_action(action)

    def test_unclassified_browser_action_rejected(self) -> None:
        with pytest.raises(RegistryValidationError, match="explicit read-only allow-list"):
            assert_declarations_read_browser_action("new-unreviewed-declarations-click")

    def test_register_download_external_host_rejected(self) -> None:
        with pytest.raises(RegistryValidationError, match="not in allowed read-only hosts"):
            assert_declarations_read_http(
                "GET",
                f"https://example.test{DECLARATIONS_LISTING_BASE_PATH}/zkau?dtid=z_test&cmd_0=download",
            )

    def test_non_read_method_rejected(self) -> None:
        with pytest.raises(RegistryValidationError, match="remote write method"):
            assert_declarations_read_http(
                "POST",
                f"{COTEJO_DOCUMENT_URL}?CSV=S3RASL6U73H49Y83",
            )

    def test_mutating_action_rejected(self) -> None:
        with pytest.raises(RegistryValidationError, match="browser action token"):
            assert_declarations_read_browser_action("Presentar declaracion")


class TestFiledObservationBindings:
    """Verify filed observations can supply registry previous-filing bindings."""

    def test_previous_filing_binding_resolves_from_filed_observation(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            source_reference, casilla_values = _previous_net_income_source(snapshot)

            resolved = resolve_previous_filing_from_observations(
                snapshot.revision,
                (
                    filed_observation(
                        modelo=source_reference.source_modelo,
                        ejercicio=_M130_EJERCICIO - 1,
                        period=source_reference.required_periods[0],
                        casilla_values=casilla_values,
                    ),
                ),
                filing_year=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                operation=_authority_operation_for_test,
            )

            assert resolved == {
                "irpf.previous_year_economic_activity_net_income": sum(casilla_values.values(), Decimal("0")),
            }

    def test_encrypted_filed_observation_roundtrip_supplies_previous_filing_binding(self, tmp_path: Path) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)
            source_reference, casilla_values = _previous_net_income_source(snapshot)
            store = FiledDeclaracionObservationStore(
                tmp_path / "observations",
            )
            observation = filed_observation(
                modelo=source_reference.source_modelo,
                ejercicio=_M130_EJERCICIO - 1,
                period=source_reference.required_periods[0],
                casilla_values=casilla_values,
            )

            with bundled_indexed_authority().operation() as operation:
                manifest_path = store.persist_observation(observation, operation=operation)
            loaded = store.load_observation(manifest_path)
            resolved = resolve_previous_filing_from_observations(
                snapshot.revision,
                (loaded,),
                filing_year=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                operation=_authority_operation_for_test,
            )

            assert resolved == {
                "irpf.previous_year_economic_activity_net_income": sum(casilla_values.values(), Decimal("0")),
            }

    def test_justificante_values_rejected_for_registry_binding_input(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            observation = filed_observation(
                modelo="100",
                ejercicio=_M100_NEWEST,
                period="0A",
                casilla_values={_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("1")},
                source_artefact_kind="justificante_pdf",
            )

            with pytest.raises(SedeParseError, match="justificante metadata"):
                registry_observation_from_filed_declaration(observation, operation=_authority_operation_for_test)

    def test_missing_previous_filing_observation_is_unsatisfied_not_refused(self) -> None:
        """Genuine absence resolves the binding to unsatisfied rather than raising.

        AEAT simply never confirmed this filing; that is not the same defect
        as a structurally malformed binding or observation, and the caller
        (a cross-period clean-state gate, or an operator-facing advisory)
        reports the gap rather than the resolver refusing outright.
        """
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            snapshot = modelo_130_snapshot(operation=_authority_operation_for_test)

            resolved = resolve_previous_filing_from_observations(
                snapshot.revision,
                (),
                filing_year=_M130_EJERCICIO,
                period=Period.from_year_and_code(_M130_EJERCICIO, "1T"),
                operation=_authority_operation_for_test,
            )

            assert "irpf.previous_year_economic_activity_net_income" not in resolved

    def test_observation_of_only_non_numeric_casillas_is_rejected(self) -> None:
        """Skipping every casilla leaves no evidence, and that still refuses.

        Non-numeric casillas are skipped rather than fatal, but a return whose
        every casilla was skipped enrolled nothing -- so the existing
        no-observations refusal is what stops an empty record being persisted as
        if it were evidence.
        """
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            observation = filed_observation(
                modelo="100",
                ejercicio=_M100_NEWEST,
                period="0A",
                casilla_values={_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: "no-decimal"},
            )

            with pytest.raises(SedeParseError, match="no registry casilla observations"):
                registry_observation_from_filed_declaration(observation, operation=_authority_operation_for_test)

    def test_numeric_casillas_enrol_while_non_numeric_ones_are_skipped(self) -> None:
        """A filing's readable amounts survive casillas this channel cannot carry.

        Refusing the whole return over fields never destined for a Decimal map
        discarded its numeric evidence too. The skipped set is not lost: it is
        enumerated by ``non_numeric_observed_casillas`` for the operator.
        """
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            observation = filed_observation(
                modelo="100",
                ejercicio=_M100_NEWEST,
                period="0A",
                casilla_values={
                    _M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("1234.56"),
                    _M100_CASILLA_0180: "CL SANITIZADA 0000 LOCALIDAD",
                },
            )

            registry_observation = registry_observation_from_filed_declaration(
                observation, operation=_authority_operation_for_test
            )

            values = registry_observation.casilla_values
            assert values == {_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("1234.56")}
            assert _M100_CASILLA_0180 not in values
            assert {
                skip.casilla_id
                for skip in non_numeric_observed_casillas(observation, operation=_authority_operation_for_test)
            } == {_M100_CASILLA_0180}

    def test_contradictory_observed_values_rejected(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            observation = filed_observation(
                modelo="100",
                ejercicio=_M100_NEWEST,
                period="0A",
                casilla_values={_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("1")},
            ).model_copy(
                update={
                    "casillas": (
                        ObservedCasillaValue(
                            casilla_id=_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA,
                            value="1",
                            value_kind=CasillaValueKind.NUMERIC,
                            source_artefact_kind="submitted_file",
                            source_locator="field:0224",
                            confidence=1.0,
                        ),
                        ObservedCasillaValue(
                            casilla_id=_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA,
                            value="2",
                            value_kind=CasillaValueKind.NUMERIC,
                            source_artefact_kind="submitted_file",
                            source_locator="field:0224",
                            confidence=1.0,
                        ),
                    ),
                },
            )

            with pytest.raises(SedeParseError, match="contradictory values"):
                registry_observation_from_filed_declaration(observation, operation=_authority_operation_for_test)

    def test_incomplete_observation_coverage_rejected(self) -> None:
        with bundled_indexed_authority().operation() as _authority_operation_for_test:
            observation = filed_observation(
                modelo="100",
                ejercicio=_M100_NEWEST,
                period="0A",
                casilla_values={_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("1")},
                extraction_coverage={"submitted_file": 0.5},
            )

            with pytest.raises(SedeParseError, match="incomplete extraction coverage"):
                registry_observation_from_filed_declaration(observation, operation=_authority_operation_for_test)
