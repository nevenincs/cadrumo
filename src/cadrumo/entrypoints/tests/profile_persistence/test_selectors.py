"""Real-behavior tests for modelo work-unit application selectors."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.action_errors import CalculationRevisionStateError
from cadrumo.application.modelo.selectors import (
    ModeloCalculationRevisionSelector,
    ModeloCalculationRevisionSelectorAmbiguousError,
    ModeloCalculationRevisionSelectorNotFoundError,
    ModeloCalculationRevisionSelectorStateError,
    resolve_modelo_calculation_revision_pick,
    select_current_verified_revision,
    select_exportable_revision,
    select_modelo_calculation_revision,
)
from cadrumo.application.modelo.work_address_errors import (
    ModeloWorkRevisionConflictError,
    ModeloWorkSelectorContradictionError,
    ModeloWorkVisibleTargetAmbiguousError,
)
from cadrumo.application.modelo.work_addressing import (
    ModeloRevisionPick,
    ModeloWorkAddress,
    resolve_modelo_revision_pick,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_selection import (
    ModeloWorkSelectionMode,
    ModeloWorkSelectorRequest,
    ModeloWorkSelectorState,
    resolve_modelo_work_bucket,
    select_modelo_work_resolution,
)
from cadrumo.application.operator_actions.models import PreconditionVerdict
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.schema_references import RegistrySnapshotRef
from cadrumo.domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from cadrumo.domain.modelos.calculation_repository import (
    CalculationRevisionPersistenceError,
    upsert_calculation_revision,
)
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.repository import upsert_work_unit
from cadrumo.domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, WorkUnitState, derive_work_unit_id
from cadrumo.entrypoints.adapter_composition_work_ports import build_work_lifecycle_ports
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


_T0 = datetime(2026, 6, 4, 9, 0, 0, tzinfo=UTC)
_P_2026_1T = Period.from_year_and_code(2026, "1T")
_SELECTOR_PROFILE_ID = "13000000-0000-4000-8000-000000000130"
_REVISION_SELECTOR_PROFILE_ID = "13000000-0000-4000-8000-000000000131"
_EXPLICIT_PROFILE_ID = "13000000-0000-4000-8000-000000000132"


def _seed_ready_profile(objects: SecureObjectRepository, *, bucket_id: str) -> None:
    seed_ready_profile(bucket_id=bucket_id, at=_T0)


_OUTPUT_CASILLA: CasillaId = validated_casilla_id("01")


@pytest.fixture
def work_repo(tmp_path: Path) -> Iterator[WorkUnitCatalogueRepository]:
    """Yield the real work-unit repository through isolated profile storage."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_SELECTOR_PROFILE_ID) as profile:
        _seed_ready_profile(profile.repository, bucket_id=profile.bucket_id)
        yield WorkUnitCatalogueRepository(bucket_id=profile.bucket_id)


@pytest.fixture
def selector_repos(
    tmp_path: Path,
) -> Iterator[tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository]]:
    """Yield real work-unit and calculation-revision repositories."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_REVISION_SELECTOR_PROFILE_ID) as profile:
        objects = profile.repository
        _seed_ready_profile(objects, bucket_id=profile.bucket_id)
        yield WorkUnitCatalogueRepository(objects=objects), CalculationRevisionCatalogueRepository(objects=objects)


def _request(**overrides: object) -> ModeloWorkSelectorRequest:
    data: dict[str, object] = {
        "modelo": "130",
        "filing_year": 2026,
        "period": _P_2026_1T,
    }
    data.update(overrides)
    return ModeloWorkSelectorRequest.model_validate(data)


def _seed_work_unit(
    wu_repo: WorkUnitCatalogueRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> WorkUnit:
    return create_work_unit(
        bucket_id=wu_repo.bucket_id or _REVISION_SELECTOR_PROFILE_ID,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=wu_repo.bucket_id or _REVISION_SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )


def _select_captured_work_unit(
    repository: WorkUnitCatalogueRepository,
    request: ModeloWorkSelectorRequest,
    *,
    mode: ModeloWorkSelectionMode = ModeloWorkSelectionMode.VISIBLE_OR_EXACT,
):
    """Capture one encrypted catalogue explicitly before applying the pure selector."""
    bucket_id = repository.bucket_id or _SELECTOR_PROFILE_ID
    return select_modelo_work_resolution(
        request,
        catalogue=repository.load(),
        bucket_id=bucket_id,
        mode=mode,
    )


def _seed_revision(
    cr_repo: CalculationRevisionCatalogueRepository,
    *,
    work_unit_id: str,
    state: CalculationRevisionState,
    created_at: datetime,
    output: Decimal,
    operation: PinnedAuthorityOperation,
) -> CalculationRevision:
    calculation_revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={_OUTPUT_CASILLA: str(output)},
        binding_overrides={},
        casilla_values={_OUTPUT_CASILLA: output},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=calculation_revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo="130",
            revision_id="2019-y-siguientes",
            modelo_year=2026,
            period=_P_2026_1T.registry_token,
        ),
        state=state,
        input_values_by_casilla_id={_OUTPUT_CASILLA: str(output)},
        casilla_values={_OUTPUT_CASILLA: output},
        observations=registry_grounded_observations(
            modelo="130",
            filing_year=2026,
            period=_P_2026_1T.registry_token,
            casilla_values={_OUTPUT_CASILLA: output},
        ),
        created_at=created_at,
        updated_at=created_at,
        verified_at=created_at if state is not CalculationRevisionState.BORRADOR else None,
        verified_by="operator" if state is not CalculationRevisionState.BORRADOR else None,
        filed_at=created_at if state is CalculationRevisionState.PRESENTADO else None,
        filed_by="operator" if state is CalculationRevisionState.PRESENTADO else None,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    cr_repo.save(
        upsert_calculation_revision(cr_repo.load(operation=operation), revision, authority=operation),
        operation=operation,
    )
    return revision


def test_revision_selector_refuses_a_persisted_divergent_registry_coordinate(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    """Selectors cannot hand a stale persisted value to an interpreting caller."""
    work_repo, calculation_repo = selector_repos
    work_unit = _seed_work_unit(work_repo, operation=operation)
    revision = _seed_revision(
        calculation_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0,
        output=Decimal("1.00"),
        operation=operation,
    )
    stale = revision.model_copy(
        update={
            "registry_snapshot_ref": revision.registry_snapshot_ref.model_copy(
                update={"revision_id": "persisted-stale-revision"},
            ),
        },
    )
    with pytest.raises(CalculationRevisionPersistenceError, match="disagrees with its parent WorkUnit"):
        calculation_repo.save(
            upsert_calculation_revision(calculation_repo.load(operation=operation), stale, authority=operation),
            operation=operation,
        )

    # The divergent coordinate never reaches storage, so the selector still resolves the original stamp.
    assert calculation_repo.load(operation=operation).get(revision.calculation_revision_id) == revision
    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.EXPLICIT,
            calculation_revision_id=revision.calculation_revision_id,
            calculation_repository=calculation_repo,
            operation=operation,
        ).revision.calculation_revision_id
        == revision.calculation_revision_id
    )


def test_selector_resolves_active_bucket_when_no_explicit_bucket(work_repo: WorkUnitCatalogueRepository) -> None:
    request = _request()
    assert resolve_modelo_work_bucket(request) == work_repo.bucket_id


def test_selector_honours_explicit_bucket_over_active_bucket(work_repo: WorkUnitCatalogueRepository) -> None:
    request = _request(bucket_id=_EXPLICIT_PROFILE_ID)
    assert resolve_modelo_work_bucket(request) == _EXPLICIT_PROFILE_ID


def test_visible_target_resolution_reports_absent_before_exact_creation(work_repo: WorkUnitCatalogueRepository) -> None:
    resolution = _select_captured_work_unit(work_repo, _request())

    assert resolution.state is ModeloWorkSelectorState.ABSENT
    assert resolution.work_unit is None
    assert resolution.bucket_id == work_repo.bucket_id
    assert resolution.modelo == "130"
    assert resolution.filing_year == 2026
    assert resolution.period == _P_2026_1T


def test_natural_target_resolution_retains_discarded_work_units_for_terminal_state_handling(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    unit = create_work_unit(
        bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )
    discarded = unit.model_copy(
        update={
            "state": WorkUnitState.DESCARTADO,
            "discarded_at": _T0 + timedelta(minutes=1),
            "discarded_by": "operator",
            "discard_reason": "abandoned draft",
            "updated_at": _T0 + timedelta(minutes=1),
        },
    )
    work_repo.save(upsert_work_unit(work_repo.load(), discarded))

    resolution = _select_captured_work_unit(work_repo, _request())
    assert resolution.state is ModeloWorkSelectorState.RESOLVED
    assert resolution.work_unit == discarded
    captured_catalogue = work_repo.load()
    assert (
        select_modelo_work_resolution(
            _request(),
            catalogue=captured_catalogue,
            bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        ).work_unit
        == discarded
    )
    assert (
        select_modelo_work_resolution(
            _request(),
            catalogue=captured_catalogue,
            bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
            mode=ModeloWorkSelectionMode.ACTIVE_NATURAL,
        ).state
        is ModeloWorkSelectorState.ABSENT
    )


def test_pure_selector_stays_on_captured_encrypted_catalogue_after_storage_mutation(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    """A selection never rereads encrypted storage after its catalogue is captured."""
    bucket_id = work_repo.bucket_id or _SELECTOR_PROFILE_ID
    first = _seed_work_unit(work_repo, operation=operation)
    captured_catalogue = work_repo.load()
    later = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=bucket_id,
            modelo="130",
            filing_year=2026,
            period=_P_2026_1T,
            revision_id="later-revision",
        ),
        bucket_id=bucket_id,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="later-revision",
        name="stored after capture",
        created_at=_T0 + timedelta(minutes=1),
        updated_at=_T0 + timedelta(minutes=1),
    )
    work_repo.save(upsert_work_unit(work_repo.load(), later))

    resolution = select_modelo_work_resolution(
        _request(),
        catalogue=captured_catalogue,
        bucket_id=bucket_id,
    )

    assert resolution.work_unit == first
    assert len(tuple(work_repo.load().values())) == 2


def test_visible_target_resolution_returns_single_active_work_unit(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    unit = create_work_unit(
        bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )

    resolution = _select_captured_work_unit(work_repo, _request())

    assert resolution.state is ModeloWorkSelectorState.RESOLVED
    assert resolution.work_unit == unit
    assert resolution.candidates[0].work_unit_id == unit.work_unit_id
    assert resolution.candidates[0].short_work_unit_id == unit.work_unit_id[-12:]


def test_operator_work_unit_selector_accepts_displayed_short_id(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    unit = _seed_work_unit(work_repo, operation=operation)

    resolution = select_modelo_work_resolution(
        ModeloWorkSelectorRequest(operator_work_unit_id=unit.work_unit_id[-12:]),
        catalogue=work_repo.load(),
        bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
    )

    assert resolution.state is ModeloWorkSelectorState.RESOLVED
    assert resolution.work_unit == unit


def test_operator_short_id_refuses_ordered_prefix_or_suffix_ambiguity(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    """The 12-character operator path is deliberately not a full-id lookup."""
    unit = _seed_work_unit(work_repo, operation=operation)
    operator_id = "a" * 12
    prefix_match = unit.model_copy(update={"work_unit_id": operator_id + "0" * 52})
    suffix_match = unit.model_copy(update={"work_unit_id": "1" * 52 + operator_id})
    # Deliberately synthetic ids make the two documented matching orientations
    # collide; persistence never sees this adversarial, selector-only catalogue.
    catalogue = WorkUnitCatalogue.model_construct(
        work_units={
            prefix_match.work_unit_id: prefix_match,
            suffix_match.work_unit_id: suffix_match,
        }
    )

    with pytest.raises(ModeloWorkVisibleTargetAmbiguousError) as raised:
        select_modelo_work_resolution(
            ModeloWorkSelectorRequest(operator_work_unit_id=operator_id),
            catalogue=catalogue,
            bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        )

    assert tuple(candidate.work_unit_id for candidate in raised.value.candidates) == tuple(
        sorted((prefix_match.work_unit_id, suffix_match.work_unit_id))
    )


def test_strict_work_unit_id_selector_refuses_operator_display_handles() -> None:
    """Only the explicit operator selector admits the published 12-character handle."""
    with pytest.raises(ValidationError, match="work_unit_id"):
        ModeloWorkSelectorRequest(work_unit_id="a" * 12)
    with pytest.raises(ValidationError, match="operator_work_unit_id"):
        ModeloWorkSelectorRequest(operator_work_unit_id="a")
    with pytest.raises(ValidationError, match="operator_work_unit_id"):
        ModeloWorkSelectorRequest(operator_work_unit_id="a" * 64)


def test_selector_defends_the_operator_only_twelve_character_boundary(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    """Even a validation-bypassing request cannot turn a full id into a prefix lookup."""
    unit = _seed_work_unit(work_repo, operation=operation)

    with pytest.raises(ModeloWorkSelectorContradictionError):
        select_modelo_work_resolution(
            ModeloWorkSelectorRequest.model_construct(operator_work_unit_id=unit.work_unit_id),
            catalogue=work_repo.load(),
            bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        )


def test_explicit_work_unit_id_validates_supplied_natural_key_flags(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    unit = create_work_unit(
        bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )

    with pytest.raises(ModeloWorkSelectorContradictionError):
        _select_captured_work_unit(work_repo, _request(work_unit_id=unit.work_unit_id, filing_year=2025))


def test_revision_conflict_refuses_before_exact_target_creation(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    unit = create_work_unit(
        bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )

    with pytest.raises(ModeloWorkRevisionConflictError) as raised:
        _select_captured_work_unit(work_repo, _request(revision_id="future-revision"))

    assert raised.value.requested_revision_id == "future-revision"
    assert raised.value.existing.work_unit_id == unit.work_unit_id
    assert raised.value.existing.revision_id == "2019-y-siguientes"


def test_visible_target_ambiguity_refuses_with_candidate_guidance(
    work_repo: WorkUnitCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    bucket_id = work_repo.bucket_id or _SELECTOR_PROFILE_ID
    first = create_work_unit(
        bucket_id=bucket_id,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="2019-y-siguientes",
        ports=build_work_lifecycle_ports(bucket_id=work_repo.bucket_id or _SELECTOR_PROFILE_ID),
        operation=operation,
        clock=_T0,
    )
    second_id = derive_work_unit_id(
        bucket_id=bucket_id,
        modelo="130",
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="manual-revision",
    )
    second = WorkUnit(
        work_unit_id=second_id,
        bucket_id=bucket_id,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=_P_2026_1T,
        revision_id="manual-revision",
        name="manual ambiguous unit",
        created_at=_T0 + timedelta(minutes=1),
        updated_at=_T0 + timedelta(minutes=1),
    )
    work_repo.save(upsert_work_unit(work_repo.load(), second))

    with pytest.raises(ModeloWorkVisibleTargetAmbiguousError) as raised:
        _select_captured_work_unit(work_repo, _request())

    candidate_ids = {candidate.work_unit_id for candidate in raised.value.candidates}
    assert candidate_ids == {first.work_unit_id, second.work_unit_id}
    assert {candidate.revision_id for candidate in raised.value.candidates} == {
        "2019-y-siguientes",
        "manual-revision",
    }
    assert all(candidate.short_work_unit_id == candidate.work_unit_id[-12:] for candidate in raised.value.candidates)


def test_revision_selectors_cover_current_latest_filed_and_explicit(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    wu_repo, cr_repo = selector_repos
    work_unit = _seed_work_unit(wu_repo, operation=operation)
    first_draft = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0 + timedelta(minutes=1),
        output=Decimal("10"),
        operation=operation,
    )
    latest_draft = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0 + timedelta(minutes=2),
        output=Decimal("20"),
        operation=operation,
    )
    verified = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=3),
        output=Decimal("30"),
        operation=operation,
    )
    filed = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.PRESENTADO,
        created_at=_T0 + timedelta(minutes=4),
        output=Decimal("40"),
        operation=operation,
    )
    work_unit = work_unit.model_copy(
        update={
            "current_calculation_revision_id": latest_draft.calculation_revision_id,
            "filed_calculation_revision_id": filed.calculation_revision_id,
            "updated_at": _T0 + timedelta(minutes=5),
        },
    )
    wu_repo.save(upsert_work_unit(wu_repo.load(), work_unit))

    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.CURRENT,
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == latest_draft
    )
    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.LATEST_DRAFT,
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == latest_draft
    )
    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.LATEST_VERIFIED,
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == verified
    )
    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.FILED,
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == filed
    )
    assert (
        select_modelo_calculation_revision(
            work_unit,
            selector=ModeloCalculationRevisionSelector.EXPLICIT,
            calculation_revision_id=first_draft.calculation_revision_id,
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == first_draft
    )


def test_current_command_specific_revision_selectors_enforce_state(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    wu_repo, cr_repo = selector_repos
    work_unit = _seed_work_unit(wu_repo, operation=operation)
    draft = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0 + timedelta(minutes=1),
        output=Decimal("10"),
        operation=operation,
    )
    verified = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=2),
        output=Decimal("20"),
        operation=operation,
    )
    draft_current = work_unit.model_copy(update={"current_calculation_revision_id": draft.calculation_revision_id})
    verified_current = work_unit.model_copy(
        update={"current_calculation_revision_id": verified.calculation_revision_id},
    )

    # The verify pick no longer gates draft at the selector layer: it returns the
    # current revision in ANY state so an already-verified revision reaches
    # verify_modelo_revision_with_preconditions's idempotent collapse
    # (aeat-cli-contract) instead of being refused
    # upstream. State policy for verify lives in the application action.
    assert (
        resolve_modelo_calculation_revision_pick(
            draft_current,
            default_for="verify",
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == draft
    )
    assert (
        resolve_modelo_calculation_revision_pick(
            verified_current,
            default_for="verify",
            calculation_repository=cr_repo,
            operation=operation,
        ).revision
        == verified
    )

    assert (
        select_current_verified_revision(verified_current, calculation_repository=cr_repo, operation=operation).revision
        == verified
    )
    with pytest.raises(ModeloCalculationRevisionSelectorStateError):
        select_current_verified_revision(draft_current, calculation_repository=cr_repo, operation=operation)


def test_exportable_revision_prefers_filed_then_current_verified(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    wu_repo, cr_repo = selector_repos
    work_unit = _seed_work_unit(wu_repo, operation=operation)
    verified = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=1),
        output=Decimal("20"),
        operation=operation,
    )
    filed = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.PRESENTADO,
        created_at=_T0 + timedelta(minutes=2),
        output=Decimal("30"),
        operation=operation,
    )
    current_verified = work_unit.model_copy(
        update={"current_calculation_revision_id": verified.calculation_revision_id},
    )
    current_and_filed = current_verified.model_copy(
        update={"filed_calculation_revision_id": filed.calculation_revision_id},
    )

    assert (
        select_exportable_revision(current_verified, calculation_repository=cr_repo, operation=operation).revision
        == verified
    )
    assert (
        select_exportable_revision(current_and_filed, calculation_repository=cr_repo, operation=operation).revision
        == filed
    )


def test_exportable_revision_refuses_draft_current_no_current_and_ambiguous_verified(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    wu_repo, cr_repo = selector_repos
    work_unit = _seed_work_unit(wu_repo, operation=operation)
    filed = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.PRESENTADO,
        created_at=_T0,
        output=Decimal("5"),
        operation=operation,
    )
    draft = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0 + timedelta(minutes=1),
        output=Decimal("10"),
        operation=operation,
    )
    verified_a = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=2),
        output=Decimal("20"),
        operation=operation,
    )
    verified_b = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=3),
        output=Decimal("30"),
        operation=operation,
    )
    draft_current = work_unit.model_copy(update={"current_calculation_revision_id": draft.calculation_revision_id})

    with pytest.raises(ModeloCalculationRevisionSelectorStateError):
        select_exportable_revision(draft_current, calculation_repository=cr_repo, operation=operation)

    # A work unit with no current calculation exports nothing, however many verified revisions it stores.
    with pytest.raises(ModeloCalculationRevisionSelectorNotFoundError) as absent:
        select_exportable_revision(work_unit, calculation_repository=cr_repo, operation=operation)
    absent_verdict = absent.value.terminal_precondition_verdict
    assert isinstance(absent_verdict, PreconditionVerdict)
    absent_action = absent_verdict.action
    assert absent_action is not None
    assert absent_action.action_id == "operator.modelo.work.calculate"

    # A current calculation that is neither verified nor a draft, with no filed pointer naming it,
    # falls back to one verified revision.
    unpointed_filed_current = work_unit.model_copy(
        update={"current_calculation_revision_id": filed.calculation_revision_id}
    )
    with pytest.raises(ModeloCalculationRevisionSelectorAmbiguousError) as raised:
        select_exportable_revision(unpointed_filed_current, calculation_repository=cr_repo, operation=operation)
    assert {candidate.calculation_revision_id for candidate in raised.value.candidates} == {
        verified_a.calculation_revision_id,
        verified_b.calculation_revision_id,
    }


def test_addressed_revision_policy_resolvers_enforce_command_specific_state(
    selector_repos: tuple[WorkUnitCatalogueRepository, CalculationRevisionCatalogueRepository],
    operation: PinnedAuthorityOperation,
) -> None:
    wu_repo, cr_repo = selector_repos
    work_unit = _seed_work_unit(wu_repo, operation=operation)
    draft = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.BORRADOR,
        created_at=_T0 + timedelta(minutes=1),
        output=Decimal("10"),
        operation=operation,
    )
    verified = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        created_at=_T0 + timedelta(minutes=2),
        output=Decimal("20"),
        operation=operation,
    )
    filed = _seed_revision(
        cr_repo,
        work_unit_id=work_unit.work_unit_id,
        state=CalculationRevisionState.PRESENTADO,
        created_at=_T0 + timedelta(minutes=3),
        output=Decimal("30"),
        operation=operation,
    )
    current_draft = work_unit.model_copy(
        update={
            "current_calculation_revision_id": draft.calculation_revision_id,
            "filed_calculation_revision_id": filed.calculation_revision_id,
        },
    )
    wu_repo.save(upsert_work_unit(wu_repo.load(), current_draft))
    address = ModeloWorkAddress(modelo="130", filing_year=2026, period=_P_2026_1T)

    catalogue = wu_repo.load()
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=wu_repo,
        calculation_repository=cr_repo,
    ) as ports:
        assert (
            resolve_modelo_revision_pick(
                target=address,
                pick=ModeloRevisionPick(selector=ModeloCalculationRevisionSelector.CURRENT, default_for="verify"),
                catalogue=catalogue,
                resolved_bucket_id=work_unit.bucket_id,
                calculation_repository=ports.calculation_repository,
                operation=ports.operation,
            ).calculation_revision_id
            == draft.calculation_revision_id
        )
        assert (
            resolve_modelo_revision_pick(
                target=address,
                pick=ModeloRevisionPick(selector=ModeloCalculationRevisionSelector.LATEST_VERIFIED, default_for="file"),
                catalogue=catalogue,
                resolved_bucket_id=work_unit.bucket_id,
                calculation_repository=ports.calculation_repository,
                operation=ports.operation,
            ).calculation_revision_id
            == verified.calculation_revision_id
        )
        assert (
            resolve_modelo_revision_pick(
                target=address,
                pick=ModeloRevisionPick(selector=ModeloCalculationRevisionSelector.CURRENT, default_for="export"),
                catalogue=catalogue,
                resolved_bucket_id=work_unit.bucket_id,
                calculation_repository=ports.calculation_repository,
                operation=ports.operation,
            ).calculation_revision_id
            == filed.calculation_revision_id
        )

        # The verify resolver no longer gates state: an explicitly-addressed verified
        # revision is returned (not refused) so verify_modelo_revision_with_preconditions can collapse it
        # to its existing granting report (aeat-cli-contract).
        assert (
            resolve_modelo_revision_pick(
                target=ModeloWorkAddress(),
                pick=ModeloRevisionPick(
                    selector=ModeloCalculationRevisionSelector.EXPLICIT,
                    calculation_revision_id=verified.calculation_revision_id,
                    default_for="verify",
                ),
                catalogue=catalogue,
                resolved_bucket_id=work_unit.bucket_id,
                calculation_repository=ports.calculation_repository,
                operation=ports.operation,
            ).calculation_revision_id
            == verified.calculation_revision_id
        )
        with pytest.raises(CalculationRevisionStateError) as raised:
            resolve_modelo_revision_pick(
                target=address,
                pick=ModeloRevisionPick(selector=ModeloCalculationRevisionSelector.LATEST_DRAFT, default_for="file"),
                catalogue=catalogue,
                resolved_bucket_id=work_unit.bucket_id,
                calculation_repository=ports.calculation_repository,
                operation=ports.operation,
            )
        failure = raised.value.precondition_failure
        assert failure is not None
        assert failure.scenario_id == "modelo.work.file.calculation_revision.unverified"
        assert raised.value.terminal_precondition_verdict is failure.verdict
        assert failure.verdict.action is not None
        assert failure.verdict.action.action_id == "operator.modelo.work.verify"
        assert failure.verdict.argument_bindings[0].value == work_unit.work_unit_id
