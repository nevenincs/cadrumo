"""Modelo 303 box [27] must equal the printed boxes its record design adds into it.

Every Modelo 303 record design defines "Total cuota devengada" [27] as a sum of
other printed boxes, and the list grew across the years. The registry computes
[27] by projecting the semantic ``iva.cuota-devengada-total``, so any amount
that total carries beyond the printed boxes yields a fichero whose [27] its own
boxes do not add up to. The ``equals(["27", "iva.cuota-devengada-total"])``
predicate cannot notice, because [27] is that total's projection.

The promotor's autoconsumo is the amount that once reached [27] that way. The
registry now states that base per rate row, so its cuota lands in the printed
rate boxes, and a base not stated per rate is refused rather than left out.

These gates run the compiled registry, the real formula engine and the real
predicate evaluator. The expected addends are read from each revision's own
bundled record design, not from the registry declaration under test, and the
expected amounts come from the statutory 21% rate (LIVA art. 90) applied to the
supplied base. Each mutation proof re-introduces a defect on an isolated
scratch copy of the registry, never the tracked tree.
"""

from __future__ import annotations

import re
import tomllib
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.application.modelo.tests.verification_substance_fixtures import workflow_profile
from cadrumo.application.modelo.verification_predicates import evaluate_verification_predicates
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.schema import ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.schema_verification import (
    VerificationPredicateDefinition,
    VerificationPredicateOperator,
    parse_verification_predicate_expression,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    filing_year_envelope,
    open_ended_revision,
    operated_revisions,
    revision_covering,
)
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.modelos.verification_report import ModeloVerificationFinding, ModeloVerificationFindingKind

from ..compiler.loader import load_registry_tree
from ..pipeline.export_tree_serialization import render_toml_bytes
from .gate_support import mutate_declaration, scratch_registry_tree
from .modelo_303_registry_support import load_modelo_303

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_TOTAL_BOX: CasillaId = validated_casilla_id("27")
_GENERAL_CUOTA_BOX: CasillaId = validated_casilla_id("09")
_AUTOCONSUMO_BASE_BINDING = "modelo-303-autoconsumo-promotor-base"
_AUTOCONSUMO_GENERAL_BASE: CasillaId = validated_casilla_id("iva.autoconsumo.promotor.general.base")
_GENERAL_CUOTA_BINDING = "modelo-303-iva-repercutido-general-cuota"
_ATTRIBUTION_RATIO_BINDING = "modelo-303-profile-state-attribution-ratio"
_PRINTED_TOTAL_MISMATCH = "application.modelo.findings.printed_total_mismatch"
_RATE_SPLIT_PREDICATE = "modelo-303-iva-autoconsumo-promotor-base-equals-por-tipo"
_TOTAL_FORMULA = 'id = "modelo-303-iva-cuota-devengada-total"'

#: The [27] row of a Modelo 303 record design: "Total cuota devengada ( [152] + ... ) [27]".
_DESIGN_TOTAL_ROW = re.compile(r"Total cuota devengada\s*\((?P<addends>[^)]*)\)\s*\[27\]")
_DESIGN_BOX = re.compile(r"\[(\d+)\]")

_PRINTED_TOTAL_PREDICATE_ID = "equals-sum:dr303-27-equals-printed-summands"


def _declares_printed_total(revision_id: str) -> bool:
    directory = bundled_path("registry", "aeat", "modelos", "303", "revisions", revision_id)
    return any(_PRINTED_TOTAL_PREDICATE_ID in path.read_text(encoding="utf-8") for path in directory.rglob("*.toml"))


#: The editions that state the printed-total predicate in their own fragments; every other edition inherits it.
_DECLARING_EDITIONS = tuple(
    str(revision.id) for revision in operated_revisions("303") if _declares_printed_total(str(revision.id))
)
#: The edition covering the support floor, where the printed-total formula is first stated.
_FLOOR_EDITION = str(revision_covering("303", filing_year_envelope().floor).id)
#: The newest edition, which inherits the declaration.
_NEWEST = open_ended_revision("303")

_GENERAL_CUOTA = Decimal("2100.00")
_AUTOCONSUMO_BASE = Decimal("1000.00")
#: LIVA art. 90.Uno: the general rate applies to the autoconsumo base (art. 79.Cuatro).
_STATUTORY_GENERAL_RATE = Decimal("0.21")
_AUTOCONSUMO_CUOTA = _AUTOCONSUMO_BASE * _STATUTORY_GENERAL_RATE
#: An amount the mutated total adds outside every printed box.
_UNPRINTED_AMOUNT = Decimal("210.00")
_QUARTERLY_PERIOD_PREFERENCE = ("1T", "2T", "3T", "4T")


@lru_cache(maxsize=1)
def _autoconsumo_contexts() -> tuple[tuple[int, str], ...]:
    """Choose a declared quarterly filing coordinate that canonically selects each carrying revision."""
    modelo, catalogues = load_modelo_303()
    support = catalogues.require_supported_filing_years()
    contexts: list[tuple[int, str]] = []

    carrying_revisions = sorted(
        (
            revision
            for revision in modelo.revisions.values()
            if any(binding.id == _AUTOCONSUMO_BASE_BINDING for binding in revision.bindings)
        ),
        key=lambda revision: (revision.valid_from, revision.id),
    )
    for revision in carrying_revisions:
        selector = revision.period_selector
        if selector.years:
            years = sorted(year for year in selector.years if support.floor <= year <= support.horizon)
        else:
            assert selector.year_from is not None
            first_year = max(selector.year_from, support.floor)
            last_year = min(selector.year_to or support.horizon, support.horizon)
            years = range(first_year, last_year + 1)

        selected_context = None
        for year in years:
            declared_periods = selector.periods_for_year(year)
            candidate_periods = (
                *(period for period in _QUARTERLY_PERIOD_PREFERENCE if period in declared_periods),
                *(period for period in declared_periods if period not in _QUARTERLY_PERIOD_PREFERENCE),
            )
            for period in candidate_periods:
                snapshot = build_snapshot(
                    modelo,
                    catalogues,
                    source_root=bundled_path(),
                    filing_year=year,
                    period=period,
                )
                if snapshot.revision.id == revision.id:
                    selected_context = (year, str(period))
                    break
            if selected_context is not None:
                break
        assert selected_context is not None, (
            f"{revision.id}: no supported declared filing coordinate selects the revision carrying "
            f"{_AUTOCONSUMO_BASE_BINDING}"
        )
        contexts.append(selected_context)

    assert contexts, f"no Modelo 303 revision carries {_AUTOCONSUMO_BASE_BINDING}"
    return tuple(contexts)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrize behavioral checks from canonical filing coordinates, not a frozen revision list."""
    if metafunc.definition.name in {
        "test_an_autoconsumo_base_stated_at_the_general_rate_lands_in_the_printed_boxes",
        "test_an_autoconsumo_base_not_stated_per_rate_is_refused_not_left_out",
        "test_an_amount_the_total_adds_outside_the_printed_boxes_refuses_with_the_printed_sum",
        "test_the_same_declaration_without_autoconsumo_raises_no_blocking_finding",
    }:
        metafunc.parametrize(("filing_year", "period"), _autoconsumo_contexts())


def _design_addends(revision: ModeloRevision, catalogues: RegistryCatalogues) -> tuple[str, ...]:
    """Read [27]'s addends from the record design the revision's casillas are grounded in."""
    assert revision.casilla_source_refs is not None, f"{revision.id}: casillas cite no record design"
    (source_ref,) = revision.casilla_source_refs
    extracted = bundled_path() / f"{catalogues.sources[source_ref].corpus_path}.extracted.md"
    rows = [
        match
        for line in extracted.read_text(encoding="utf-8").splitlines()
        if (match := _DESIGN_TOTAL_ROW.search(line))
    ]
    assert len(rows) == 1, f"{source_ref}: expected one [27] total row in {extracted.name}, found {len(rows)}"
    addends = tuple(str(box) for box in _DESIGN_BOX.findall(rows[0].group("addends")))
    assert len(addends) >= 2, f"{source_ref}: the [27] row names no addends"
    return addends


def _printed_total_predicate(revision: ModeloRevision) -> VerificationPredicateDefinition | None:
    matches = []
    for predicate in revision.verification_predicates:
        parsed = parse_verification_predicate_expression(predicate.expression)
        if (
            parsed is not None
            and parsed.operator is VerificationPredicateOperator.EQUALS_SUM
            and parsed.casilla_ids[0] == _TOTAL_BOX
        ):
            matches.append(predicate)
    assert len(matches) <= 1, f"{revision.id}: more than one printed-total predicate for [27]"
    return matches[0] if matches else None


def _declared_addends(revision: ModeloRevision) -> tuple[str, ...] | None:
    predicate = _printed_total_predicate(revision)
    if predicate is None:
        return None
    parsed = parse_verification_predicate_expression(predicate.expression)
    assert parsed is not None
    return parsed.casilla_ids[1:]


def _design_parity_failures(modelo: ModeloDefinition, catalogues: RegistryCatalogues) -> list[str]:
    """Name every edition a year is prepared with whose printed-total check departs from its design."""
    failures: list[str] = []
    for edition in operated_revisions("303"):
        revision = modelo.revisions[edition.id]
        declared = _declared_addends(revision)
        expected = _design_addends(revision, catalogues)
        if declared != expected:
            failures.append(f"{revision.id}: declares {declared!r}, its design adds {expected!r}")
            continue
        predicate = _printed_total_predicate(revision)
        assert predicate is not None
        if predicate.finding_kind != "BLOCKING_RULE":
            failures.append(f"{revision.id}: the printed-total predicate is {predicate.finding_kind}, not blocking")
        casillas = {casilla.id for casilla in revision.casillas}
        failures.extend(
            f"{revision.id}: [{box}] is not a casilla of the revision" for box in declared if box not in casillas
        )
    return failures


def _calculated_findings(
    modelo: ModeloDefinition,
    catalogues: RegistryCatalogues,
    *,
    filing_year: int,
    period: str,
    general_cuota: Decimal,
    autoconsumo_base: Decimal | None,
    casilla_inputs: dict[CasillaId, Decimal] | None = None,
) -> tuple[str, dict[CasillaId, Decimal], list[ModeloVerificationFinding]]:
    """Calculate one filing through the real engine and evaluate its revision's predicates."""
    snapshot = build_snapshot(modelo, catalogues, source_root=bundled_path(), filing_year=filing_year, period=period)
    revision = snapshot.revision
    # Every money binding states its fact, so an absent ledger contribution is a
    # stated zero rather than a missing input.
    binding_values: dict[str, Decimal] = {binding.id: Decimal("0") for binding in revision.bindings}
    binding_values[_ATTRIBUTION_RATIO_BINDING] = Decimal("100")
    binding_values[_GENERAL_CUOTA_BINDING] = general_cuota
    if autoconsumo_base is not None:
        binding_values[_AUTOCONSUMO_BASE_BINDING] = autoconsumo_base
    inputs = {**resolve_available_bound_inputs_by_casilla_id(revision, binding_values), **(casilla_inputs or {})}
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=binding_values,
        date_context={"filing_period": date(filing_year, 3, 31)},
    )
    values = dict(result.values)
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            tuple(revision.verification_predicates), values, workflow_profile(), operation=operation
        )
    return revision.id, values, findings


def _blocking(findings: list[ModeloVerificationFinding]) -> list[ModeloVerificationFinding]:
    return [finding for finding in findings if finding.kind is ModeloVerificationFindingKind.BLOCKING_RULE]


def _transcribed_general_box(
    modelo: ModeloDefinition, catalogues: RegistryCatalogues, *, filing_year: int, period: str, amount: Decimal
) -> dict[CasillaId, Decimal]:
    """The filer's transcription of [09] in an edition that prints it as a manual box."""
    revision = build_snapshot(
        modelo, catalogues, source_root=bundled_path(), filing_year=filing_year, period=period
    ).revision
    (box,) = (casilla for casilla in revision.casillas if casilla.id == _GENERAL_CUOTA_BOX)
    return {_GENERAL_CUOTA_BOX: amount} if box.input_kind is InputKind.MANUAL else {}


def _add_unprinted_amount_to_total(modelo_directory: Path) -> None:
    """Make the devengado total add an amount no printed box shows.

    The amount is folded into the total's first addend, so every successor's
    sequence override of the addend list still applies and every edition
    inherits the defect.
    """
    mutate_declaration(
        modelo_directory,
        revision_id=_FLOOR_EDITION,
        section="formulas",
        member=_TOTAL_FORMULA,
        find=f'[[revisions.{_FLOOR_EDITION}.formulas.expression.args]]\ncasilla_id = "iva.cuota-devengada.general"\n',
        replace=(
            f"[[revisions.{_FLOOR_EDITION}.formulas.expression.args]]\n"
            'op = "add"\n'
            f'args = [{{ casilla_id = "iva.cuota-devengada.general" }}, {{ literal = "{_UNPRINTED_AMOUNT}" }}]\n'
        ),
    )


@pytest.fixture(scope="module")
def unprinted_amount_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A scratch registry whose devengado total adds an amount no printed box shows."""
    scratch_root = scratch_registry_tree(tmp_path_factory.mktemp("unprinted"), "303")
    _add_unprinted_amount_to_total(scratch_root / "modelos" / "303")
    return scratch_root


def _loaded_303(registry_root: Path) -> tuple[ModeloDefinition, RegistryCatalogues]:
    modelos, catalogues = load_registry_tree(registry_root)
    return next(modelo for modelo in modelos if modelo.id == "303"), catalogues


def test_every_revision_checks_its_own_design_addends_at_blocking_severity() -> None:
    modelo, catalogues = load_modelo_303()

    assert len(modelo.revisions) >= 2
    assert _design_parity_failures(modelo, catalogues) == []


def test_the_autoconsumo_contexts_cover_every_revision_that_carries_the_autoconsumo_base() -> None:
    modelo, catalogues = load_modelo_303()
    carrying = {
        revision.id
        for revision in modelo.revisions.values()
        if any(binding.id == _AUTOCONSUMO_BASE_BINDING for binding in revision.bindings)
    }
    selected = {
        build_snapshot(modelo, catalogues, source_root=bundled_path(), filing_year=year, period=period).revision.id
        for year, period in _autoconsumo_contexts()
    }

    assert carrying
    assert selected == carrying


def test_an_autoconsumo_base_stated_at_the_general_rate_lands_in_the_printed_boxes(
    filing_year: int, period: str
) -> None:
    modelo, catalogues = load_modelo_303()
    printed_general = _GENERAL_CUOTA + _AUTOCONSUMO_CUOTA
    revision_id, values, findings = _calculated_findings(
        modelo,
        catalogues,
        filing_year=filing_year,
        period=period,
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=_AUTOCONSUMO_BASE,
        casilla_inputs={
            _AUTOCONSUMO_GENERAL_BASE: _AUTOCONSUMO_BASE,
            **_transcribed_general_box(
                modelo, catalogues, filing_year=filing_year, period=period, amount=printed_general
            ),
        },
    )

    assert values[_GENERAL_CUOTA_BOX] == printed_general, revision_id
    assert values[_TOTAL_BOX] == printed_general, revision_id
    assert _blocking(findings) == [], revision_id


def test_an_autoconsumo_base_not_stated_per_rate_is_refused_not_left_out(filing_year: int, period: str) -> None:
    modelo, catalogues = load_modelo_303()
    revision_id, values, findings = _calculated_findings(
        modelo,
        catalogues,
        filing_year=filing_year,
        period=period,
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=_AUTOCONSUMO_BASE,
        casilla_inputs=_transcribed_general_box(
            modelo, catalogues, filing_year=filing_year, period=period, amount=_GENERAL_CUOTA
        ),
    )

    # The rate-less base reaches no rate row, so [27] still adds up to its printed boxes ...
    assert values[_TOTAL_BOX] == _GENERAL_CUOTA, revision_id
    # ... and the declaration is refused rather than filed without the autoconsumo cuota.
    assert [finding.message_facts["predicate_id"] for finding in _blocking(findings)] == [_RATE_SPLIT_PREDICATE], (
        revision_id
    )


def test_an_amount_the_total_adds_outside_the_printed_boxes_refuses_with_the_printed_sum(
    unprinted_amount_tree: Path, filing_year: int, period: str
) -> None:
    mutant, catalogues = _loaded_303(unprinted_amount_tree)
    revision_id, values, findings = _calculated_findings(
        mutant,
        catalogues,
        filing_year=filing_year,
        period=period,
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=Decimal("0"),
        casilla_inputs=_transcribed_general_box(
            mutant, catalogues, filing_year=filing_year, period=period, amount=_GENERAL_CUOTA
        ),
    )

    assert values[_GENERAL_CUOTA_BOX] == _GENERAL_CUOTA, revision_id
    assert values[_TOTAL_BOX] == _GENERAL_CUOTA + _UNPRINTED_AMOUNT, revision_id

    blocking = _blocking(findings)
    assert len(blocking) == 1, (revision_id, findings)
    (finding,) = blocking
    assert finding.message_locale_key == _PRINTED_TOTAL_MISMATCH
    assert finding.casilla_id == _TOTAL_BOX
    assert finding.message_facts["box"] == "27"
    # [09] is the only printed box carrying an amount, so it is the printed sum.
    assert finding.message_facts["printed_sum"] == _GENERAL_CUOTA


def test_the_same_declaration_without_autoconsumo_raises_no_blocking_finding(filing_year: int, period: str) -> None:
    modelo, catalogues = load_modelo_303()
    revision_id, values, findings = _calculated_findings(
        modelo,
        catalogues,
        filing_year=filing_year,
        period=period,
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=Decimal("0"),
        casilla_inputs=_transcribed_general_box(
            modelo, catalogues, filing_year=filing_year, period=period, amount=_GENERAL_CUOTA
        ),
    )

    assert values[_TOTAL_BOX] == _GENERAL_CUOTA, revision_id
    assert _blocking(findings) == [], revision_id


def test_the_floor_edition_derives_the_rate_row_cuota_so_the_printed_total_holds() -> None:
    """The support-floor edition prints [09] from the ledger cuota, so [27] equals its printed summands."""
    modelo, catalogues = load_modelo_303()

    revision_id, values, findings = _calculated_findings(
        modelo,
        catalogues,
        filing_year=filing_year_envelope().floor,
        period="1T",
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=None,
    )
    assert revision_id == _FLOOR_EDITION
    assert values[_TOTAL_BOX] == _GENERAL_CUOTA
    assert values[_GENERAL_CUOTA_BOX] == _GENERAL_CUOTA
    assert _blocking(findings) == []


def _remove_declaration(modelo_directory: Path, edition: str, predicate: VerificationPredicateDefinition) -> None:
    """Remove a typed member regardless of TOML quoting and extra metadata."""
    removed = 0
    for path in (modelo_directory / "revisions" / edition).rglob("*.toml"):
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
        table = payload["revisions"][edition]
        rows = table.get("verification_predicates", [])
        kept = [row for row in rows if row["id"] != str(predicate.id)]
        removed += len(rows) - len(kept)
        if "verification_predicates" in table:
            table["verification_predicates"] = kept
        overrides = table.get("family_overrides", [])
        retained = [
            row
            for row in overrides
            if not (row["family"] == "verification_predicates" and row["selector"].get("id") == str(predicate.id))
        ]
        removed += len(overrides) - len(retained)
        if "family_overrides" in table:
            table["family_overrides"] = retained
        path.write_bytes(render_toml_bytes(path.name, payload))
    assert removed == 1, (edition, predicate.id, removed)


def test_mutation_removing_the_predicate_lets_the_unprinted_total_through(tmp_path: Path) -> None:
    bundled, _ = load_modelo_303()
    scratch_root = scratch_registry_tree(tmp_path, "303")
    _add_unprinted_amount_to_total(scratch_root / "modelos" / "303")
    for edition in _DECLARING_EDITIONS:
        predicate = _printed_total_predicate(bundled.revisions[edition])
        assert predicate is not None
        _remove_declaration(scratch_root / "modelos" / "303", edition, predicate)

    mutant, catalogues = _loaded_303(scratch_root)
    assert all(_printed_total_predicate(revision) is None for revision in mutant.revisions.values())

    revision_id, values, findings = _calculated_findings(
        mutant,
        catalogues,
        filing_year=_NEWEST.valid_from.year,
        period="2T",
        general_cuota=_GENERAL_CUOTA,
        autoconsumo_base=Decimal("0"),
    )
    # The defect is still there, and with the predicate gone nothing refuses it:
    # the binary [27] == iva.cuota-devengada-total predicate holds by construction.
    assert revision_id == str(_NEWEST.id)
    assert values[_TOTAL_BOX] == _GENERAL_CUOTA + _UNPRINTED_AMOUNT
    assert values[_GENERAL_CUOTA_BOX] == _GENERAL_CUOTA
    assert _blocking(findings) == []


def test_mutation_dropping_a_design_addend_breaks_design_parity(tmp_path: Path) -> None:
    original, original_catalogues = load_modelo_303()
    assert _design_parity_failures(original, original_catalogues) == []
    scratch_root = scratch_registry_tree(tmp_path, "303")
    directory = scratch_root / "modelos" / "303" / "revisions" / _DECLARING_EDITIONS[-1]
    mutated = 0
    for path in directory.rglob("*.toml"):
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
        table = payload["revisions"][_DECLARING_EDITIONS[-1]]
        rows = [
            *table.get("verification_predicates", []),
            *[
                dict(row["fields"], id=row["selector"]["id"])
                for row in table.get("family_overrides", [])
                if row["family"] == "verification_predicates"
            ],
        ]
        for row in rows:
            if row["id"] == "equals-sum:dr303-27-equals-printed-summands":
                assert '"24", "26"])' in row["expression"]
                row["expression"] = row["expression"].replace('"24", "26"])', '"24"])')
                for override in table.get("family_overrides", []):
                    if override["family"] == "verification_predicates" and override["selector"]["id"] == row["id"]:
                        override["fields"]["expression"] = row["expression"]
                mutated += 1
        path.write_bytes(render_toml_bytes(path.name, payload))
    assert mutated == 1

    modelos, catalogues = load_registry_tree(scratch_root)
    mutant = next(modelo for modelo in modelos if modelo.id == "303")
    failures = _design_parity_failures(mutant, catalogues)

    # The source design is independent of the declaration. Derive every affected
    # effective revision from the before/after predicate delta, including any
    # later revision that inherits this declaration, then require exact parity
    # failures for precisely those changed revisions.
    expected_affected: set[str] = set()
    for revision_id in (edition.id for edition in operated_revisions("303")):
        original_revision = original.revisions[revision_id]
        original_addends = _declared_addends(original_revision)
        source_addends = _design_addends(original_revision, original_catalogues)
        assert original_addends == source_addends, revision_id

        mutant_revision = mutant.revisions[revision_id]
        mutant_addends = _declared_addends(mutant_revision)
        if mutant_addends == original_addends:
            continue

        assert original_addends is not None
        assert original_addends.count("26") == 1, revision_id
        assert mutant_addends == tuple(box for box in original_addends if box != "26"), revision_id
        expected_affected.add(revision_id)

    actual_affected = {failure.split(":", 1)[0] for failure in failures}
    assert expected_affected
    assert actual_affected == expected_affected
    assert len(failures) == len(expected_affected)
