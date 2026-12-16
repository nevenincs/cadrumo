"""Tests for committed Modelo 220/222 IS-consolidation registry foundations.

See Also:
    :func:`~domain.calculations.registry.tests._registry_schema_support._committed_modelo`
        Bundled-registry loader used to inspect the promoted definitions.
    :class:`~domain.calculations.registry.RegistryValidator`
        Registry integrity gate proving the committed Modelo 220/222 TOML is
        loadable.
    :func:`~domain.calculations.registry.compiled_bundled_authority`
        Deadline-window authority used for the legal plazo assertions.
    :data:`~domain.calculations.registry.modelo_obligation_scope.UNMODELED_OBLIGATIONS`
        Central set these promoted IS-consolidation modelos must leave.
    :class:`~core.modelo.Modelo`
        Canonical modeled-obligation fleet that must include both forms.
    :class:`~domain.calculations.registry.ModeloEntry`
        Support-matrix row type that reports registry-backed modelo coverage.
"""

from __future__ import annotations

from datetime import date
from typing import NamedTuple

import pytest

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from dev.registry.compiler.authority import compiled_bundled_authority
from dev.registry.tests.profile_schema_support import load_user_profile_schema

from ..compiler.validator import RegistryValidator
from ..conformance.registry_schema_support import committed_modelo
from .authored_edition_support import authored_revisions_where, newest_authored_edition

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


class _ModeloCase(NamedTuple):
    """One modelo's approval and plazo expectations.

    No revision id is pinned: this test once looked a revision up by id, and
    modelo 220's id stopped existing the moment its span was split at a re-layout --
    the windows neither moved nor changed, but the lookup raised ``KeyError`` and
    the modelo went unchecked. That is the same failure the sibling
    ``test_modelo_490_604_763_registry`` module already recorded for modelos 490
    and 604. Every window of every revision is checked instead, so a split cannot
    silently drop coverage, and the assertions name the revision they fired on.
    """

    modelo_id: str
    approval_ref: str
    plazo_ref: str
    approval_document_id: str
    plazo_document_id: str
    period_kind: str


_CASES = (
    _ModeloCase(
        modelo_id="220",
        approval_ref="orden-hac-657-2025:art-3",
        plazo_ref="ley-27-2014:art-124",
        approval_document_id="BOE-A-2025-12818",
        plazo_document_id="BOE-A-2014-12328",
        period_kind="annual",
    ),
    _ModeloCase(
        modelo_id="222",
        approval_ref="orden-hfp-227-2017:art-2",
        plazo_ref="orden-hfp-227-2017:art-5",
        approval_document_id="BOE-A-2017-2778",
        plazo_document_id="BOE-A-2017-2778",
        period_kind="quarterly",
    ),
)


@pytest.mark.usefixtures("governed_fact_scope")
@pytest.mark.parametrize("case", _CASES, ids=[case.modelo_id for case in _CASES])
def test_modelo_220_222_validators_accept_committed_definitions(
    case: _ModeloCase, governed_fact_scope: ValidatedRegistryAuthority
) -> None:
    modelo, catalogues = committed_modelo(case.modelo_id)
    assert modelo.id == case.modelo_id
    assert modelo.revisions, f"{case.modelo_id} must declare at least one revision"
    RegistryValidator(
        catalogues,
        source_root=bundled_path(),
        user_profile_schema=load_user_profile_schema(),
    ).validate_modelo(modelo, authority=governed_fact_scope)


@pytest.mark.parametrize("case", _CASES, ids=[case.modelo_id for case in _CASES])
def test_modelo_220_222_approval_and_plazo_resolve_as_legal_authority(case: _ModeloCase) -> None:
    catalogues = compiled_bundled_authority().catalogues
    approval = catalogues.legal[case.approval_ref]
    plazo = catalogues.legal[case.plazo_ref]
    assert approval.evidence_tier == "legal_authority"
    assert approval.document_id == case.approval_document_id
    assert plazo.evidence_tier == "legal_authority"
    assert plazo.document_id == case.plazo_document_id


@pytest.mark.parametrize("case", _CASES, ids=[case.modelo_id for case in _CASES])
def test_modelo_220_222_deadline_provision_is_cited_by_every_window(case: _ModeloCase) -> None:
    modelo, _catalogues = committed_modelo(case.modelo_id)
    declared = [
        (revision_id, window)
        for revision_id, revision in modelo.revisions.items()
        for window in revision.deadline_windows
    ]
    assert declared, f"{case.modelo_id} must declare deadline windows"
    for revision_id, window in declared:
        assert window.period_kind == case.period_kind, f"{case.modelo_id}/{revision_id} {window.id}"
        assert case.plazo_ref in window.legal_refs, f"{case.modelo_id}/{revision_id} {window.id}"


def test_modelo_220_annual_window_opens_july_and_closes_after_25_natural_days() -> None:
    """LIS art. 124.1: 25 natural days after six months from period close."""
    authority = compiled_bundled_authority()
    exercise = newest_authored_edition("220")
    windows = {w.id: w for _, _, w in authority.deadline_windows(exercise, modelos=("220",))}
    assert f"modelo-220-{exercise}-0a" in windows
    window = windows[f"modelo-220-{exercise}-0a"]
    assert window.opens_on == date(exercise + 1, 7, 1)
    assert window.closes_on == date(exercise + 1, 7, 25)


# The Modelo 220 revisions that cite a bundled approving form order beside their
# design, oldest first; no order is bundled for the year after the newest.
_M220_EVIDENCED_EXERCISES = tuple(
    revision.valid_from.year
    for revision in authored_revisions_where(
        "220",
        lambda revision: any(
            ref.startswith("boe-modelo-220-") and ref.endswith("-form") for ref in revision.source_refs
        ),
    )
)


def test_modelo_220_evidenced_revisions_are_found() -> None:
    assert _M220_EVIDENCED_EXERCISES


@pytest.mark.parametrize("exercise", _M220_EVIDENCED_EXERCISES)
def test_modelo_220_evidenced_revision_sources_match_the_revision_window(exercise: int) -> None:
    """Each evidenced revision cites its own design and period-scoped approving order."""
    modelo, catalogues = committed_modelo("220")
    revision = modelo.revisions[str(exercise)]
    design, order = f"aeat-dr-220-{exercise}", f"boe-modelo-220-{exercise}-form"

    assert (revision.valid_from, revision.valid_to) == (date(exercise, 1, 1), date(exercise, 12, 31))
    assert revision.authority_grade is RegistryAuthorityGrade.APPLICABILITY
    if exercise == _M220_EVIDENCED_EXERCISES[-1]:
        assert f"boe-modelo-220-{exercise + 1}-form" not in catalogues.sources
    assert set(revision.source_refs) >= {design, order}
    for source_id in (design, order):
        source = catalogues.sources[source_id]
        assert (source.applies_from, source.applies_to) == (
            revision.valid_from,
            revision.valid_to,
        )

    snapshot = compiled_bundled_authority().snapshot(
        "220",
        filing_year=exercise,
        period="0A",
        revision_id=revision.id,
        grade=RegistryAuthorityGrade.APPLICABILITY,
    )
    assert snapshot.revision.id == revision.id


def test_modelo_222_trimestral_windows_open_and_close_on_day_20() -> None:
    """Orden HFP/227/2017 art. 5.2: first 20 natural days of Apr/Oct/Dec."""
    authority = compiled_bundled_authority()
    exercise = newest_authored_edition("222")
    windows = {w.id: w for _, _, w in authority.deadline_windows(exercise, modelos=("222",))}
    expected = {
        f"modelo-222-{exercise}-1p": (date(exercise, 4, 1), date(exercise, 4, 20)),
        f"modelo-222-{exercise}-2p": (date(exercise, 10, 1), date(exercise, 10, 20)),
        f"modelo-222-{exercise}-3p": (date(exercise, 12, 1), date(exercise, 12, 20)),
    }
    assert set(expected) <= set(windows)
    for window_id, (opens, closes) in expected.items():
        assert windows[window_id].opens_on == opens
        assert windows[window_id].closes_on == closes


def test_modelo_220_222_are_registry_backed() -> None:
    authority = compiled_bundled_authority()
    for modelo_id in ("220", "222"):
        assert authority.modelo(modelo_id).id == modelo_id
