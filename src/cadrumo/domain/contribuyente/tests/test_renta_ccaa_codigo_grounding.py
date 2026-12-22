"""Ground the Modelo 100 CCAA código table in the bundled AEAT record-design XSD.

Every número asserted here is read out of the ``tipo_CCAA`` simpleType of the
bundled Modelo 100 XSDs. The test declares only which AEAT *name* denotes each
community; it never restates a código, so a transcription error in the
production table surfaces as a mismatch instead of being asserted back at
itself.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

import pytest
from defusedxml import ElementTree as DefusedElementTree
from test_support.authority_operation import pinned_operation_for_tests

from ....core.directory_scan import scan_directory
from ....core.resources.bundled_data import bundled_path
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.ccaa_catalogue import ccaa_choices, resolve_ccaa_catalogue
from ..ccaa import CCAA
from ..renta_codes import modelo100_ccaa_codigo, renta_modelo100_ccaa_codigos

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_XS = "{http://www.w3.org/2001/XMLSchema}"
_M100_FILES = bundled_path("corpus", "aeat_official", "disenos_registro", "modelo_100", "files")
_CODIGO_ENTRY = re.compile(r'"(\d{2})"\s*=\s*([^,\]]+)')

# Which AEAT name denotes each community. This is an identity statement -- that
# "ILLES BALEARS" is the Balearic Islands and "C. VALENCIANA" the Valencian
# Community -- and deliberately carries no números: the códigos come from the
# XSD, so this binding cannot launder a wrong one.
_AEAT_NOMBRE: dict[CCAA, str] = {
    CCAA.from_registry("andalucia"): "ANDALUCIA",
    CCAA.from_registry("aragon"): "ARAGÓN",
    CCAA.from_registry("asturias"): "ASTURIAS",
    CCAA.from_registry("baleares"): "ILLES BALEARS",
    CCAA.from_registry("canarias"): "CANARIAS",
    CCAA.from_registry("cantabria"): "CANTABRIA",
    CCAA.from_registry("castilla_la_mancha"): "CASTILLA Y LA MANCHA",
    CCAA.from_registry("castilla_y_leon"): "CASTILLA Y LEÓN",
    CCAA.from_registry("cataluna"): "CATALUÑA",
    CCAA.from_registry("extremadura"): "EXTREMADURA",
    CCAA.from_registry("galicia"): "GALICIA",
    CCAA.from_registry("madrid"): "MADRID",
    CCAA.from_registry("murcia"): "REGIÓN DE MURCIA",
    CCAA.from_registry("la_rioja"): "LA RIOJA",
    CCAA.from_registry("comunidad_valenciana"): "C. VALENCIANA",
    CCAA.from_registry("ceuta"): "CIUDAD DE CEUTA",
    CCAA.from_registry("melilla"): "CIUDAD DE MELILLA",
}


class _TerritoryWithoutCodigo(StrEnum):
    """A residence territory outside :class:`CCAA`'s common-regime catalogue.

    "No residente" is a real AEAT código (20) that the catalogue carries no token
    for, so this stands in for the case the mapper must refuse: something
    territory-shaped that carries no Modelo 100 código reachable from the enum.
    """

    NO_RESIDENTE = "no_residente"


def _bundled_xsds() -> tuple[Path, ...]:
    """Return every bundled Modelo 100 record-design XSD."""
    return scan_directory(_M100_FILES, pattern="*esquema-xsd*.xsd")


def _tipo_ccaa(xsd: Path) -> tuple[frozenset[str], dict[str, str]]:
    """Return the ``tipo_CCAA`` enumeration and its documented código table.

    The código table is an ``xs:documentation`` annotation inside the same
    simpleType that carries the ``xs:enumeration`` constraining
    ``codigoCADeclaracion``, so the two cannot disagree with each other or with
    AEAT's own validator.
    """
    root = DefusedElementTree.parse(xsd).getroot()
    assert root is not None, f"{xsd.name} parsed to an empty document"
    for simple_type in root.iter(f"{_XS}simpleType"):
        if simple_type.get("name") != "tipo_CCAA":
            continue
        enumeration = frozenset(
            value for node in simple_type.iter(f"{_XS}enumeration") if (value := node.get("value")) is not None
        )
        documented: dict[str, str] = {}
        for node in simple_type.iter(f"{_XS}documentation"):
            for codigo, nombre in _CODIGO_ENTRY.findall(node.text or ""):
                documented[codigo] = nombre.strip()
        return enumeration, documented
    raise AssertionError(f"{xsd.name} declares no tipo_CCAA simpleType")


def _authoritative_table() -> dict[str, str]:
    """Return the código -> nombre table the bundled exercises agree on."""
    _, documented = _tipo_ccaa(
        _M100_FILES / "29-100-esquema-xsd-ejercicio-2024-actualizado-19-01-2026-747-kb-ejecutable.xsd",
    )
    return documented


def test_the_bundled_record_design_xsds_are_readable() -> None:
    """The corpus the rest of this module reads is present and parses.

    Without this, a corpus that failed to resolve would make every grounding
    assertion below pass vacuously over an empty table.
    """
    xsds = _bundled_xsds()

    assert len(xsds) == 6, f"expected six bundled Modelo 100 XSDs, found {[p.name for p in xsds]}"
    for xsd in xsds:
        enumeration, documented = _tipo_ccaa(xsd)
        assert enumeration, f"{xsd.name} declares an empty tipo_CCAA enumeration"
        assert documented, f"{xsd.name} documents no código table"


def test_every_bundled_exercise_declares_the_same_codigo_table() -> None:
    """All six exercises agree, so grounding on one is not a single-revision pin."""
    tables = {xsd.name: _tipo_ccaa(xsd) for xsd in _bundled_xsds()}
    distinct_enumerations = {enumeration for enumeration, _ in tables.values()}
    distinct_documented = {tuple(sorted(documented.items())) for _, documented in tables.values()}

    assert len(distinct_enumerations) == 1, f"tipo_CCAA enumeration diverges across exercises: {tables.keys()}"
    assert len(distinct_documented) == 1, f"tipo_CCAA código table diverges across exercises: {tables.keys()}"


def _mismatches_against_xsd(table: Mapping[CCAA, str], documented: Mapping[str, str]) -> list[str]:
    """Return one message per community whose código differs from AEAT's."""
    nombre_to_codigo = {nombre: codigo for codigo, nombre in documented.items()}
    found: list[str] = []
    for community, nombre in _AEAT_NOMBRE.items():
        assert nombre in nombre_to_codigo, (
            f"AEAT documents no entry named {nombre!r}; documented: {sorted(documented.values())}"
        )
        expected = nombre_to_codigo[nombre]
        actual = table.get(community)
        if actual != expected:
            found.append(f"{community.value}: table says {actual!r}, AEAT assigns {expected!r} to {nombre!r}")
    return found


def test_production_codigos_match_the_xsd_documented_table(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """Each community's código equals the one AEAT documents under its name."""
    assert (
        _mismatches_against_xsd(renta_modelo100_ccaa_codigos(authority=governed_fact_scope), _authoritative_table())
        == []
    )


def test_the_accessor_and_the_table_agree(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """The exported accessor returns exactly what the grounded table holds."""
    for community in ccaa_choices(authority=governed_fact_scope):
        assert (
            modelo100_ccaa_codigo(community, authority=governed_fact_scope)
            == renta_modelo100_ccaa_codigos(authority=governed_fact_scope)[community]
        )


def test_the_grounding_detects_a_swapped_codigo(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """Proof the grounding above has teeth rather than passing vacuously.

    Madrid and Murcia are the pair the competing numberings actually confuse --
    Modelo 763 assigns 13 to Madrid where Modelo 100 assigns it to Región de
    Murcia -- so a table carrying that swap must be reported as two mismatches.
    A grounding check that stayed silent here would certify a declaration naming
    the wrong comunidad.
    """
    documented = _authoritative_table()
    madrid = CCAA.from_registry(
        str(resolve_ccaa_catalogue(effective_date=None, authority=governed_fact_scope).require_member_name("MADRID"))
    )
    murcia = CCAA.from_registry(
        str(resolve_ccaa_catalogue(effective_date=None, authority=governed_fact_scope).require_member_name("MURCIA"))
    )
    swapped = dict(renta_modelo100_ccaa_codigos(authority=governed_fact_scope))
    swapped[madrid], swapped[murcia] = (
        renta_modelo100_ccaa_codigos(authority=governed_fact_scope)[murcia],
        renta_modelo100_ccaa_codigos(authority=governed_fact_scope)[madrid],
    )

    reported = _mismatches_against_xsd(swapped, documented)

    assert len(reported) == 2
    assert any(message.startswith("madrid:") for message in reported)
    assert any(message.startswith("murcia:") for message in reported)


def test_every_ccaa_member_carries_a_codigo(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """No community may fall out of the table and export as a default."""
    choices = set(ccaa_choices(authority=governed_fact_scope))
    assert set(renta_modelo100_ccaa_codigos(authority=governed_fact_scope)) == choices
    assert set(_AEAT_NOMBRE) == choices


def test_production_codigos_are_accepted_by_the_xsd_enumeration(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """Every exported código passes the constraint AEAT's validator applies."""
    enumeration, _ = _tipo_ccaa(
        _M100_FILES / "29-100-esquema-xsd-ejercicio-2024-actualizado-19-01-2026-747-kb-ejecutable.xsd",
    )

    assert set(renta_modelo100_ccaa_codigos(authority=governed_fact_scope).values()) <= enumeration


def test_the_two_ciudades_autonomas_are_reachable_and_no_residente_is_not(
    governed_fact_scope: PinnedAuthorityOperation,
) -> None:
    """18 and 19 are claimed by the two ciudades autónomas; 20 is claimed by nothing.

    Ceuta and Melilla are territorio común for IRPF and file Modelo 100, so their
    códigos are exported like any comunidad's. "No residente" is not a residence
    this catalogue records, so no member may claim it.
    """
    documented = _authoritative_table()
    exported = renta_modelo100_ccaa_codigos(authority=governed_fact_scope)

    assert documented["18"] == "CIUDAD DE CEUTA"
    assert documented["19"] == "CIUDAD DE MELILLA"
    assert documented["20"] == "NO RESIDENTE"
    assert exported[CCAA.from_registry("ceuta")] == "18"
    assert exported[CCAA.from_registry("melilla")] == "19"
    assert "20" not in set(exported.values())


def test_codigos_14_and_15_are_assigned_to_nothing() -> None:
    """AEAT's table skips 14 and 15; neither the enumeration nor the docs use them."""
    enumeration, documented = _tipo_ccaa(
        _M100_FILES / "29-100-esquema-xsd-ejercicio-2024-actualizado-19-01-2026-747-kb-ejecutable.xsd",
    )

    assert enumeration.isdisjoint({"14", "15"})
    assert "14" not in documented
    assert "15" not in documented


def test_modelo100_ccaa_codigo_refuses_a_territory_with_no_codigo() -> None:
    """An unmappable territory fails the export instead of defaulting.

    The control the grounding needs: a territory-shaped value carrying no Modelo
    100 código must raise rather than return a fallback, because a declaration
    naming the wrong territory still validates against AEAT's schema.
    """
    with pytest.raises(ValueError, match="no Modelo 100 CCAA código is assigned"):
        modelo100_ccaa_codigo(_TerritoryWithoutCodigo.NO_RESIDENTE, authority=pinned_operation_for_tests())


@pytest.mark.parametrize("token", ["pais_vasco", "navarra", "no_residente", "", "MADRID"])
def test_modelo100_ccaa_codigo_refuses_tokens_outside_the_catalogue(token: str) -> None:
    """Foral regimes and non-canonical spellings refuse."""
    with pytest.raises(ValueError, match="no Modelo 100 CCAA código is assigned"):
        modelo100_ccaa_codigo(token, authority=pinned_operation_for_tests())


def test_canonical_tokens_resolve_the_same_as_their_enum_member(governed_fact_scope: PinnedAuthorityOperation) -> None:
    """The join may hold either the member or its canonical token."""
    for community in ccaa_choices(authority=governed_fact_scope):
        assert modelo100_ccaa_codigo(community.value, authority=governed_fact_scope) == modelo100_ccaa_codigo(
            community, authority=governed_fact_scope
        )
