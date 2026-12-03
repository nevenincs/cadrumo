"""Detector teeth for the confinement of ``unless_unresolved``.

Formulas keep an unknown input unknown rather than reading it as zero. The one
operator that takes a fallback for an unknown input is admitted only where the
calculation discloses the amount it leaves out: the whole expression of a
formula whose value reads scalar previous-filing carries, which the
previous-filing resolver reports as ``prior_value_not_applied``. Modelo 130
casilla 13 is that case (RIRPF art. 110.3.c; Modelo 130 instructions, casilla
13).

Each case edits a COPY of Modelo 130 in a temporary tree and compiles it
through the mutable loader; the live corpus is never touched and no production
module is patched. The authored formula is proved accepted in the same suite,
so a fixture that stopped refusing its own defect would show.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from cadrumo.core.aggregation import BindingSourceKind

from ..compiler.loader import load_modelo_directory
from ..compiler.validate_formulas import validate_unless_unresolved_operands

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_MODELOS_ROOT = Path(__file__).resolve().parents[3] / "src" / "cadrumo" / "_data" / "registry" / "aeat" / "modelos"
_MODELO = "130"
_FORMULA_ID = "modelo-130-minoracion-rendimientos-netos"
_CARRY = "irpf.previous_year_economic_activity_net_income"
_NOT_A_CARRY = "modelo-130-actividad-economica-ingresos-cumulative"
_EXPRESSION_START = 'expression = { op = "unless_unresolved", args = ['
_EXPRESSION_END = '\n] }\nrounding = "money-2"'


def _copy_modelo(tmp_path: Path) -> Path:
    destination = tmp_path / _MODELO
    shutil.copytree(_MODELOS_ROOT / _MODELO, destination)
    return destination


def _authoring_fragment(tree: Path) -> Path:
    """The one formula fragment that authors box 13, whichever edition declares it."""
    (path,) = (
        candidate
        for candidate in (tree / "revisions").glob("*/formulas/*.toml")
        if f'id = "{_FORMULA_ID}"' in candidate.read_text(encoding="utf-8")
    )
    return path


def _authoring_revision(tree: Path) -> str:
    return _authoring_fragment(tree).parent.parent.name


def _rewrite_expression(tree: Path, new_expression: str) -> None:
    """Replace the box 13 expression in the copied fragment."""
    path = _authoring_fragment(tree)
    text = path.read_text(encoding="utf-8")
    start = text.index(f'id = "{_FORMULA_ID}"')
    begin = text.index(_EXPRESSION_START, start)
    end = text.index(_EXPRESSION_END, begin) + len("\n] }")
    path.write_text(text[:begin] + new_expression + text[end:], encoding="utf-8")


def _failures(tree: Path) -> list[str]:
    revision_id = _authoring_revision(tree)
    revision = load_modelo_directory(tree).revisions[revision_id]
    formula = next(candidate for candidate in revision.formulas if candidate.id == _FORMULA_ID)
    return validate_unless_unresolved_operands(f"{_MODELO}/{revision_id}", formula, revision=revision)


def test_the_bindings_under_test_really_have_the_sources_the_cases_rely_on(tmp_path: Path) -> None:
    """Without this, the refusals below could pass for the wrong reason."""
    tree = _copy_modelo(tmp_path)
    bindings = {
        binding.id: binding for binding in load_modelo_directory(tree).revisions[_authoring_revision(tree)].bindings
    }

    assert bindings[_CARRY].source is BindingSourceKind.PREVIOUS_FILING
    assert bindings[_NOT_A_CARRY].source is not BindingSourceKind.PREVIOUS_FILING


def test_the_authored_box_13_reduction_is_accepted(tmp_path: Path) -> None:
    assert _failures(_copy_modelo(tmp_path)) == []


def test_a_fallback_over_a_figure_that_is_no_previous_filing_carry_is_refused(tmp_path: Path) -> None:
    """No note names an unknown ledger figure as left out, so its omission would be silent."""
    tree = _copy_modelo(tmp_path)
    _rewrite_expression(
        tree,
        f'expression = {{ op = "unless_unresolved", args = [{{ binding = "{_NOT_A_CARRY}" }}, {{ literal = "0" }}] }}',
    )

    (failure,) = _failures(tree)
    assert _NOT_A_CARRY in failure
    assert "prior_value_not_applied" in failure


def test_a_fallback_over_a_box_is_refused(tmp_path: Path) -> None:
    tree = _copy_modelo(tmp_path)
    _rewrite_expression(
        tree,
        f'expression = {{ op = "unless_unresolved", args = [{{ op = "add", args = '
        f'[{{ binding = "{_CARRY}" }}, {{ casilla_id = "12" }}] }}, {{ literal = "0" }}] }}',
    )

    (failure,) = _failures(tree)
    assert "may read only previous-filing carries" in failure


def test_a_fallback_that_is_not_a_literal_is_refused(tmp_path: Path) -> None:
    tree = _copy_modelo(tmp_path)
    _rewrite_expression(
        tree,
        f'expression = {{ op = "unless_unresolved", args = [{{ binding = "{_CARRY}" }}, {{ casilla_id = "12" }}] }}',
    )

    (failure,) = _failures(tree)
    assert "fallback must be a literal" in failure


def test_a_fallback_nested_inside_another_operator_is_refused(tmp_path: Path) -> None:
    """The resolver discloses the omission only for a formula the operator wholly makes up."""
    tree = _copy_modelo(tmp_path)
    _rewrite_expression(
        tree,
        f'expression = {{ op = "add", args = [{{ op = "unless_unresolved", args = '
        f'[{{ binding = "{_CARRY}" }}, {{ literal = "0" }}] }}, {{ literal = "0" }}] }}',
    )

    (failure,) = _failures(tree)
    assert "must be the whole expression" in failure
