"""Each AEAT Modelo 345 design renders its nested fixed-width slots exactly."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.export_value_policy import ExportValuePolicy
from cadrumo.domain.calculations.registry.fixed_width_codec import render_fixed_width_export_field
from cadrumo.domain.calculations.registry.tests.authored_editions import revision_covering

from ...compiler.authority import compiled_bundled_authority
from ...tests.authored_edition_support import source_first_exercise, source_reference
from ..export_field_literal_source_pins import source_pinned_345_transport_constant
from ..export_tree import render_complete_export_tree
from ..render_check import GeneratedExportBootstrapTransport, revision_render_inputs

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


# Position 271 is the negative predicate in the 2023 and 2024 designs («NO SUPERIORES A 60.000
# EUROS») and the affirmative one in the 2025 design, so each edition's slot carries its own casilla.
_DESIGNS = (
    (
        "aeat-dr-345-2023",
        "94800d433248ad6bd9baf1213fe2ae512732d21520b923cc0ce2c044edd247de",
        "rendimientos-trabajo-no-superiores-60000",
    ),
    (
        "aeat-dr-345-2024",
        "90b12b42a644c55793a93831cc279bc6cdaad832802d3e7b1f309a0743a46c1f",
        "rendimientos-trabajo-no-superiores-60000",
    ),
    (
        "aeat-dr-345-2025",
        "fb0faaf68f8b0de29316bdc65eaeb3ba0dcb8a441eea4d5415d0cb4517c287fd",
        "rendimientos-trabajo-superiores-60000",
    ),
)


_SOPORTE_CONTENT = "Se cumplimentará la siguiente clave: 'T': Transmisión telemática."


def test_modelo_345_soporte_code_is_refused_for_a_design_outside_the_reviewed_pins() -> None:
    source_ref, _sha256, _casilla = _DESIGNS[-1]
    exercise = source_first_exercise(source_reference(source_ref))
    inputs = revision_render_inputs(
        compiled_bundled_authority(),
        modelo="345",
        revision=str(revision_covering("345", exercise).id),
        source_ref=source_ref,
        bootstrap_transport=None,
        filing_year=exercise,
        period="0A",
    )
    soporte = next(
        field
        for field in inputs.joined.fields
        if str(field.semantic_entry.export_field_id) == "modelo-345-t1-tipo-soporte"
    )
    assert source_pinned_345_transport_constant(soporte, inputs.render_profile, _SOPORTE_CONTENT) == "T"
    unpinned = inputs.render_profile.model_copy(
        update={
            "design_identity": inputs.render_profile.design_identity.model_copy(
                update={"source_ref": "aeat-dr-345-2023-archive", "source_sha256": "0" * 64}
            )
        }
    )
    with pytest.raises(RegistryValidationError, match="modelo 345 telematic constant"):
        source_pinned_345_transport_constant(soporte, unpinned, _SOPORTE_CONTENT)


@pytest.mark.parametrize(("source_ref", "source_sha256", "position_271_casilla"), _DESIGNS)
def test_modelo_345_source_complete_nested_render(
    tmp_path: Path, source_ref: str, source_sha256: str, position_271_casilla: str
) -> None:
    exercise = source_first_exercise(source_reference(source_ref))
    revision = str(revision_covering("345", exercise).id)
    inputs = revision_render_inputs(
        compiled_bundled_authority(),
        modelo="345",
        revision=revision,
        source_ref=source_ref,
        bootstrap_transport=GeneratedExportBootstrapTransport(
            layout_id=f"generated-modelo-345-{revision}-fichero",
            line_ending="none",
            source_ref=source_ref,
            source_sha256=source_sha256,
        ),
        filing_year=exercise,
        period="0A",
    )
    rendered = render_complete_export_tree(
        tmp_path / "export",
        revision_id=inputs.revision_id,
        joined=inputs.joined,
        semantic_map=inputs.semantic_map,
        transport_profile=inputs.transport_profile,
        render_profile=inputs.render_profile,
        render_profile_source_evidence=inputs.render_profile_source_evidence,
    )

    assert len(inputs.joined.fields) == len(rendered.field_derivations) == 43
    assert len(rendered.layout.records) == 2
    assert all(sum(field.length or 0 for field in record.fields) == 500 for record in rendered.layout.records)
    assert len(rendered.output_files) == 3

    fields = {str(field.id): field for record in rendered.layout.records for field in record.fields}
    support = fields["modelo-345-t1-tipo-soporte"]
    assert (support.offset, support.length, support.literal) == (58, 1, "T")
    fund_registration = fields["modelo-345-t2-fondo-pensiones-numero-registro"]
    assert (fund_registration.offset, fund_registration.length) == (147, 5)
    assert fund_registration.value_policy is ExportValuePolicy.MISTYPED_ALPHANUMERIC_TEXT
    pias_date = fields["modelo-345-t2-pias-fecha-primera-prima"]
    assert (pias_date.offset, pias_date.length) == (170, 8)
    assert pias_date.value_policy is ExportValuePolicy.YYYYMMDD
    pias_amount = fields["modelo-345-t2-pias-importe-acumulado"]
    assert (pias_amount.offset, pias_amount.length, pias_amount.decimals) == (178, 12, 2)
    assert pias_amount.value_policy is ExportValuePolicy.IMPLIED_DECIMAL
    by_offset = {
        (record.record_type, field.offset): field for record in rendered.layout.records for field in record.fields
    }
    assert by_offset[("declarado", 271)].casilla_id == position_271_casilla


@pytest.mark.parametrize(("source_ref", "source_sha256", "position_271_casilla"), _DESIGNS)
def test_modelo_345_pepp_values_reach_their_official_subfield_bytes(
    tmp_path: Path, source_ref: str, source_sha256: str, position_271_casilla: str
) -> None:
    # Each design subdivides 190-270 DATOS ADICIONALES PARA LA CLAVE M into 190-229 DENOMINACIÓN DEL
    # PEPP, 230-269 NÚMERO DE INSCRIPCIÓN DEL PEPP and 270 CUENTA/SUBCUENTA; the parent is no slot.
    del position_271_casilla
    exercise = source_first_exercise(source_reference(source_ref))
    revision = str(revision_covering("345", exercise).id)
    inputs = revision_render_inputs(
        compiled_bundled_authority(),
        modelo="345",
        revision=revision,
        source_ref=source_ref,
        bootstrap_transport=GeneratedExportBootstrapTransport(
            layout_id=f"generated-modelo-345-{revision}-fichero",
            line_ending="none",
            source_ref=source_ref,
            source_sha256=source_sha256,
        ),
        filing_year=exercise,
        period="0A",
    )
    rendered = render_complete_export_tree(
        tmp_path / "export",
        revision_id=inputs.revision_id,
        joined=inputs.joined,
        semantic_map=inputs.semantic_map,
        transport_profile=inputs.transport_profile,
        render_profile=inputs.render_profile,
        render_profile_source_evidence=inputs.render_profile_source_evidence,
    )
    declarado = next(record for record in rendered.layout.records if record.record_type == "declarado")
    assert "datos-adicionales-clave-m" not in {str(field.casilla_id) for field in declarado.fields}
    entered = {
        "pepp-denominacion": "Pepp ahorro Europa",
        "pepp-numero-inscripcion": "ES000123PEPP",
        "pepp-cuenta-subcuenta": "S",
    }
    record = bytearray(b" " * 500)
    for field in declarado.fields:
        if str(field.casilla_id) not in entered:
            continue
        assert field.offset is not None
        assert field.length is not None
        text = render_fixed_width_export_field(field, entered[str(field.casilla_id)], record=declarado)
        record[field.offset - 1 : field.offset - 1 + field.length] = text.encode("latin-1")
    assert record[189:229] == b"PEPP AHORRO EUROPA".ljust(40)
    assert record[229:269] == b"ES000123PEPP".ljust(40)
    assert record[269:270] == b"S"
