"""Tests for the cross-revision drift validator.

Per the AEAT registry design contract, every casilla id has
identical legal responsibilities across overlapping revisions of a
modelo. The registry-scope validator reports drift when two overlapping revisions disagree on any
legally-bound field (label, section, data_type, semantic_role,
legal_refs). Non-overlapping revision windows are separate legal
forms and require an explicit continuity/evolution contract before
year-to-year drift can be treated as a load-time error.
"""

from __future__ import annotations

import json
import re
import warnings
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.governed_fact_scope import CandidateFactAuthority, validating_governed_facts
from cadrumo.domain.calculations.registry.ids import LEGAL_REFS_ADAPTER, LegalRefId
from cadrumo.domain.calculations.registry.modelo_localization import (
    ModeloLocalizationFieldKind,
    casilla_occurrence_locale_key,
)
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_references import PeriodSelector
from cadrumo.domain.calculations.registry.schema_surfaces import CasillaConstraints, CasillaDefinition
from cadrumo.domain.calculations.registry.tests.authored_editions import authored_revisions, filing_year_envelope

from ..compiler.authority import bundled_validation_verdicts
from ..compiler.loader import load_modelo_directory
from ..compiler.registry_scope import validate_registry_scope
from ..compiler.validate_cross_revision import (
    cross_revision_casilla_consistency_failures,
    declared_cross_revision_continuity_semantic_linkage_failures,
)
from ..compiler.validator import RegistryValidator
from ..conformance.registry_schema_support import committed_registry_tree
from .profile_schema_support import committed_supported_filing_years, load_user_profile_schema
from .synthetic_locale_fixtures import (
    synthetic_locale_scope,
    synthetic_locale_state,
    write_test_label,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


__all__ = ["synthetic_locale_scope"]

_Y = filing_year_envelope().horizon
_REV_Z, _REV_A, _REV_B, _REV_C = (str(_Y - 5), str(_Y - 2), str(_Y - 1), str(_Y))

# The committed modelo 100 editions, oldest first: the continuity tables below are
# keyed by position in that order.
_M100_A, _M100_B, _M100_C, _M100_D, _M100_E, _M100_F, *_ = (str(revision.id) for revision in authored_revisions("100"))


def _casilla(
    *,
    cid: str = "0001",
    label: str = "Test casilla",
    section: tuple[str, ...] = ("test",),
    data_type: str = "money",
    semantic_role: str | None = None,
    legal_refs: tuple[LegalRefId, ...] = ("ley-58-2003:art-29",),
    continuidad_id: str | None = None,
) -> CasillaDefinition:
    # Continuity is a legal identity assertion. Synthetic fixtures that are not
    # specifically testing a missing semantic role should therefore model the
    # ordinary role-derived spelling as the production corpus does.
    resolved_semantic_role = semantic_role
    if resolved_semantic_role is None and continuidad_id is not None:
        resolved_semantic_role = continuidad_id.replace("-", "_")
    payload = {
        "id": cid,
        "number": cid,
        "localization_keys": (write_test_label(label),),
        "section": section,
        "data_type": data_type,
        "semantic_role": resolved_semantic_role,
        "legal_refs": legal_refs,
        "source_refs": ("aeat-manual",),
    }
    if continuidad_id is not None:
        payload["continuidad_id"] = continuidad_id
    return CasillaDefinition.model_validate(payload)


def _casilla_with_changed_field(
    *,
    field: str,
    value: str | tuple[str, ...],
    section: tuple[str, ...] = ("test",),
    data_type: str = "money",
) -> CasillaDefinition:
    if field == "label":
        if not isinstance(value, str):
            raise TypeError("label changes must be strings")
        return _casilla(cid="0700", continuidad_id="base", section=section, data_type=data_type, label=value)
    if field == "data_type":
        if not isinstance(value, str):
            raise TypeError("data_type changes must be strings")
        return _casilla(cid="0700", continuidad_id="base", section=section, data_type=value)
    if field == "semantic_role":
        if not isinstance(value, str):
            raise TypeError("semantic_role changes must be strings")
        return _casilla(cid="0700", continuidad_id="base", section=section, data_type=data_type, semantic_role=value)
    if field == "section":
        if isinstance(value, str):
            raise TypeError("section changes must be tuples")
        return _casilla(cid="0700", continuidad_id="base", section=value, data_type=data_type)
    if field == "legal_refs":
        if isinstance(value, str):
            raise TypeError("legal_refs changes must be tuples")
        return _casilla(
            cid="0700",
            continuidad_id="base",
            section=section,
            data_type=data_type,
            legal_refs=LEGAL_REFS_ADAPTER.validate_python(value),
        )
    raise ValueError(f"unsupported synthetic casilla field: {field}")


def _modelo(
    modelo_id: str,
    revs: dict[str, list[CasillaDefinition]],
    selectors: dict[str, PeriodSelector] | None = None,
    evolutions: dict[str, tuple[dict[str, object], ...]] | None = None,
    continuidad_validation: dict[str, str] | None = None,
) -> ModeloDefinition:
    revision_payloads: dict[str, ModeloRevision] = {}
    default_selector = PeriodSelector(year_from=_Y - 1, periods=("0A",))
    for revision_id, casillas in revs.items():
        revision_year = int(revision_id[:4]) if revision_id[:4].isdigit() else _Y - 1
        revision_payloads[revision_id] = ModeloRevision.model_validate(
            {
                "id": revision_id,
                "localization_key": f"test.schema.revision.{revision_id}.label",
                "valid_from": date(revision_year, 1, 1),
                "period_selector": selectors[revision_id] if selectors is not None else default_selector,
                "legal_refs": ("ley-58-2003:art-29",),
                "source_refs": ("aeat-manual",),
                "casillas": tuple(casillas),
                "continuidad_validation": (
                    "advisory"
                    if continuidad_validation is None
                    else continuidad_validation.get(revision_id, "advisory")
                ),
                "casilla_continuidad_evolutions": () if evolutions is None else evolutions.get(revision_id, ()),
            },
        )
    return ModeloDefinition.model_validate(
        {
            "id": modelo_id,
            "title_localization_key": f"test.schema.modelo.{modelo_id}.title",
            "official_name_localization_key": f"test.schema.modelo.{modelo_id}.official_name",
            "tax_domain": "iva",
            "cadence": "annual",
            "jurisdiction": "ES-AEAT",
            "legal_refs": ("ley-58-2003:art-29",),
            "source_refs": ("aeat-manual",),
            "revisions": revision_payloads,
        },
    )


def _annual_revision_selectors() -> dict[str, PeriodSelector]:
    return {
        _REV_B: PeriodSelector(years=(_Y - 1,), periods=("0A",)),
        _REV_C: PeriodSelector(years=(_Y,), periods=("0A",)),
    }


def _annual_modelo(
    left: CasillaDefinition,
    right: CasillaDefinition,
    *,
    evolutions: dict[str, tuple[dict[str, object], ...]] | None = None,
    continuidad_validation: dict[str, str] | None = None,
) -> ModeloDefinition:
    return _modelo(
        "100",
        {_REV_B: [left], _REV_C: [right]},
        selectors=_annual_revision_selectors(),
        evolutions=evolutions,
        continuidad_validation=continuidad_validation,
    )


def _three_year_modelo(
    first: list[CasillaDefinition],
    second: list[CasillaDefinition],
    third: list[CasillaDefinition],
    *,
    evolutions: dict[str, tuple[dict[str, object], ...]] | None = None,
    continuidad_validation: dict[str, str] | None = None,
    shared_window: bool = False,
) -> ModeloDefinition:
    """Build a 2023/2024/2025 modelo, the narrowest shape a chain gap needs.

    ``shared_window`` gives every revision the same period selector, modelling
    variant schemas of one period (the M369 shape) rather than a temporal
    sequence.
    """
    selector = PeriodSelector(years=(_Y - 2, _Y - 1, _Y), periods=("0A",))
    selectors = (
        {_REV_A: selector, _REV_B: selector, _REV_C: selector}
        if shared_window
        else {year: PeriodSelector(years=(int(year),), periods=("0A",)) for year in (_REV_A, _REV_B, _REV_C)}
    )
    return _modelo(
        "100",
        {_REV_A: first, _REV_B: second, _REV_C: third},
        selectors=selectors,
        evolutions=evolutions,
        continuidad_validation=continuidad_validation,
    )


def _continuity_evolution(
    *,
    evolution_kind: str = "label_evolved",
    continuidad_id: str = "base",
    evolution_id: str | None = None,
) -> dict[str, object]:
    return {
        "id": evolution_id or f"{continuidad_id}-{evolution_kind}-2025",
        "continuidad_id": continuidad_id,
        "from_revision": _REV_B,
        "to_revision": _REV_C,
        "evolution_kind": evolution_kind,
        "legal_refs": ("ley-58-2003:art-29",),
        "source_refs": ("aeat-manual",),
    }


def _evolutions(*payloads: dict[str, object]) -> dict[str, tuple[dict[str, object], ...]]:
    return {_REV_C: payloads}


@pytest.fixture(scope="module")
def committed_registry() -> Iterator[tuple[tuple[ModeloDefinition, ...], RegistryCatalogues]]:
    corpus = committed_registry_tree()
    with validating_governed_facts(CandidateFactAuthority(corpus[1].facts, committed_supported_filing_years())):
        yield corpus


@pytest.fixture(scope="module")
def committed_m100(committed_registry: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues]) -> ModeloDefinition:
    modelos, _catalogues = committed_registry
    return next(modelo for modelo in modelos if modelo.id == "100")


def _evolution_pairs(modelo: ModeloDefinition, continuidad_id: str) -> dict[tuple[str, str], str]:
    return {
        (evolution.from_revision, evolution.to_revision): evolution.evolution_kind
        for revision in modelo.revisions.values()
        for evolution in revision.casilla_continuidad_evolutions
        if evolution.continuidad_id == continuidad_id
    }


def _cross_revision_casilla_consistency_failures(modelos: list[ModeloDefinition]) -> tuple[str, ...]:
    return cross_revision_casilla_consistency_failures(modelos)


def _write_continuity_revision(directory: Path, revision: str, text: str, *, encoding: str) -> None:
    target = directory / revision
    target.mkdir()
    blocks = re.split(r"(?=\[\[revisions\.)", text)
    (target / "revision.toml").write_text(blocks[0], encoding=encoding)
    for family in ("casillas", "casilla_continuidad_evolutions"):
        content = "".join(block for block in blocks[1:] if block.startswith(f'[[revisions."{revision}".{family}]]'))
        if content:
            (target / family).mkdir()
            (target / family / "0001-declarations.toml").write_text(content, encoding=encoding)


def _write_continuity_modelo_directory(
    tmp_path: Path,
    *,
    strict: bool,
    include_evolution: bool,
) -> Path:
    target = tmp_path / "999"
    revisions_dir = target / "revisions"
    revisions_dir.mkdir(parents=True)
    (target / "manifest.toml").write_text(
        """
[modelo]
id = "999"
tax_domain = "iva"
cadence = "annual"
jurisdiction = "ES-AEAT"
legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]
""".lstrip(),
        encoding="utf-8",
    )
    _write_continuity_revision(
        revisions_dir,
        _REV_B,
        f"""
[revisions."{_REV_B}"]
valid_from = {_Y - 1}-01-01
period_selector = {{ years = [{_Y - 1}], periods = ["0A"] }}
legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]

[[revisions."{_REV_B}".casillas]]
id = "0700"
number = "700"
section = ["test"]
data_type = "money"
continuidad_id = "base"
semantic_role = "base"
legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]
""".lstrip(),
        encoding="utf-8",
    )
    strict_line = 'continuidad_validation = "strict"\n' if strict else ""
    evolution_block = (
        f"""

[[revisions."{_REV_C}".casilla_continuidad_evolutions]]
id = "base-label-2025"
continuidad_id = "base"
from_revision = "{_REV_B}"
to_revision = "{_REV_C}"
evolution_kind = "label_evolved"
legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]
""".rstrip()
        if include_evolution
        else ""
    )
    _write_continuity_revision(
        revisions_dir,
        _REV_C,
        f"""
[revisions."{_REV_C}"]
valid_from = {_Y}-01-01
period_selector = {{ years = [{_Y}], periods = ["0A"] }}
{strict_line}legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]

[[revisions."{_REV_C}".casillas]]
id = "0700"
number = "700"
section = ["test"]
data_type = "money"
continuidad_id = "base"
semantic_role = "base"
legal_refs = ["ley-58-2003:art-29"]
source_refs = ["aeat-manual"]
{evolution_block}
""".lstrip(),
        encoding="utf-8",
    )
    write_test_label("Old")
    write_test_label("New")
    for revision_id, label in ((_REV_B, "Old"), (_REV_C, "New")):
        key = casilla_occurrence_locale_key("999", revision_id, "0700", ModeloLocalizationFieldKind.LABEL)
        if synthetic_locale_state.root is not None:
            with (synthetic_locale_state.root / "es.yml").open("a", encoding="utf-8") as handle:
                handle.write(f"{json.dumps(key)}: {json.dumps(label)}\n")
    return target


class TestCrossRevisionConsistency:
    def test_identical_casilla_across_revisions_passes(self) -> None:
        a = _casilla(cid="0700", label="Test", data_type="money")
        b = _casilla(cid="0700", label="Test", data_type="money")
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        assert _cross_revision_casilla_consistency_failures([m]) == ()

    def test_label_drift_caught(self) -> None:
        a = _casilla(cid="0700", label="Original")
        b = _casilla(cid="0700", label="Different")
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert len(failures) == 1
        assert "label" in failures[0]
        assert "0700" in failures[0]

    def test_data_type_drift_caught(self) -> None:
        a = _casilla(cid="0700", data_type="money")
        b = _casilla(cid="0700", data_type="decimal")
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert any("data_type" in f for f in failures)

    def test_section_drift_caught(self) -> None:
        a = _casilla(cid="0700", section=("a", "b"))
        b = _casilla(cid="0700", section=("a", "c"))
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert any("section" in f for f in failures)

    def test_semantic_role_drift_caught(self) -> None:
        a = _casilla(cid="0700", semantic_role="taxpayer_nif")
        b = _casilla(cid="0700", semantic_role="payee_nif")
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert any("semantic_role" in f for f in failures)

    def test_legal_refs_drift_caught(self) -> None:
        a = _casilla(cid="0700", legal_refs=("ley-58-2003:art-29",))
        b = _casilla(cid="0700", legal_refs=("ley-58-2003:art-30",))
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert any("legal_refs" in f for f in failures)

    def test_single_revision_casilla_passes(self) -> None:
        a = _casilla(cid="0700")
        m = _modelo("100", {_REV_C: [a]})
        assert _cross_revision_casilla_consistency_failures([m]) == ()

    def test_three_revisions_one_diverges(self) -> None:
        a = _casilla(cid="0700", label="Same")
        b = _casilla(cid="0700", label="Same")
        c = _casilla(cid="0700", label="Different")
        m = _modelo("100", {_REV_A: [a], _REV_B: [b], _REV_C: [c]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert len(failures) == 2
        assert all(_REV_C in failure for failure in failures)

    def test_two_modelos_independent(self) -> None:
        m100 = _modelo("100", {_REV_B: [_casilla(cid="0700", label="A")], _REV_C: [_casilla(cid="0700", label="A")]})
        m180 = _modelo("180", {_REV_Z: [_casilla(cid="0700", label="X")], _REV_C: [_casilla(cid="0700", label="X")]})
        assert _cross_revision_casilla_consistency_failures([m100, m180]) == ()

    def test_canonical_revision_appears_in_failure_message(self) -> None:
        a = _casilla(cid="0700", label="Old")
        b = _casilla(cid="0700", label="New")
        m = _modelo("100", {_REV_B: [a], _REV_C: [b]})
        failures = _cross_revision_casilla_consistency_failures([m])
        assert len(failures) == 1
        assert _REV_B in failures[0]
        assert _REV_C in failures[0]

    def test_overlapping_period_selectors_still_catch_drift(self) -> None:
        a = _casilla(cid="0700", label="Old")
        b = _casilla(cid="0700", label="New")
        selector = PeriodSelector(year_from=_Y - 1, periods=("0A",))
        m = _modelo(
            "100",
            {f"{_REV_B}-a": [a], f"{_REV_B}-b": [b]},
            selectors={f"{_REV_B}-a": selector, f"{_REV_B}-b": selector},
        )

        failures = _cross_revision_casilla_consistency_failures([m])

        assert len(failures) == 1
        assert "label" in failures[0]

    def test_non_overlapping_period_selectors_are_not_cross_revision_drift(self) -> None:
        a = _casilla(cid="0700", label="Old")
        b = _casilla(cid="0700", label="New")
        m = _annual_modelo(a, b)

        assert _cross_revision_casilla_consistency_failures([m]) == ()

    def test_advisory_continuity_validation_does_not_fail_non_overlapping_drift(self) -> None:
        a = _casilla(cid="0700", label="Old")
        b = _casilla(cid="0700", label="New")
        m = _annual_modelo(a, b)

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_validation_fails_uncovered_non_overlapping_drift(self) -> None:
        a = _casilla(cid="0700", label="Old", continuidad_id="base")
        b = _casilla(cid="0700", label="New", continuidad_id="base")
        m = _annual_modelo(a, b, continuidad_validation={_REV_C: "strict"})

        failures = validate_registry_scope([m])

        assert len(failures) == 1
        assert "strict continuity drift" in failures[0]
        assert "label" in failures[0]
        assert "0700" in failures[0]

    def test_strict_continuity_validation_ignores_unannotated_advisory_surface(self) -> None:
        a = _casilla(cid="0700", label="Old")
        b = _casilla(cid="0700", label="New")
        m = _annual_modelo(a, b, continuidad_validation={_REV_C: "strict"})

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_chain_start_does_not_claim_an_unannotated_prior_row(self) -> None:
        prior = _casilla(cid="0700", label="Earlier use")
        chain_start = _casilla(cid="0700", label="Current concept", continuidad_id="current-concept")
        modelo = _annual_modelo(prior, chain_start, continuidad_validation={_REV_C: "strict"})

        assert validate_registry_scope([modelo]) == ()

    def test_retired_chain_does_not_claim_an_unannotated_reuse_of_its_numeric_id(self) -> None:
        retired = _casilla(cid="0700", label="Retired concept", continuidad_id="retired-concept")
        replacement = _casilla(cid="0700", label="Replacement concept")
        modelo = _annual_modelo(
            retired,
            replacement,
            evolutions=_evolutions(
                _continuity_evolution(
                    continuidad_id="retired-concept",
                    evolution_kind="retired",
                ),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([modelo]) == ()

    def test_strict_continuity_validation_accepts_covered_non_overlapping_drift(self) -> None:
        a = _casilla(cid="0700", label="Old", continuidad_id="base")
        b = _casilla(cid="0700", label="New", continuidad_id="base")
        m = _annual_modelo(
            a,
            b,
            evolutions=_evolutions(_continuity_evolution(evolution_id="base-label-2025")),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([m]) == ()

    def test_section_evolution_accepts_presentation_move_transitively(self) -> None:
        prior = _casilla(cid="0700", continuidad_id="base", section=("old",))
        predecessor = _casilla(cid="0700", continuidad_id="base", section=("old",))
        successor = _casilla(cid="0700", continuidad_id="base", section=("new",))
        modelo = _three_year_modelo(
            [prior],
            [predecessor],
            [successor],
            evolutions=_evolutions(_continuity_evolution(evolution_kind="section_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([modelo]) == ()
        ungrounded = _three_year_modelo([prior], [predecessor], [successor], continuidad_validation={_REV_C: "strict"})
        assert any("section" in failure for failure in validate_registry_scope([ungrounded]))

    def test_section_evolution_composes_with_disjoint_label_attestation(self) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", section=("old",), label="Old")
        successor = _casilla(cid="0700", continuidad_id="base", section=("new",), label="New")
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(
                _continuity_evolution(evolution_kind="section_evolved"),
                _continuity_evolution(evolution_kind="label_evolved"),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([modelo]) == ()

    def test_section_evolution_rejects_overlapping_repurpose_attestation(self) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", section=("old",))
        successor = _casilla(cid="0700", continuidad_id="base", section=("new",))
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(
                _continuity_evolution(evolution_kind="section_evolved"),
                _continuity_evolution(evolution_kind="repurposed"),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        assert any("continuity evolution duplicate" in failure for failure in validate_registry_scope([modelo]))

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("label", "A different label"),
            ("data_type", "text"),
            ("semantic_role", "different_role"),
            ("legal_refs", ("ley-58-2003:art-30",)),
        ],
    )
    def test_section_evolution_does_not_cover_other_changes(
        self,
        field: str,
        value: str | tuple[str, ...],
    ) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", section=("old",))
        successor = _casilla_with_changed_field(field=field, value=value, section=("new",))
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="section_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )

        assert any(field in failure for failure in validate_registry_scope([modelo]))

    def test_representation_evolution_covers_only_data_type(self) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", data_type="text")
        successor = _casilla(cid="0700", continuidad_id="base", data_type="decimal")
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="representation_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )
        assert validate_registry_scope([modelo]) == ()

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("label", "Changed concept"),
            ("section", ("new",)),
            ("semantic_role", "different_role"),
            ("legal_refs", ("ley-58-2003:art-30",)),
        ],
    )
    def test_representation_evolution_refuses_unrelated_axes(
        self,
        field: str,
        value: str | tuple[str, ...],
    ) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", data_type="money")
        successor = _casilla_with_changed_field(field=field, value=value, data_type="text")
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="representation_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )
        assert any(field in failure for failure in validate_registry_scope([modelo]))

    def test_representation_evolution_does_not_waive_coapplying_role_type_conflict(self) -> None:
        predecessor = _casilla(cid="0700", continuidad_id="base", data_type="text")
        successor = _casilla(cid="0700", continuidad_id="base", data_type="decimal")
        conflicting = _casilla(cid="0800", semantic_role="base", data_type="text")
        modelo = _annual_modelo(
            predecessor,
            successor,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="representation_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )
        revision = modelo.revisions[_REV_C].model_copy(update={"casillas": (successor, conflicting)})
        modelo = modelo.model_copy(update={"revisions": {**modelo.revisions, _REV_C: revision}})

        assert any("role canonical" in failure for failure in validate_registry_scope([modelo]))

    def test_strict_continuity_accepts_nonadjacent_change_proved_by_adjacent_evolution(self) -> None:
        prior = _casilla(cid="0700", continuidad_id="base")
        predecessor = _casilla(cid="0700", continuidad_id="base")
        successor = _casilla(
            cid="0700",
            continuidad_id="base",
            legal_refs=("ley-58-2003:art-30",),
        )
        modelo = _three_year_modelo(
            [prior],
            [predecessor],
            [successor],
            evolutions=_evolutions(_continuity_evolution(evolution_kind="legal_refs_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([modelo]) == ()

    def test_strict_continuity_keeps_uncovered_intermediate_change_visible(self) -> None:
        prior = _casilla(
            cid="0700",
            continuidad_id="base",
            legal_refs=("ley-58-2003:art-28",),
        )
        predecessor = _casilla(cid="0700", continuidad_id="base")
        successor = _casilla(
            cid="0700",
            continuidad_id="base",
            legal_refs=("ley-58-2003:art-30",),
        )
        modelo = _three_year_modelo(
            [prior],
            [predecessor],
            [successor],
            evolutions=_evolutions(_continuity_evolution(evolution_kind="legal_refs_evolved")),
            continuidad_validation={_REV_C: "strict"},
        )

        failures = validate_registry_scope([modelo])

        assert len(failures) == 1
        assert "strict continuity drift" in failures[0]
        assert _REV_A in failures[0]
        assert _REV_C in failures[0]

    def test_strict_continuity_validation_accepts_repurposed_decision(self) -> None:
        a = _casilla(
            cid="0700",
            label="Old base",
            section=("old",),
            data_type="money",
            semantic_role="total_tax_due",
            legal_refs=("ley-58-2003:art-29",),
            continuidad_id="base",
        )
        b = _casilla(
            cid="0700",
            label="New base",
            section=("new",),
            data_type="decimal",
            semantic_role="prior_period_tax_due",
            legal_refs=("ley-58-2003:art-30",),
            continuidad_id="base",
        )
        m = _annual_modelo(
            a,
            b,
            evolutions=_evolutions(
                _continuity_evolution(evolution_kind="repurposed", evolution_id="base-repurposed-2025"),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_validation_requires_retired_decision_for_missing_surface(self) -> None:
        a = _casilla(cid="0700", label="Old base", continuidad_id="base")
        b = _casilla(cid="0900", label="Unrelated")
        m = _annual_modelo(a, b, continuidad_validation={_REV_C: "strict"})

        failures = validate_registry_scope([m])

        assert len(failures) == 1
        assert "strict continuity retirement missing" in failures[0]
        assert "base" in failures[0]
        assert _REV_B in failures[0]
        assert _REV_C in failures[0]

    def test_strict_continuity_validation_accepts_retired_decision_for_missing_surface(self) -> None:
        a = _casilla(cid="0700", label="Old base", continuidad_id="base")
        b = _casilla(cid="0900", label="Unrelated")
        m = _annual_modelo(
            a,
            b,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="retired", evolution_id="base-retired-2025")),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_validation_rejects_unmatched_evolution_continuity_id(self) -> None:
        a = _casilla(cid="0700", label="Base", continuidad_id="base")
        b = _casilla(cid="0700", label="Base", continuidad_id="base")
        m = _annual_modelo(
            a,
            b,
            evolutions=_evolutions(
                _continuity_evolution(continuidad_id="missing", evolution_id="missing-label-2025"),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        failures = validate_registry_scope([m])

        assert len(failures) == 1
        assert "strict continuity evolution mismatch" in failures[0]
        assert "missing" in failures[0]
        assert "no matching casilla continuity id" in failures[0]

    def test_advisory_continuity_evolution_requires_a_target_surface(self) -> None:
        source = _casilla(cid="0700", label="Base", continuidad_id="base")
        target = _casilla(cid="0900", label="Unrelated")
        modelo = _annual_modelo(
            source,
            target,
            evolutions=_evolutions(_continuity_evolution(evolution_id="base-label-2025")),
        )

        failures = validate_registry_scope([modelo])

        assert len(failures) == 1
        assert "non-retired evolution has no target" in failures[0]

    def test_continuity_evolution_rejects_duplicate_boundary_declarations(self) -> None:
        source = _casilla(cid="0700", label="Base", continuidad_id="base")
        target = _casilla(cid="0700", label="Base", continuidad_id="base")
        modelo = _annual_modelo(
            source,
            target,
            evolutions=_evolutions(
                _continuity_evolution(evolution_id="base-label-2025"),
                _continuity_evolution(evolution_id="base-label-repeat-2025"),
            ),
        )

        failures = validate_registry_scope([modelo])

        assert len(failures) == 1
        assert "continuity evolution duplicate" in failures[0]

    def test_repurposed_evolution_covers_a_versioned_width_boundary(self) -> None:
        source = _casilla(
            cid="0700",
            semantic_role="historic_cnae",
            continuidad_id="prorrata-cnae",
        ).model_copy(
            update={
                "constraints": CasillaConstraints(
                    min_length=3,
                    max_length=3,
                    legal_refs=("ley-58-2003:art-29",),
                    source_refs=("aeat-manual",),
                ),
            },
        )
        target = _casilla(
            cid="0700",
            semantic_role="cnae_2026_four_digit",
            continuidad_id="prorrata-cnae",
        ).model_copy(
            update={
                "constraints": CasillaConstraints(
                    min_length=4,
                    max_length=4,
                    legal_refs=("ley-58-2003:art-29",),
                    source_refs=("aeat-manual",),
                ),
            },
        )
        modelo = _annual_modelo(
            source,
            target,
            evolutions=_evolutions(
                _continuity_evolution(evolution_kind="repurposed", continuidad_id="prorrata-cnae"),
            ),
            continuidad_validation={_REV_C: "strict"},
        )

        assert validate_registry_scope([modelo]) == ()

    def test_continuity_semantic_linkage_requires_role_derived_id_when_role_is_unique(self) -> None:
        source = _casilla(
            cid="0700",
            semantic_role="total_tax_due",
            continuidad_id="unrelated-continuity-id",
        )
        target = _casilla(
            cid="0700",
            semantic_role="total_tax_due",
            continuidad_id="unrelated-continuity-id",
        )

        failures = validate_registry_scope([_annual_modelo(source, target)])

        assert len(failures) == 1
        assert "semantic linkage mismatch" in failures[0]
        assert "total-tax-due" in failures[0]

    def test_continuity_semantic_linkage_requires_roles_across_a_revision_boundary(self) -> None:
        source = _casilla(cid="0700", continuidad_id="total-tax-due").model_copy(
            update={"semantic_role": None},
        )
        target = _casilla(
            cid="0700",
            semantic_role="total_tax_due",
            continuidad_id="total-tax-due",
        )

        failures = validate_registry_scope([_annual_modelo(source, target)])

        assert len(failures) == 1
        assert "semantic linkage missing" in failures[0]
        assert _REV_B in failures[0]

    def test_strict_continuity_validation_rejects_retired_decision_when_target_surface_remains(
        self,
    ) -> None:
        a = _casilla(cid="0700", label="Base", continuidad_id="base")
        b = _casilla(cid="0700", label="Base", continuidad_id="base")
        m = _annual_modelo(
            a,
            b,
            evolutions=_evolutions(_continuity_evolution(evolution_kind="retired", evolution_id="base-retired-2025")),
            continuidad_validation={_REV_C: "strict"},
        )

        failures = validate_registry_scope([m])

        assert len(failures) == 1
        assert "strict continuity evolution mismatch" in failures[0]
        assert "target revision still declares" in failures[0]

    def test_strict_continuity_validation_rejects_chain_that_resumes_after_a_gap(self) -> None:
        present = _casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")
        absent = _casilla(cid="0900", label="Unrelated")
        m = _three_year_modelo(
            [present],
            [absent],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            evolutions={
                _REV_B: (
                    {
                        "id": "la-rioja-otras-retired-2024",
                        "continuidad_id": "la-rioja-otras",
                        "from_revision": _REV_A,
                        "to_revision": _REV_B,
                        "evolution_kind": "retired",
                        "legal_refs": ("ley-58-2003:art-29",),
                        "source_refs": ("aeat-manual",),
                    },
                ),
            },
            continuidad_validation={_REV_A: "strict", _REV_B: "strict", _REV_C: "strict"},
        )

        failures = validate_registry_scope([m])

        assert len(failures) == 1
        assert "strict continuity chain is not contiguous" in failures[0]
        assert "la-rioja-otras" in failures[0]
        assert _REV_B in failures[0]
        assert "new grounded continuidad_id" in failures[0]

    def test_strict_continuity_validation_rejects_gapped_chain_without_any_retirement_record(self) -> None:
        """A gap declared only by absence is caught even where no retirement fires.

        The disappearance boundary here is advisory-to-advisory, so the
        retirement gate stays silent; contiguity is what makes the resumption
        visible.
        """
        chained = _casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")
        m = _three_year_modelo(
            [chained],
            [_casilla(cid="0900", label="Unrelated")],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            continuidad_validation={_REV_C: "strict"},
        )

        failures = validate_registry_scope([m])

        assert [failure for failure in failures if "strict continuity retirement missing" in failure] == []
        assert len(failures) == 1
        assert "strict continuity chain is not contiguous" in failures[0]

    def test_strict_continuity_validation_accepts_a_contiguous_chain(self) -> None:
        m = _three_year_modelo(
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            continuidad_validation={_REV_A: "strict", _REV_B: "strict", _REV_C: "strict"},
        )

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_validation_accepts_two_chains_across_the_gap(self) -> None:
        """The declared resolution: the resumed concept takes a new chain id."""
        m = _three_year_modelo(
            [
                _casilla(
                    cid="1082",
                    label="Otras deducciones",
                    semantic_role="la_rioja_otras",
                    continuidad_id="la-rioja-otras-2023",
                ),
            ],
            [_casilla(cid="0900", label="Unrelated")],
            [
                _casilla(
                    cid="1082",
                    label="Otras deducciones",
                    semantic_role="la_rioja_otras",
                    continuidad_id="la-rioja-otras-2025",
                ),
            ],
            evolutions={
                _REV_B: (
                    {
                        "id": "la-rioja-otras-2023-retired-2024",
                        "continuidad_id": "la-rioja-otras-2023",
                        "from_revision": _REV_A,
                        "to_revision": _REV_B,
                        "evolution_kind": "retired",
                        "legal_refs": ("ley-58-2003:art-29",),
                        "source_refs": ("aeat-manual",),
                    },
                ),
            },
            continuidad_validation={_REV_A: "strict", _REV_B: "strict", _REV_C: "strict"},
        )

        assert validate_registry_scope([m]) == ()

    def test_strict_continuity_contiguity_ignores_variant_revisions_sharing_a_window(self) -> None:
        """Variant schemas of one period are alternatives, not a temporal gap."""
        m = _three_year_modelo(
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            [_casilla(cid="0900", label="Unrelated")],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            continuidad_validation={_REV_A: "strict", _REV_B: "strict", _REV_C: "strict"},
            shared_window=True,
        )

        assert [failure for failure in validate_registry_scope([m]) if "not contiguous" in failure] == []

    def test_strict_continuity_contiguity_stays_silent_on_a_fully_advisory_span(self) -> None:
        m = _three_year_modelo(
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
            [_casilla(cid="0900", label="Unrelated")],
            [_casilla(cid="1082", label="Otras deducciones", continuidad_id="la-rioja-otras")],
        )

        assert validate_registry_scope([m]) == ()

    def test_directory_loaded_advisory_continuity_modelo_passes_registry_scope(self, tmp_path: Path) -> None:
        """A directory-loaded advisory-continuity modelo carrying evolution passes scope validation.

        Covers the loader-plus-scope path for the non-strict continuity case,
        the strict counterpart of the sibling test below.
        """
        modelo = load_modelo_directory(
            _write_continuity_modelo_directory(tmp_path, strict=False, include_evolution=True),
        )

        assert validate_registry_scope([modelo]) == ()

    def test_directory_loaded_strict_continuity_hard_fails_uncovered_drift(self, tmp_path: Path) -> None:
        modelo = load_modelo_directory(
            _write_continuity_modelo_directory(tmp_path, strict=True, include_evolution=False),
        )

        failures = validate_registry_scope([modelo])

        assert len(failures) == 1
        assert "strict continuity drift" in failures[0]
        assert "0700" in failures[0]
        assert "label" in failures[0]


def test_committed_corpus_continuity_semantic_linkage_is_complete(
    committed_registry: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues],
) -> None:
    modelos, _catalogues = committed_registry

    assert declared_cross_revision_continuity_semantic_linkage_failures(modelos) == ()


def test_committed_m100_continuity_surface_for_0582_is_loaded(committed_m100: ModeloDefinition) -> None:
    for revision_id in (_M100_C, _M100_D, _M100_E, _M100_F):
        revision = committed_m100.revisions[revision_id]
        casilla = next(item for item in revision.casillas if item.id == "0582")
        assert revision.continuidad_validation == "strict"
        assert casilla.continuidad_id == "irpf-intereses-demora-regularizacion-estatal"

    assert (
        tuple(
            evolution
            for evolution in committed_m100.revisions[_M100_C].casilla_continuidad_evolutions
            if evolution.continuidad_id == "irpf-intereses-demora-regularizacion-estatal"
        )
        == ()
    )
    assert tuple(
        evolution.evolution_kind
        for revision_id in (_M100_D, _M100_E, _M100_F)
        for evolution in committed_m100.revisions[revision_id].casilla_continuidad_evolutions
        if evolution.continuidad_id == "irpf-intereses-demora-regularizacion-estatal"
    ) == ("unchanged", "unchanged", "unchanged")


def test_committed_m100_continuity_surface_for_1038_retirement_is_loaded(committed_m100: ModeloDefinition) -> None:
    continuidad_id = "irpf-deduccion-galicia-otras"
    for revision_id in (_M100_D, _M100_E):
        revision = committed_m100.revisions[revision_id]
        casilla = next(item for item in revision.casillas if item.id == "1038")
        assert revision.continuidad_validation == "strict"
        assert casilla.label == "Otras deducciones"
        assert casilla.continuidad_id == continuidad_id

    assert not any(item.id == "1038" for item in committed_m100.revisions[_M100_F].casillas)

    assert _evolution_pairs(committed_m100, continuidad_id) == {
        (_M100_D, _M100_E): "unchanged",
        (_M100_E, _M100_F): "retired",
    }


def test_committed_m100_continuity_surface_for_0063_legal_refs_is_loaded(committed_m100: ModeloDefinition) -> None:
    continuidad_id = "irpf-inmueble-porcentaje-propiedad"
    for revision_id in (_M100_A, _M100_B, _M100_C, _M100_D, _M100_E, _M100_F):
        revision = committed_m100.revisions[revision_id]
        casilla = next(item for item in revision.casillas if item.id == "0063")
        assert casilla.continuidad_id == continuidad_id

    assert {
        revision_id: committed_m100.revisions[revision_id].continuidad_validation
        for revision_id in (_M100_A, _M100_B, _M100_C, _M100_D, _M100_E, _M100_F)
    } == {
        _M100_A: "advisory",
        _M100_B: "advisory",
        _M100_C: "strict",
        _M100_D: "strict",
        _M100_E: "strict",
        _M100_F: "strict",
    }

    assert _evolution_pairs(committed_m100, continuidad_id) == {
        (_M100_A, _M100_B): "legal_refs_evolved",
        (_M100_B, _M100_C): "unchanged",
        (_M100_C, _M100_D): "unchanged",
        (_M100_D, _M100_E): "unchanged",
    }


def test_committed_m100_continuity_surface_for_0070_label_and_legal_refs_is_loaded(
    committed_m100: ModeloDefinition,
) -> None:
    continuidad_id = "irpf-inmueble-vivienda-habitual-flag"
    for revision_id in (_M100_A, _M100_B, _M100_C, _M100_D, _M100_E, _M100_F):
        revision = committed_m100.revisions[revision_id]
        casilla = next(item for item in revision.casillas if item.id == "0070")
        assert casilla.continuidad_id == continuidad_id

    assert {
        revision_id: committed_m100.revisions[revision_id].continuidad_validation
        for revision_id in (_M100_A, _M100_B, _M100_C, _M100_D, _M100_E, _M100_F)
    } == {
        _M100_A: "advisory",
        _M100_B: "advisory",
        _M100_C: "strict",
        _M100_D: "strict",
        _M100_E: "strict",
        _M100_F: "strict",
    }

    assert _evolution_pairs(committed_m100, continuidad_id) == {
        (_M100_A, _M100_B): "label_and_legal_refs_evolved",
        (_M100_B, _M100_C): "label_evolved",
        (_M100_C, _M100_D): "label_evolved",
        (_M100_D, _M100_E): "label_evolved",
        (_M100_E, _M100_F): "label_evolved",
    }


def test_committed_m100_annualidades_alimentos_successors_keep_grounded_identity(
    committed_m100: ModeloDefinition,
) -> None:
    """The 2025 delta must not retire the unchanged five-child declaration surface."""
    affected = {"0456", "0457", "0458", "0459", "0527", *(str(value) for value in range(1741, 1762))}
    prior = {str(item.id): item for item in committed_m100.revisions[_M100_E].casillas}
    current = {str(item.id): item for item in committed_m100.revisions[_M100_F].casillas}
    evolutions = committed_m100.revisions[_M100_F].casilla_continuidad_evolutions

    assert set(prior) >= affected
    assert set(current) >= affected
    for casilla_id in affected:
        assert current[casilla_id].continuidad_id == prior[casilla_id].continuidad_id
        assert current[casilla_id].continuidad_origin == "grounded"
        assert any(
            item.continuidad_id == current[casilla_id].continuidad_id
            and item.from_revision == _M100_E
            and item.to_revision == _M100_F
            and item.evolution_kind == "legal_refs_evolved"
            for item in evolutions
        )


def test_committed_m100_strict_continuity_surface_rejects_covered_label_drift(
    committed_registry: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues],
    committed_m100: ModeloDefinition,
) -> None:
    modelos, _catalogues = committed_registry
    newest_revision = committed_m100.revisions[_M100_F]
    source_0582 = next(casilla for casilla in newest_revision.casillas if casilla.id == "0582")
    drift_key, drift_label = next(
        (casilla.localization_keys[0], casilla.label)
        for casilla in newest_revision.casillas
        if casilla.id != "0582" and casilla.label != source_0582.label
    )
    assert drift_label != source_0582.label
    mutated_casillas = tuple(
        casilla.model_copy(
            update={"localization_keys": (drift_key,)},
        )
        if casilla.id == "0582"
        else casilla
        for casilla in newest_revision.casillas
    )
    mutated_revision = newest_revision.model_copy(update={"casillas": mutated_casillas})
    mutated_revisions = dict(committed_m100.revisions)
    mutated_revisions[_M100_F] = mutated_revision
    mutated_m100 = committed_m100.model_copy(update={"revisions": mutated_revisions})
    mutated_modelos = tuple(mutated_m100 if modelo.id == "100" else modelo for modelo in modelos)

    failures = validate_registry_scope(mutated_modelos)

    assert len(failures) == 3
    assert all("strict continuity drift" in failure for failure in failures)
    assert all("0582" in failure for failure in failures)
    assert all("label" in failure for failure in failures)
    source_revisions = {
        revision_id for failure in failures for revision_id in (_M100_C, _M100_D, _M100_E) if revision_id in failure
    }
    assert source_revisions == {
        _M100_C,
        _M100_D,
        _M100_E,
    }


def test_backend_registry_validation_accepts_committed_corpus_drift_gate(
    committed_registry: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues],
) -> None:
    """The validator accepts the committed corpus, re-proving only what changed.

    Carries the bundled compile's own verdict scope, so a modelo whose content
    is unchanged takes its recorded per-modelo verdict and an edited one
    validates afresh. Without it this gate re-proved all of it in every
    process -- 19.4s -- because the authority's validation had been served from
    the disk verdict, leaving the validator's in-process memo empty for the
    identical objects this fixture hands back.
    """
    modelos, catalogues = committed_registry
    RegistryValidator(
        catalogues,
        source_root=bundled_path(),
        user_profile_schema=load_user_profile_schema(),
        verdicts=bundled_validation_verdicts(),
    ).validate_registry(modelos, authority=pinned_operation_for_tests())


def test_singleton_semantic_role_warning_count_does_not_regress(
    committed_registry: tuple[tuple[ModeloDefinition, ...], RegistryCatalogues],
) -> None:
    modelos, catalogues = committed_registry
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        RegistryValidator(
            catalogues, source_root=bundled_path(), user_profile_schema=load_user_profile_schema()
        ).validate_registry(modelos, authority=pinned_operation_for_tests())

    singleton_warnings = [
        str(item.message)
        for item in captured
        if "semantic_role" in str(item.message) and "appears on exactly one casilla" in str(item.message)
    ]

    # Re-baselined after the 2026-05-20 indexed typo scan and
    # semantic-axis sibling filters. Any new singleton typo warning is
    # now a regression or a missing explicit singleton policy.
    assert len(singleton_warnings) == 0, singleton_warnings[:10]
