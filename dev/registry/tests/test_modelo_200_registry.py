"""Modelo 200 registry behaviour backed by official source corpus."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from html import unescape
from typing import get_args

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.filing.draft_construction import build_draft
from cadrumo.application.filing.export import export_draft
from cadrumo.application.filing.export_verification import FilingExportValidatedPayload
from cadrumo.application.filing.producer_snapshot_m200 import Modelo200ProfileFacts
from cadrumo.application.filing.runtime import ModeloOperatorProfile, schema_provider_from_authority
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.filing_projection_ref import (
    FilingProjectionRef,
    compile_filing_projection_ref,
    filing_projection_ref_casilla_id,
)
from cadrumo.core.period import Period
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.runtime_graph import expression_casilla_refs
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.submission.models import ModeloDraftStatus
from dev.registry.compiler.authority import compiled_bundled_authority
from dev.registry.compiler.legal_grounding import verify_legal_catalogue_grounding
from dev.registry.compiler.loader import modelo_fact_scope
from dev.registry.edition_export_scenarios import m200_export_scenario
from dev.registry.edition_round_trip import SYNTHETIC_TAX_ID

from .authored_edition_support import (
    newest_authored_editions,
    revision_covering,
    source_first_exercise,
    source_with_sha256,
    sources_where,
)
from .filing_reach_support import with_filing_reach

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

# The two newest Modelo 200 editions the registry authors. The AEAT manual worked examples the
# calculation oracles reproduce are the earlier edition's, which the newest edition's design
# continues.
_ORACLE_EXERCISE, _CURRENT_EXERCISE = newest_authored_editions("200", 2)


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _m200_casilla(value: object, *, surface: str = "test_modelo_200_registry.casilla") -> CasillaId:
    return validated_casilla_id(value, surface=surface)


def _projection_slot(reference: FilingProjectionRef) -> int:
    """Read the slot shared by the M200 projection-ref members."""
    slot = reference.model_dump(mode="python").get("slot")
    if not isinstance(slot, int):
        raise AssertionError(f"M200 projection reference has no integer slot: {reference!r}")
    return slot


_M200_RESULTADO_CONTABLE_CASILLA: CasillaId = validated_casilla_id(
    "DP200012:00501", surface="_M200_RESULTADO_CONTABLE_CASILLA"
)
_M200_BASE_IMPONIBLE_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:00552",
    surface="_M200_BASE_IMPONIBLE_CASILLA",
)
_M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:01033",
    surface="_M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA",
)
_M200_BONIFICACIONES_CASILLA: CasillaId = validated_casilla_id("DP200014:01034", surface="_M200_BONIFICACIONES_CASILLA")
_M200_CUOTA_LIQUIDA_PREVIA_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:00582",
    surface="_M200_CUOTA_LIQUIDA_PREVIA_CASILLA",
)
_M200_CUOTA_LIQUIDA_PREVIA_FORMULA = "modelo-200-cuota-integra-ajustada-positiva"
_M200_CUOTA_LIQUIDA_CASILLA: CasillaId = validated_casilla_id("DP200014B:00592", surface="_M200_CUOTA_LIQUIDA_CASILLA")
_M200_CUOTA_LIQUIDA_FORMULA = "modelo-200-cuota-liquida"
_M200_CUOTA_LIQUIDA_POSITIVA_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:01766",
    surface="_M200_CUOTA_LIQUIDA_POSITIVA_CASILLA",
)
_M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:01784",
    surface="_M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA",
)
_M200_CUOTA_EJERCICIO_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:00599",
    surface="_M200_CUOTA_EJERCICIO_CASILLA",
)
_M200_CUOTA_DIFERENCIAL_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:00611",
    surface="_M200_CUOTA_DIFERENCIAL_CASILLA",
)
_M200_CUOTA_LIQUIDA_RESTA_AJUSTES_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:00619",
    surface="_M200_CUOTA_LIQUIDA_RESTA_AJUSTES_CASILLA",
)
_M200_TIPO_GRAVAMEN_CASILLA: CasillaId = validated_casilla_id("DP200014:00558", surface="_M200_TIPO_GRAVAMEN_CASILLA")
_M200_BASE_NIVELACION_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:01330",
    surface="_M200_BASE_NIVELACION_CASILLA",
)
_M200_CUOTA_INTEGRA_CASILLA: CasillaId = validated_casilla_id("DP200014:00562", surface="_M200_CUOTA_INTEGRA_CASILLA")
_M200_FORM_ORDER_REF = "orden-hac-657-2025:modelo-200"


def _base_inputs(
    base: Decimal,
    *,
    cuota_liquida_positiva: Decimal = Decimal("0"),
    cuota_liquida_negativa: Decimal = Decimal("0"),
) -> dict[CasillaId, Decimal]:
    return {
        _M200_RESULTADO_CONTABLE_CASILLA: base,
        _M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA: Decimal("0"),
        _M200_BONIFICACIONES_CASILLA: Decimal("0"),
        _M200_CUOTA_LIQUIDA_POSITIVA_CASILLA: cuota_liquida_positiva,
        _M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA: cuota_liquida_negativa,
    }


def _load_modelo_200():
    authority = compiled_bundled_authority()
    return authority.modelo("200"), authority.catalogues


def test_modelo_200_validates_with_deadline_and_schedule_catalogue_refs() -> None:
    modelo, catalogues = _load_modelo_200()

    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_ORACLE_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    construct = snapshot.revision.constructs[0]
    assert construct.filing_schedules == ("modelo-200-anual",)
    assert construct.deadline_windows == (f"modelo-200-{_ORACLE_EXERCISE}-0a",)
    linked_surfaces = {
        link.surface for link in snapshot.revision.application_links if link.id in construct.application_links
    }
    assert {
        "calculation",
        "filing",
        "review",
        "approval",
        "reconciliation",
        "deadline",
        "portal",
        "workflow",
    } <= linked_surfaces


# The exercise of the official Modelo 200 design whose generated layout is published,
# found by the design's pinned bytes.
_GENERATED_LAYOUT_EXERCISE = source_first_exercise(
    source_with_sha256("92392cdb46d8e7c7f6e4e6477306570e15edfd64d5ea3e6d631e5cf847dd5509")
)


def test_modelo_200_generated_layout_reaches_exactly_its_declared_grade() -> None:
    """The published generated layout is served at the grade its edition declares, and no higher.

    A layout is not a filing claim. The edition carrying it is read at
    calculation grade, where the layout and its casillas are present; a filing
    snapshot is served only if the edition itself declares filing grade, and
    is otherwise refused at the authority boundary with the declared rung named.
    """
    modelo, catalogues = _load_modelo_200()

    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_GENERATED_LAYOUT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    assert len(snapshot.revision.export_layouts) == 1
    assert snapshot.revision.casillas

    declared = snapshot.revision.effective_authority_grade
    if declared is RegistryAuthorityGrade.FILING:
        filing = build_snapshot(
            modelo,
            catalogues,
            source_root=bundled_path(),
            filing_year=_GENERATED_LAYOUT_EXERCISE,
            period="0A",
            grade=RegistryAuthorityGrade.FILING,
        )
        assert filing.revision.id == snapshot.revision.id
        return
    with pytest.raises(RegistryValidationError) as exc_info:
        build_snapshot(
            modelo,
            catalogues,
            source_root=bundled_path(),
            filing_year=_GENERATED_LAYOUT_EXERCISE,
            period="0A",
            grade=RegistryAuthorityGrade.FILING,
        )
    assert str(exc_info.value) == (
        f"modelo 200 revision {snapshot.revision.id} declares {declared.value!r} authority grade, "
        "which cannot satisfy the requested 'filing' snapshot authority."
    )


# Every bundled Modelo 200 approving order, read with the exercise its applicability
# opens; its filing campaign runs in the following year.
_ORDER_FORM_SOURCES = tuple(
    sorted(
        source.id
        for source in sources_where(
            lambda source: source.id.startswith("boe-modelo-200-") and source.id.endswith("-form"),
        )
    )
)


@pytest.mark.parametrize("source_id", _ORDER_FORM_SOURCES)
def test_modelo_200_calendar_year_deadline_matches_boe_order(source_id: str) -> None:
    modelo, catalogues = _load_modelo_200()
    source = catalogues.sources[source_id]
    exercise = source_first_exercise(source)
    campaign = exercise + 1
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=exercise,
        period="0A",
        grade=RegistryAuthorityGrade.APPLICABILITY,
    )

    (window,) = [window for window in snapshot.revision.deadline_windows if window.filing_year == exercise]
    source_text = " ".join(_normalized_text((bundled_path() / source.corpus_path).read_text(encoding="utf-8")).split())
    cutoff = re.search(rf"desde el dia 1 de julio hasta el (\d+) de julio de {campaign}", source_text)

    assert "modelo 200 de declaracion del impuesto sobre sociedades" in source_text
    assert re.search(r"(25|veinticinco) dias naturales siguientes a los seis meses posteriores", source_text)
    assert cutoff is not None
    assert window.opens_on == date(campaign, 7, 1)
    assert window.closes_on == date(campaign, 7, 25)
    assert window.payment_cutoff_on == date(campaign, 7, int(cutoff.group(1)))


def test_modelo_200_form_order_is_boe_corpus_backed() -> None:
    modelo, catalogues = _load_modelo_200()
    revision = modelo.revisions[revision_covering("200", _ORACLE_EXERCISE).id]
    legal = {_M200_FORM_ORDER_REF: catalogues.legal[_M200_FORM_ORDER_REF]}

    # Grounding is proved against the bundled corpus itself: the evidence
    # projection is carried by the eager baseline artifact, not by this
    # compiled view, so asking it here proved nothing about the citation.
    verify_legal_catalogue_grounding(legal, source_root=bundled_path())

    assert _M200_FORM_ORDER_REF in modelo.legal_refs
    assert _M200_FORM_ORDER_REF in revision.legal_refs
    assert revision.orden_aplicabilidad == (_M200_FORM_ORDER_REF,)
    assert catalogues.sources[f"aeat-modelo-200-manual-{_ORACLE_EXERCISE}"].evidence_tier == "official_source_guidance"
    (order_form,) = sources_where(
        lambda source: (
            source.id.startswith("boe-modelo-200-")
            and source.id.endswith("-form")
            and source.applies_from is not None
            and source.applies_from.year == _ORACLE_EXERCISE
        )
    )
    assert order_form.evidence_tier == "official_source_guidance"
    reference = legal[_M200_FORM_ORDER_REF]
    assert reference.document_id == "BOE-A-2025-12818"
    assert reference.kind == "orden"
    assert reference.article == "modelo 200"
    assert "aprobado en el artículo 1 de la presente orden" in reference.required_text


def test_modelo_200_schedule_is_annual_for_calendar_year_entities() -> None:
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    schedule = snapshot.revision.filing_schedules[0]
    assert schedule.period_kind == "annual"
    assert schedule.periods == ("0A",)
    assert snapshot.revision.period_selector.periods == ("0A",)


def test_modelo_200_projection_endpoints_keep_design_derived_slot_caps_and_no_casilla_address() -> None:
    """Every live M200 repeating family ends exactly at its diseño-derived slot cap.

    The endpoint declaration set is generated from the official record design;
    the core type must admit every declared slot and reject precisely its next
    integer.  Deriving the bound from that live declaration set avoids a second
    table of M200 family capacities in this test.
    """
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    m200_references = tuple(
        endpoint.projection_ref
        for endpoint in snapshot.revision.projection_endpoints
        if endpoint.projection_ref.projection_kind.startswith("m200_")
    )
    core_m200_types = {
        model_type
        for model_type in get_args(get_args(FilingProjectionRef)[0])
        if get_args(model_type.model_fields["projection_kind"].annotation)[0].startswith("m200_")
    }

    assert {type(reference) for reference in m200_references} == core_m200_types
    for model_type in core_m200_types:
        references = tuple(reference for reference in m200_references if type(reference) is model_type)
        declared_slots = {_projection_slot(reference) for reference in references}
        slot_cap = max(declared_slots)
        code_bound = {metadata.le for metadata in model_type.model_fields["slot"].metadata if hasattr(metadata, "le")}

        assert declared_slots == set(range(1, slot_cap + 1))
        assert code_bound == set(), "the revision's endpoints own the slot cap"
        assert all(filing_projection_ref_casilla_id(reference) is None for reference in references)

        cap_plus_one = references[0].model_dump(mode="json") | {"slot": slot_cap + 1}
        assert compile_filing_projection_ref(cap_plus_one) not in m200_references


def test_modelo_200_liquidacion_cuota_chain_casillas_resolve_under_their_segmento() -> None:
    """The Liquidación cuota-chain casillas resolve under their DP200014 / DP200014B segmento.

    The segment-scoped metadata model lets Modelo 200 declare its
    Liquidación III / IV cuota-chain casillas under the AEAT record
    segments that carry them, distinct from the ECPN occurrences of the
    same five-digit numbers. This test resolves each cuota-chain casilla
    by its composed `(segmento:number)` id on the built snapshot and
    asserts it carries the expected `segmento` and bare `number`:
    `00552`, `00558`, `00562` in the Liquidación III segment `DP200014`
    and `00592`, `00599`, `00611` in the Liquidación IV segment
    `DP200014B`. It also asserts each is grounded with `legal_refs` and
    `source_refs`, the calculation-grounding contract.
    """
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    casilla_by_id = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    expected: dict[CasillaId, tuple[str, str]] = {
        _M200_BASE_IMPONIBLE_CASILLA: ("DP200014", "00552"),
        _M200_TIPO_GRAVAMEN_CASILLA: ("DP200014", "00558"),
        _M200_CUOTA_INTEGRA_CASILLA: ("DP200014", "00562"),
        _M200_CUOTA_LIQUIDA_PREVIA_CASILLA: ("DP200014", "00582"),
        _M200_CUOTA_LIQUIDA_CASILLA: ("DP200014B", "00592"),
        _M200_CUOTA_EJERCICIO_CASILLA: ("DP200014B", "00599"),
        _M200_CUOTA_DIFERENCIAL_CASILLA: ("DP200014B", "00611"),
        _M200_CUOTA_LIQUIDA_RESTA_AJUSTES_CASILLA: ("DP200014B", "00619"),
    }
    for casilla_id, (segmento, number) in expected.items():
        casilla = casilla_by_id.get(casilla_id)
        assert casilla is not None, (
            f"Liquidación cuota-chain casilla {casilla_id!r} must resolve on the "
            "Modelo 200 snapshot under its segment-scoped identity"
        )
        assert casilla.segmento == segmento
        assert casilla.number == number
        assert casilla.legal_refs, f"casilla {casilla_id!r} must carry legal_refs grounding"
        assert casilla.source_refs, f"casilla {casilla_id!r} must carry source_refs grounding"


def test_modelo_200_liquidacion_014_014b_formulas_use_segment_identities() -> None:
    """Liquidación III/IV formulas cannot bind reused bare ECPN numbers."""
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    formulas_by_target = {formula.target_casilla_id: formula for formula in snapshot.revision.formulas}
    casillas_by_id = {casilla.id: casilla for casilla in snapshot.revision.casillas}

    assert casillas_by_id[_M200_CUOTA_LIQUIDA_PREVIA_CASILLA].input_kind == InputKind.COMPUTED
    assert casillas_by_id[_M200_CUOTA_LIQUIDA_PREVIA_CASILLA].formula == _M200_CUOTA_LIQUIDA_PREVIA_FORMULA
    assert casillas_by_id[_M200_CUOTA_LIQUIDA_CASILLA].input_kind == InputKind.COMPUTED
    assert casillas_by_id[_M200_CUOTA_LIQUIDA_CASILLA].formula == _M200_CUOTA_LIQUIDA_FORMULA

    ajustada_refs = set(expression_casilla_refs(formulas_by_target[_M200_CUOTA_LIQUIDA_PREVIA_CASILLA].expression))
    assert {
        _M200_CUOTA_INTEGRA_CASILLA,
        _m200_casilla("DP200014:00567"),
        _m200_casilla("DP200014:00568"),
        _m200_casilla("DP200014:00563"),
        _m200_casilla("DP200014:00566"),
        _m200_casilla("DP200014:00576"),
        _m200_casilla("DP200014:00569"),
        _m200_casilla("DP200014:00570"),
        _m200_casilla("DP200014:00572"),
        _m200_casilla("DP200014:00571"),
        _m200_casilla("DP200014:00575"),
        _m200_casilla("DP200014:00577"),
        _m200_casilla("DP200014:00581"),
    } <= ajustada_refs
    assert (
        not {
            "00567",
            "00568",
            "00563",
            "00566",
            "00576",
            "00569",
            "00570",
            "00572",
            "00571",
            "00575",
            "00577",
            "00581",
            "00582",
        }
        & ajustada_refs
    )

    liquida_refs = set(expression_casilla_refs(formulas_by_target[_M200_CUOTA_LIQUIDA_CASILLA].expression))
    # The manual's operation subtracts the deductions applied from 00582 and floors at zero; the
    # cuota liquida minima 00619 bounds the deductions consigned, not the cuota liquida itself.
    assert _M200_CUOTA_LIQUIDA_RESTA_AJUSTES_CASILLA not in liquida_refs
    assert {
        _M200_CUOTA_LIQUIDA_PREVIA_CASILLA,
        _m200_casilla("DP200014B:00583"),
        _m200_casilla("DP200014B:00585"),
        _m200_casilla("DP200014B:00584"),
        _m200_casilla("DP200014B:00588"),
        _m200_casilla("DP200014B:00565"),
        _m200_casilla("DP200014B:00590"),
        _m200_casilla("DP200014B:00399"),
        _m200_casilla("DP200014B:00082"),
    } <= liquida_refs
    assert (
        not {
            "00582",
            "00619",
            "00583",
            "00585",
            "00584",
            "00588",
            "00565",
            "00590",
            "00399",
            "00082",
        }
        & liquida_refs
    )

    # The fichero-BOE half of this assertion is absent because the
    # `modelo-200-fichero-boe` layout has never been built: its official record
    # design carries producer fields with no canonical typed producer authority,
    # and a partial layout would permit silent under-declaration. Nothing asserts
    # that absence is correct -- it is a capability gap, reported by the filing
    # capability worklist, which derives the list from the registry and clears a
    # modelo the moment its layout is authored. The segment-identity contract
    # above stands on its own.


def test_modelo_200_page_14_cuota_chain_matches_aeat_manual_worked_example() -> None:
    """The page-14 cuota chain evaluates to the AEAT manual's worked-example oracle.

    The Manual práctico de Sociedades 2024 carries a fully worked
    liquidación example ("Liquidación del IS 2024 sin tributación
    mínima", manual pages 399 and 401). For a company tributing
    exclusively to the Administración del Estado it publishes these
    figures on the cuota chain:

    - cuota líquida ``00592`` = 0
    - retenciones e ingresos a cuenta ``01766`` = 20.000
    - **cuota del ejercicio a ingresar o a devolver ``00599`` = -20.000**
    - pagos fraccionados (sum of ``00601`` / ``00603`` / ``00605``) = 10.000
    - **cuota diferencial ``00611`` = -30.000**

    The two bold figures are AEAT-published oracle values lifted
    verbatim from the manual table — they are *not* recomputed by the
    test author from the registry formula, so this satisfies the
    aeat-quality-gates rule: the test fails if the
    registry formula diverges from the AEAT manual.

    The retenciones and pagos-fraccionados amounts hold their positive
    values; the manual table renders the subtracted items with a
    leading minus as a display convention. The registry formula
    ``00599 = (00625 / 100) x (00592 - 01766 - 01784)`` and
    ``00611 = 00599 - pagos_fraccionados`` produce the signed results.
    Pagos fraccionados ``(00601 + 00603 + 00605)`` are sourced from the
    company's Modelo 202 instalment filings, one relation per instalment
    and modalidad; the worked example states only their 10.000 total, so it
    is supplied as the first instalment and the others are 0.
    """
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=_base_inputs(Decimal("0"), cuota_liquida_positiva=Decimal("20000")),
        enum_binding_values={"modelo-200-profile-legal-entity-form": "sl"},
        binding_values={
            "modelo-200-profile-new-entity-flag": Decimal("0"),
            "modelo-200-profile-incn-prior-12-months": Decimal("10000000"),
            "modelo-200-incn-periodo-impositivo-anterior": Decimal("10000000"),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values={
            "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-primero-40-3": Decimal("10000"),
            "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
        },
        date_context={"filing_period": date(_CURRENT_EXERCISE, 12, 31)},
    )

    assert result.values[_M200_CUOTA_EJERCICIO_CASILLA] == Decimal("-20000.00"), (
        "cuota del ejercicio 00599 must equal the AEAT manual worked-example oracle of -20.000 (manual pages 399/401)"
    )
    assert result.values[_M200_CUOTA_DIFERENCIAL_CASILLA] == Decimal("-30000.00"), (
        "cuota diferencial 00611 must equal the AEAT manual worked-example oracle of -30.000 (manual pages 399/401)"
    )


def test_modelo_200_carries_manual_handoff_under_declaration_advisory_predicates() -> None:
    """The M200 2024 revision guards the remaining manual handoffs in the IS result chain.

    The IS determination flows through operator-entered manual casillas at two
    stages where a positive upstream value can silently produce a zero downstream
    one (`no-silent-under-declaration`):

    - ``DP200012:00500`` (resultado contable, after-tax) → ``00501`` (resultado antes de IS)
    - ``00501`` (resultado antes de IS) → ``DP200014:00552`` (base imponible)

    Each remaining manual transition is guarded by an ADVISORY
    ``implies_nonzero`` predicate so a positive accounting profit cannot silently
    grant VERIFICADO_COMPLETO with a zero fiscal base. The earliest guard
    (DP200012:00500→00501) is what catches the
    operator who declares a profit but leaves the fiscal-base starting point at
    zero — a case the 00501→00552 advisory cannot catch because 00501 is *its*
    antecedent. The cuota stage is now formula-owned, so a stale advisory there
    would be a false green signal and must not reappear.
    """
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    predicates = {p.predicate_id: p.expression for p in snapshot.revision.verification_predicates}
    expected = {
        "modelo-200-resultado-antes-impuesto-determinado-cuando-resultado-contable-positivo": (
            'implies_nonzero(["DP200012:00500", "DP200012:00501"])'
        ),
        "modelo-200-base-imponible-determinada-cuando-resultado-positivo": (
            'implies_nonzero(["DP200012:00501", "DP200014:00552"])'
        ),
    }
    for predicate_id, expression in expected.items():
        assert predicates.get(predicate_id) == expression, (
            f"M200 2024 must guard the IS-chain handoff {predicate_id!r} with {expression!r} "
            "(no-silent-under-declaration): a positive upstream value with a zero downstream "
            "one must surface an operator-facing advisory"
        )
    for predicate_id in expected:
        guard = next(p for p in snapshot.revision.verification_predicates if p.predicate_id == predicate_id)
        assert guard.finding_kind == "ADVISORY", (
            f"{predicate_id} must stay non-blocking: a legitimately zero downstream "
            "(losses, full deductions) must not refuse the draft"
        )
    assert "modelo-200-cuota-liquida-determinada-cuando-cuota-integra-positiva" not in predicates


def test_modelo_200_cuota_liquida_is_computed_and_rejects_direct_input() -> None:
    """DP200014B:00592 is formula-owned; direct operator input fails fast."""
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    casillas_by_id = {casilla.id: casilla for casilla in snapshot.revision.casillas}
    assert casillas_by_id[_M200_CUOTA_LIQUIDA_PREVIA_CASILLA].input_kind == InputKind.COMPUTED
    assert casillas_by_id[_M200_CUOTA_LIQUIDA_CASILLA].input_kind == InputKind.COMPUTED

    with pytest.raises(RegistryValidationError, match="computed registry casillas cannot be supplied as inputs"):
        calculate_registry_snapshot(
            snapshot,
            operation=pinned_operation_for_tests(),
            inputs={_M200_CUOTA_LIQUIDA_CASILLA: Decimal("0")},
            enum_binding_values={"modelo-200-profile-legal-entity-form": "sl"},
            binding_values={
                "modelo-200-profile-new-entity-flag": Decimal("0"),
                "modelo-200-profile-incn-prior-12-months": Decimal("10000000"),
                "modelo-200-incn-periodo-impositivo-anterior": Decimal("10000000"),
                "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            },
            relation_values={
                "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
                "modelo-200-pago-fraccionado-primero-40-3": Decimal("0"),
                "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
                "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
                "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
                "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
            },
            date_context={"filing_period": date(_ORACLE_EXERCISE, 12, 31)},
        )


def test_modelo_200_cuota_integra_chain_applies_dispatched_rate_to_post_nivelacion_base() -> None:
    """The cuota íntegra chain applies the entity-type-dispatched rate to the post-nivelación base.

    The Manual práctico de Sociedades 2024 worked example (page 401)
    carries a base imponible después de la reserva de nivelación
    ``01330`` of 1.000.000 at a 25% tipo de gravamen yielding a cuota
    íntegra ``00562`` of 250.000. This exercises three cuota-chain
    formulas — ``01330 = 00552 + 01033 - 01034`` (manual page 361),
    ``00558`` selected from the LIS Art. 29 tipo de gravamen by the
    taxpayer's legal form via the ``modelo-200-tipo-gravamen-por-forma-
    juridica`` dispatch, and ``00562 = 01330 x 00558 / 100`` (manual
    page 362) — against those published figures.

    The ``legal_entity_form`` enum binding is supplied as ``sl`` (a
    sociedad de responsabilidad limitada). A sociedad de capital is
    taxed at the LIS Art. 29 general rate, so the dispatch resolves
    ``00558`` to the registry's ``is.modelo-200.tipo-gravamen-general``
    value (25), which the current edition's casilla 00558 holds as its record
    design's four-digit code "2500" (aeat-dr-200-2025 DP200014 field 31,
    Nota 1); the cuota íntegra then matches the manual oracle.

    The expected outputs are read from the manual table, not recomputed
    by the test author, so the test fails if the registry formula or the
    rate dispatch diverges from the AEAT manual.
    """
    modelo, catalogues = _load_modelo_200()
    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_CURRENT_EXERCISE,
        period="0A",
        grade=RegistryAuthorityGrade.CALCULATION,
    )

    # The base imponible 00552 is now COMPUTED from the base-determination
    # chain, so it is no longer supplied directly. Feeding the resultado
    # contable 00501 = 1.000.000 with zero correcciones, zero reserva de
    # capitalización and zero compensación BIN makes the chain compute
    # 00550 = 1.000.000 and 00552 = 1.000.000, reproducing the manual
    # worked-example base that the post-nivelación and cuota chain consume.
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=_base_inputs(Decimal("1000000")),
        enum_binding_values={"modelo-200-profile-legal-entity-form": "sl"},
        binding_values={
            "modelo-200-profile-new-entity-flag": Decimal("0"),
            "modelo-200-profile-incn-prior-12-months": Decimal("10000000"),
            "modelo-200-incn-periodo-impositivo-anterior": Decimal("10000000"),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values={
            "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-primero-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
        },
        date_context={"filing_period": date(_CURRENT_EXERCISE, 12, 31)},
    )

    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("2500"), (
        "tipo de gravamen 00558 must code the LIS Art. 29 general rate (25) as 2500 for a sociedad limitada"
    )
    assert result.values[_M200_BASE_NIVELACION_CASILLA] == Decimal("1000000.00"), (
        "base imponible después de la reserva de nivelación 01330 must equal "
        "the AEAT manual worked-example figure of 1.000.000 (manual page 401)"
    )
    assert result.values[_M200_CUOTA_INTEGRA_CASILLA] == Decimal("250000.00"), (
        "cuota íntegra 00562 must equal the AEAT manual worked-example figure of 250.000 (manual page 401)"
    )


def _normalized_text(value: str) -> str:
    return (
        unescape(value)
        .replace("\xa0", " ")
        .replace("\u2003", " ")
        .casefold()
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
    )


def test_modelo_200_scenario_renders_its_projection_pages_and_page_21_incn_nif(registry_authority) -> None:
    """The canonical 2025 scenario exports, and page 21's INCN block carries its NIF.

    Six records of the layout consist of projection fields alone and are
    declared required, so a snapshot that resolves no rows refuses the export
    outright.  Rendering the canonical scenario proves all six emit.

    Page 21 is checked byte-exactly because its INCN block is the one family
    whose per-slot ``field`` axis this test protects: ``aeat-dr-200-2025`` sheet
    DP200021 ordinals 35-39 give "No residentes más de un establecimiento
    permanente. NIF de los establecimientos permanentes [1..5]" at positions
    288, 297, 306, 315 and 324, each nine characters, alfanumérico.  One
    supplied row fills slot 1 and leaves slots 2-5 to blancos.

    The writer serves filing-grade snapshots only, and the edition is rendered
    for its own bytes, not for a filing claim, so its grade is lifted in an
    in-memory copy of the authority; the registry's declared grade is untouched.
    """
    edition = revision_covering("200", _CURRENT_EXERCISE)
    (token,) = edition.period_selector.periods_for_year(_CURRENT_EXERCISE)
    period = Period.from_year_and_code(_CURRENT_EXERCISE, str(token))
    scenario = m200_export_scenario(period)
    registry_root = bundled_path("registry", "aeat")
    payload, profile = _render_scenario_payload(
        scenario,
        registry_root=registry_root,
        authority=with_filing_reach(registry_authority, "200", str(edition.id)),
        period=period,
    )

    page_21 = next(record for record in payload.split(b"\r\n") if record.startswith(b"<T20021000>"))
    assert isinstance(profile, Modelo200ProfileFacts)
    expected_nif = profile.projection_rows.incn_establecimiento_permanente[0].nif
    assert expected_nif is not None
    assert page_21[287:296] == expected_nif.encode("ascii")
    assert page_21[296:332] == b" " * 36


class _ScenarioPayloadSink:
    """Keeps the validated payload in memory; no plaintext export touches disk."""

    payload: bytes = b""

    def consume_validated_payload(self, payload: FilingExportValidatedPayload) -> None:
        self.payload = payload.payload


def _render_scenario_payload(scenario, *, registry_root, authority, period) -> tuple[bytes, object]:
    with modelo_fact_scope(registry_root / "modelos" / "200"), validating_governed_facts(authority):
        provider = schema_provider_from_authority(
            authority,
            modelos=("200",),
            filing_year=period.filing_year,
            period=period,
        )
        pinned = pinned_operation_for_tests()
        draft = build_draft(
            operation=pinned,
            modelo="200",
            period=period,
            profile=ModeloOperatorProfile(tax_id=SYNTHETIC_TAX_ID, display_name="Modelo 200 projection pages"),
            inputs=scenario.inputs,
            schema_provider=provider,
        ).model_copy(update={"status": ModeloDraftStatus.APROBADO})
        sink = _ScenarioPayloadSink()
        producer_snapshot = scenario.producer_snapshot(pinned)
        with bundled_indexed_authority().operation() as operation:
            export_draft(
                draft,
                payload_consumer=sink,
                producer_snapshot=producer_snapshot,
                prior_domiciliation_election=scenario.prior_domiciliation_election,
                product_software_identity=scenario.product_software_identity_factory(pinned),
                schema_provider=provider,
                operation=operation,
            )
    return sink.payload, producer_snapshot.model_profile
