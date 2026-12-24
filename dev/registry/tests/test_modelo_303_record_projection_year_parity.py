"""Modelo 303's record-design boxes are derived in every year whose design admits it.

The diseño de registro carries a box layer beside the semantic casillas: boxes [11]
and [13] restate the annual adquisiciones intracomunitarias and domestic inversión
del sujeto pasivo cuotas, and boxes [120] and [122] restate the informational
volúmenes for operations Spain does not tax and for the supplier's side of a
domestic reverse charge. Every supported design prints those four boxes with the
same number, width, type and concept, and none of them has a rate field of its own
whose constraint could change what the box means. So the registry must derive them
in every edition, not leave one edition asking the operator for a figure it already
resolves.

Boxes [03], [06] and [09], the cuotas of the régimen general rate rows, are derived
in every edition as well. The 2022 design leaves their paired `Tipo %` box a free
field and later designs pin it to a constant, but the design adds the three cuotas
into [27] in every edition, and the rows' bases [01], [04] and [07] already come
from the ledger at the row's rate in every edition. A cuota left to the operator
beside a derived base breaks the printed total, so the row's cuota is the cuota
carrier of the same population.

One neighbouring box deliberately does NOT follow that shape, and this module
pins the distinction so a later sweep does not "fix" it:

- Box [18] is the recargo de equivalencia cuota, whose paired `Tipo % [17]` is a free
  wire field in 2022, while LIVA art. 161.3 fixes the super-reduced population's
  recargo. That population remains ledger-bound. The field is an enumeration of
  three tiers in 2023 and the early 2024 design, an
  open note in the late 2024 design and a single constant in 2025. The registry
  follows each design rather than one shape.

The oracle for all of it is the design text in the bundled corpus. The registry side
is the compiled typed authority and the real calculation engine; the mutation proof
runs against an isolated scratch registry and never the tracked tree.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.ledger_iva_bindings import (
    resolve_ledger_iva_aggregation_binding_values,
)
from cadrumo.domain.calculations.registry.schema import ModeloRevision
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    filing_year_envelope,
    operated_revisions,
    revision_covering,
)
from cadrumo.domain.calculations.registry.tests.modelo_303_registry_constants import (
    M303_SUPPORTED_EDITION_IDS,
    m303_record_design_source,
)
from cadrumo.domain.period import calculation_filing_date

from ..compiler.authority import compiled_bundled_authority
from ..compiler.loader import load_registry_tree
from .gate_support import mutate_declaration, scratch_registry_tree

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_domain,
    pytest.mark.usefixtures("governed_fact_scope"),
]

_REVISIONS = M303_SUPPORTED_EDITION_IDS
# The edition covering the support floor leaves the recargo tier free; the edition after it enumerates the tiers.
_FLOOR_REVISION = str(revision_covering("303", filing_year_envelope().floor).id)
_SECOND_REVISION = _REVISIONS[_REVISIONS.index(_FLOOR_REVISION) + 1]
#: A filing coordinate that selects each edition by its annual period: its first exercise and "4T".
_ANNUAL_COORDINATES = [
    (revision.valid_from.year, str(revision.id))
    for revision in operated_revisions("303")
    if str(revision.id) in _REVISIONS and "4T" in revision.period_selector.periods_for_year(revision.valid_from.year)
]

#: The boxes this module requires every edition to derive, and the carrier or
#: binding each one restates.
_DERIVED_BOXES = {
    "03": ("computed", "modelo-303-dr303-03-projection"),
    "06": ("computed", "modelo-303-dr303-06-projection"),
    "09": ("computed", "modelo-303-dr303-09-projection"),
    "11": ("computed", "modelo-303-dr303-11-projection"),
    "13": ("computed", "modelo-303-dr303-13-projection"),
    "122": ("bound", "modelo-303-casilla-122-inversion-sujeto-pasivo-base"),
}
#: The rate-row cuotas and the base box of the same row.
_BASE_BOX_BY_RATE_ROW_CUOTA = {"03": "01", "06": "04", "09": "07"}
#: The wording each derived box keeps in every design. Its printed POSITION moves as
#: later designs insert rows before it, which is a layout fact, not a change of
#: meaning; the width, the type and this wording are what must not move.
_BOX_CONCEPT = {
    "03": "Regimen General - IVA Devengado - Régimen general - Cuota",
    "06": "Regimen General - IVA Devengado - Régimen general - Cuota",
    "09": "Regimen General - IVA Devengado - Régimen general - Cuota",
    "11": "Adquisiciones intracomunitarias de bienes y servicios - Cuota",
    "13": "inversión del sujeto pasivo (excepto. adq. intracom) - Cuota",
    "120": "no sujetas por reglas de localización",
    "122": "sujetas con inversión del sujeto pasivo",
}


def _revision(revision_id: str) -> ModeloRevision:
    return compiled_bundled_authority().modelo("303").revisions[revision_id]


def _design_text(revision_id: str) -> str:
    source = compiled_bundled_authority().catalogues.sources[m303_record_design_source(revision_id)]
    return (bundled_path() / f"{source.corpus_path}.extracted.md").read_text(encoding="utf-8")


def _design_row(revision_id: str, box: str) -> str:
    rows = [line for line in _design_text(revision_id).split("\n") if re.search(rf"\[{box}\]\s*\|", line)]
    assert len(rows) == 1, f"{revision_id}: design prints {len(rows)} rows for [{box}]"
    return rows[0]


def _derived_state(revision: ModeloRevision, box: str) -> tuple[str, str | None]:
    row = next(row for row in revision.casillas if str(row.id) == box)
    return str(row.input_kind), str(row.formula or row.binding) if (
        (row.formula is not None and row.formula) or (row.binding is not None and row.binding)
    ) else None


@pytest.mark.parametrize("box", sorted(_DERIVED_BOXES))
def test_a_derived_box_is_declared_the_same_way_in_every_edition(box: str) -> None:
    expected = _DERIVED_BOXES[box]
    for revision_id in _REVISIONS:
        assert _derived_state(_revision(revision_id), box) == expected, (
            f"edition {revision_id} declares [{box}] as {_derived_state(_revision(revision_id), box)}"
        )


@pytest.mark.parametrize("box", sorted(_DERIVED_BOXES))
def test_every_design_prints_a_derived_box_with_one_unchanging_shape(box: str) -> None:
    """Grounding: the width, type and wording the design gives the box never move."""
    shapes = set()
    for revision_id in _REVISIONS:
        row = _design_row(revision_id, box)
        fields = [cell.strip() for cell in row.split("|")]
        shapes.add((fields[2], fields[3]))
        assert _BOX_CONCEPT[box] in row, f"{revision_id}: [{box}] is printed as {fields[4]!r}"
    assert len(shapes) == 1, f"[{box}] changes width or type across designs: {sorted(shapes)}"


def test_the_rate_row_cuotas_are_derived_wherever_their_row_base_is() -> None:
    """The cuota of a rate row is derived in every edition that derives the row's base."""
    for revision_id in _REVISIONS:
        total_row = _design_row(revision_id, "27")
        for box in _BASE_BOX_BY_RATE_ROW_CUOTA:
            assert f"[{box}]" in total_row, f"{revision_id}: [27] no longer adds [{box}]"
        revision = _revision(revision_id)
        for box, base_box in _BASE_BOX_BY_RATE_ROW_CUOTA.items():
            base_kind, _source = _derived_state(revision, base_box)
            assert base_kind == "computed", f"{revision_id}: [{base_box}] is {base_kind}"
            assert _derived_state(revision, box) == _DERIVED_BOXES[box], (
                f"{revision_id}: [{box}] is {_derived_state(revision, box)} while [{base_box}] is derived"
            )


def _bound_leaves(revision: ModeloRevision, formula_id: str) -> tuple[str, ...]:
    """The input kind of every casilla one formula reads."""
    (formula,) = (formula for formula in revision.formulas if str(formula.id) == formula_id)
    pending = [formula.expression]
    kinds: list[str] = []
    while pending:
        node = pending.pop()
        pending.extend(node.args)
        if node.casilla_id is not None:
            kinds.append(_derived_state(revision, str(node.casilla_id))[0])
    return tuple(kinds)


def test_box_18_follows_design_constraints_and_the_2022_statutory_population() -> None:
    """Free wire syntax does not erase the population defined by LIVA art. 161.3.

    The design's [17] decides [18]: the floor edition's free field keeps the
    statutory super-reducido population on one binding; a design that enumerates
    the 0, 0,5 and 0,62 tiers, or that pins the transitional tier by its Nota 9,
    makes [18] the sum of ledger-bound working figures, one per tier; a design that
    fixes the Tipo at the constant "00000" leaves no recargo cuota to derive.
    """
    enumerated = {
        revision_id for revision_id in _REVISIONS if '"00000", "00050", "00062"' in _design_row(revision_id, "17")
    }
    assert enumerated, "no design enumerates the recargo tiers; the premise of this test is gone"
    for revision_id in _REVISIONS:
        tipo = _design_row(revision_id, "17")
        kind, source = _derived_state(_revision(revision_id), "18")
        if revision_id == _FLOOR_REVISION:
            assert kind == "bound", f"{revision_id}: [18] is {kind} while LIVA art. 161.3 fixes its population"
        elif revision_id in enumerated or "Nota 9" in tipo:
            assert kind == "computed", f"{revision_id}: [18] is {kind} while its design pins the recargo tiers"
            assert source is not None
            leaves = _bound_leaves(_revision(revision_id), source)
            assert leaves, f"{revision_id}: [18] reads no working figure"
            assert set(leaves) == {"bound"}, f"{revision_id}: [18] reads {leaves}, not only ledger-bound figures"
        else:
            assert 'Constante "00000"' in tipo, f"{revision_id}: [17] is printed as {tipo!r}, which no branch reads"
            assert kind == "manual", f"{revision_id}: [18] is {kind} while its design fixes the Tipo at 0"


@pytest.mark.parametrize(("filing_year", "revision_id"), _ANNUAL_COORDINATES)
def test_the_derived_boxes_carry_the_same_value_in_every_year(
    filing_year: int, revision_id: str, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    """One ledger-free input set computes one value for each derived box, every year."""
    authority = compiled_bundled_authority()
    snapshot = authority.snapshot("303", filing_year=filing_year, period="4T")
    assert snapshot.revision.id == revision_id
    declared_bindings = {binding.id for binding in snapshot.revision.bindings}
    binding_values = {
        binding_id: value
        for binding_id, value in {
            "modelo-303-compensacion-pendiente-anteriores": Decimal("0"),
            "modelo-303-autoconsumo-promotor-base": Decimal("0"),
            "modelo-303-profile-state-attribution-ratio": Decimal("100"),
            **resolve_ledger_iva_aggregation_binding_values(snapshot.revision, ()),
        }.items()
        if binding_id in declared_bindings
    }
    inputs: dict[CasillaId, Decimal] = dict(
        resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values)
    )
    calculated = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=binding_values,
        date_context={
            "filing_period": calculation_filing_date(
                Period.from_year_and_code(filing_year, "4T"), authority=governed_fact_scope
            )
        },
    )
    # An empty ledger resolves every derived box to a proven zero, and it must be
    # the same proven zero in each year rather than an absence in one of them.
    for box in sorted(_DERIVED_BOXES):
        assert calculated.values[validated_casilla_id(box)] == Decimal("0"), f"{revision_id}: [{box}]"


def _m303_kinds(root: Path, box: str) -> dict[str, str]:
    modelos, _catalogues = load_registry_tree(root)
    mutated = next(modelo for modelo in modelos if str(modelo.id) == "303")
    return {
        revision_id: str(next(row for row in revision.casillas if str(row.id) == box).input_kind)
        for revision_id, revision in mutated.revisions.items()
    }


def test_dropping_box_11_from_the_baseline_reds_the_gate_in_every_edition(tmp_path: Path) -> None:
    """Authoring it once is what makes the years agree: remove it and they all lose it."""
    scratch_root = scratch_registry_tree(tmp_path, "303")
    mutate_declaration(
        scratch_root / "modelos" / "303",
        revision_id=_FLOOR_REVISION,
        section="casillas",
        member='id = "11"',
        find='formula = "modelo-303-dr303-11-projection", input_kind = "computed"',
        replace='input_kind = "manual"',
    )

    kinds = _m303_kinds(scratch_root, "11")
    assert set(kinds.values()) == {"manual"}, kinds
    assert kinds != {revision_id: "computed" for revision_id in kinds}


def test_reintroducing_the_per_year_override_reds_the_cross_edition_gate(tmp_path: Path) -> None:
    """The removed defect exactly: the baseline leaves the box manual and 2023 patches it."""
    scratch_root = scratch_registry_tree(tmp_path, "303")
    modelo_dir = scratch_root / "modelos" / "303"
    mutate_declaration(
        modelo_dir,
        revision_id=_FLOOR_REVISION,
        section="casillas",
        member='id = "11"',
        find='formula = "modelo-303-dr303-11-projection", input_kind = "computed"',
        replace='input_kind = "manual"',
    )
    manifest = modelo_dir / "revisions" / _SECOND_REVISION / "revision.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + f"\n[[revisions.{_SECOND_REVISION}.casilla_overrides]]\n"
        + f'selector = {{ revision = "{_FLOOR_REVISION}", id = "11" }}\n'
        + 'fields = { formula = "modelo-303-dr303-11-projection", input_kind = "computed" }\n'
        + "removed_fields = []\n",
        encoding="utf-8",
    )

    kinds = _m303_kinds(scratch_root, "11")
    assert kinds[_FLOOR_REVISION] == "manual", kinds
    assert kinds[_SECOND_REVISION] == "computed", kinds
    assert len(set(kinds.values())) > 1, "the mutation did not split the editions"
