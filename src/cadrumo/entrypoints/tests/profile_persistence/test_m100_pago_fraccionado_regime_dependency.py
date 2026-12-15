"""The Modelo 100 waits only on the pagos fraccionados the filer's estimation regime owes.

RIRPF art. 110.1 and Orden EHA/672/2007 arts. 1 and 3 split the IRPF pago
fraccionado by method: a filer in estimación directa (normal or simplificada)
presents the Modelo 130 and a filer in estimación objetiva the Modelo 131. The
Modelo 100 credits whichever of the two the filer presented. Verification
therefore blocks on the quarters of the modelo the profile owes, scopes out the
one the profile positively excludes, and, while the profile states no regime,
keeps both blocking and names the regime as the profile detail that decides it.

A directa filer whose Modelo 130 still waits on the art. 109 answer is the case
that let a Modelo 131 block: its exclusion is decided on its own verdict, and
the Modelo 130 blockers name the art. 109 answer as the detail that decides it.

Real behaviour throughout: an isolated encrypted profile seeded from a persona,
the bundled authority, the production work-unit door, the production dependency
repositories and the verification gate's own clean-state evaluation and
findings, for every year of the published support envelope.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
    seed_test_profile_record,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.cross_period_models import CrossPeriodCleanStateVerdict
from cadrumo.application.modelo.finding_message_text import finding_message_text
from cadrumo.application.modelo.verification_cross_period import (
    cross_period_clean_state_findings,
    cross_period_clean_state_verdict_for_work_unit,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.user_profile.labels import profile_field_label_key
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.entrypoints.adapter_composition_work_ports import build_work_lifecycle_ports

from ...modelo_dependency_composition import build_dependency_read_ports
from ..modelo_operator_work_storage import SEEDED_AT

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "13000000-0000-4000-8000-000000000100"
_MODELO_100 = "100"
_ANNUAL = "0A"
_DIRECTA = "130"
_OBJETIVA = "131"
_REGIME_PATH = "irpf.estimation_regime"
_ART109_PATH = "irpf.art109_activity_income_withholding_ge_70pct"
_UNDECIDED_KEY = "application.modelo.findings.cross_period_dependency_source_applicability_undecided"
_NOT_APPLICABLE_KEY = "application.modelo.findings.cross_period_modelo_not_applicable.message"


def _seed(
    bucket_id: str,
    *,
    stated: tuple[UserProfileFact, ...],
    without: Collection[str],
    setup_state: ProfileSetupState = ProfileSetupState.COMPLETE,
) -> None:
    create_context, _ = profile_authority_contexts()
    seed_test_profile_record(
        create_user_profile_record(
            context=create_context,
            setup_state=setup_state,
            profile_id=bucket_id,
            facts=persona_facts_beneath(stated, without=without),
            created_at=SEEDED_AT,
            updated_at=SEEDED_AT,
        )
    )


def _renta_work(bucket_id: str, filing_year: int, operation: PinnedAuthorityOperation) -> WorkUnit:
    revision = operation.revision_for_context(_MODELO_100, filing_year=filing_year, period=_ANNUAL)
    return create_work_unit(
        bucket_id=bucket_id,
        modelo=_MODELO_100,
        filing_year=filing_year,
        period=Period.from_year_and_code(filing_year, _ANNUAL),
        revision_id=str(revision.id),
        ports=build_work_lifecycle_ports(bucket_id=bucket_id),
        clock=SEEDED_AT,
        operation=operation,
    )


def _renta_works(bucket_id: str) -> tuple[WorkUnit, ...]:
    """The Modelo 100 of every supported year, created through the production door."""
    with bundled_indexed_authority().operation() as operation:
        return tuple(_renta_work(bucket_id, filing_year, operation) for filing_year in filing_year_envelope().years)


def _verdicts(bucket_id: str, units: tuple[WorkUnit, ...] | None = None) -> dict[int, CrossPeriodCleanStateVerdict]:
    """The clean state verification judges for the Modelo 100 of every supported year."""
    if units is None:
        units = _renta_works(bucket_id)
    verdicts: dict[int, CrossPeriodCleanStateVerdict] = {}
    with bundled_indexed_authority().operation() as operation:
        ports = build_dependency_read_ports(bucket_id=bucket_id, operation=operation)
        repositories = ports.repositories
        for unit in units:
            verdict = cross_period_clean_state_verdict_for_work_unit(
                unit,
                observation_repository=repositories.observation,
                filing_repository=repositories.filing,
                calculation_repository=repositories.calculation,
                verification_repository=repositories.verification,
                justificante_repository=repositories.justificante,
                taxpayer_tax_id=ports.profile.tax_id,
                activity_start_date=ports.profile.activity_start_date,
                workflow_profile=ports.profile,
                work_unit_repository=repositories.work_unit,
                operation=operation,
                transaction_repository=repositories.transaction,
            )
            assert verdict is not None
            verdicts[unit.filing_year] = verdict
    return verdicts


def _sources(verdict: CrossPeriodCleanStateVerdict, modelo: str, *, scoped_out: bool) -> set[str]:
    return {
        item.requirement.period.registry_token
        for item in verdict.dependencies
        if item.requirement.source_modelo == modelo and item.modelo_not_applicable_advisory is scoped_out
    }


def _blocking_sources(
    verdict: CrossPeriodCleanStateVerdict, *, authority: PinnedAuthorityOperation
) -> dict[str, set[str]]:
    blocking: dict[str, set[str]] = {}
    for finding in cross_period_clean_state_findings(verdict, activity_start_date=None, authority=authority):
        if finding.severity is ModeloVerificationFindingSeverity.BLOCKING and "source_modelo" in finding.message_facts:
            blocking.setdefault(str(finding.message_facts["source_modelo"]), set()).add(finding.message_locale_key)
    return blocking


_QUARTERS = {"1T", "2T", "3T", "4T"}


def test_a_directa_filer_waits_on_the_modelo_130_only(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    # The persona is in estimación directa; simplificada, with the art. 109 exception left
    # unanswered, is the profile whose undecided Modelo 130 let the Modelo 131 block.
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed(
            profile.bucket_id,
            stated=(UserProfileFact(path=_REGIME_PATH, value="directa_simplificada"),),
            without=(_ART109_PATH,),
        )
        verdicts = _verdicts(profile.bucket_id)

    assert set(verdicts) == set(filing_year_envelope().years)
    for filing_year, verdict in verdicts.items():
        assert _sources(verdict, _OBJETIVA, scoped_out=True) == _QUARTERS, filing_year
        assert _sources(verdict, _OBJETIVA, scoped_out=False) == set(), filing_year
        assert _sources(verdict, _DIRECTA, scoped_out=False) == _QUARTERS, filing_year
        blocking = _blocking_sources(verdict, authority=operation)
        assert _OBJETIVA not in blocking, filing_year
        assert _DIRECTA in blocking, filing_year
        # The Modelo 130 itself still waits on the art. 109 answer, and its blockers name that detail.
        assert blocking[_DIRECTA] == {_UNDECIDED_KEY}, filing_year
        assert verdict.undecided_source_profile_fields == {_DIRECTA: (_ART109_PATH,)}, filing_year
        named = {
            finding.message_facts["profile_fields"]
            for finding in cross_period_clean_state_findings(verdict, authority=operation)
            if finding.message_locale_key == _UNDECIDED_KEY
        }
        assert named == {_ART109_PATH}, filing_year
        keys = {
            finding.message_locale_key for finding in cross_period_clean_state_findings(verdict, authority=operation)
        }
        assert _NOT_APPLICABLE_KEY in keys, filing_year


def test_an_objetiva_filer_waits_on_the_modelo_131_only(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _seed(profile.bucket_id, stated=(UserProfileFact(path=_REGIME_PATH, value="objetiva"),), without=())
        verdicts = _verdicts(profile.bucket_id)

    assert set(verdicts) == set(filing_year_envelope().years)
    for filing_year, verdict in verdicts.items():
        assert _sources(verdict, _DIRECTA, scoped_out=True) == _QUARTERS, filing_year
        assert _sources(verdict, _DIRECTA, scoped_out=False) == set(), filing_year
        assert _sources(verdict, _OBJETIVA, scoped_out=False) == _QUARTERS, filing_year
        blocking = _blocking_sources(verdict, authority=operation)
        assert _DIRECTA not in blocking, filing_year
        assert _OBJETIVA in blocking, filing_year
        assert _UNDECIDED_KEY not in blocking[_OBJETIVA], filing_year
        assert verdict.undecided_source_profile_fields == {}, filing_year


def test_an_unstated_regime_keeps_both_blocking_and_names_the_regime(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        # A completed setup always states the regime, so the declarations are made first and the
        # profile is then taken back to an incomplete setup that no longer states it.
        _seed(profile.bucket_id, stated=(), without=())
        units = _renta_works(profile.bucket_id)
        _seed(profile.bucket_id, stated=(), without=(_REGIME_PATH,), setup_state=ProfileSetupState.INCOMPLETE)
        verdicts = _verdicts(profile.bucket_id, units)

    assert set(verdicts) == set(filing_year_envelope().years)
    for filing_year, verdict in verdicts.items():
        for modelo in (_DIRECTA, _OBJETIVA):
            assert _sources(verdict, modelo, scoped_out=False) == _QUARTERS, filing_year
            assert verdict.undecided_source_profile_fields[modelo] == (_REGIME_PATH,), filing_year
        undecided = [
            finding
            for finding in cross_period_clean_state_findings(verdict, authority=operation)
            if finding.message_locale_key == _UNDECIDED_KEY
        ]
        assert {str(finding.message_facts["source_modelo"]) for finding in undecided} == {_DIRECTA, _OBJETIVA}
        assert len(undecided) == 2 * len(_QUARTERS), filing_year
        for finding in undecided:
            assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
            assert finding.message_facts["profile_fields"] == _REGIME_PATH


def test_the_regime_is_named_in_every_language() -> None:
    # The profile detail is written by the label the profile shows it under, never as its address.
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key=_UNDECIDED_KEY,
        message_facts={
            "source_modelo": _OBJETIVA,
            "source_filing_year": filing_year_envelope().horizon,
            "source_period": "1T",
            "profile_fields": _REGIME_PATH,
        },
        legal_refs=("rd-439-2007:art-110",),
    )
    section, _, field = _REGIME_PATH.partition(".")
    for language in OutputLanguage:
        words = finding_message_text(finding, language)
        assert tr(profile_field_label_key(section, field), locale=language.value) in words, language
        assert _REGIME_PATH not in words, language
        assert "%{" not in words, language
