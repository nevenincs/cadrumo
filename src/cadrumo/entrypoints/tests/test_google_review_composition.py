"""Production review loading binds saved coordinates and full authority digests."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from ...application.export.google_review_operation_contracts import GoogleReviewAccountRequiredError
from ...application.export.review_snapshot import CalculationReviewSelection
from ...application.operations.error_detail import build_operation_error_detail
from ...application.operations.next_step import OperationSignInGoogleStepV1
from ...application.user_profile.access_errors import ProfileAccessRefusedError
from ...core.hashing import content_hash_hex
from ...core.i18n.render import tr
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ...domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from ...domain.modelos.filing_record import ModeloRecordCatalogue
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from .. import calculation_review_snapshot_composition as snapshot_composition
from .. import google_review_operation_composition as composition

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_YEAR = filing_year_envelope().horizon
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")


def _saved(operation: PinnedAuthorityOperation) -> tuple[CalculationRevision, WorkUnit]:
    registry = operation.snapshot("130", filing_year=_YEAR, period="1T")
    rendering = CalculationRenderingSnapshot.capture(
        registry, authority_generation=operation.generation.logical_generation
    )
    period = Period.from_year_and_code(_YEAR, "1T")
    instant = datetime(_YEAR, 3, 10, 12, tzinfo=UTC)
    unit = WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=str(_PROFILE), modelo="130", filing_year=_YEAR, period=period, revision_id=registry.revision.id
        ),
        bucket_id=str(_PROFILE),
        modelo="130",
        filing_year=_YEAR,
        period=period,
        revision_id=registry.revision.id,
        name="Saved synthetic calculation",
        created_at=instant,
        updated_at=instant,
        current_calculation_revision_id="f" * 64,
    )
    revision = CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=unit.work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=None,
            source_provenance=(),
            rendering_snapshot=rendering,
        ),
        work_unit_id=unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo="130", revision_id=registry.revision.id, modelo_year=_YEAR, period="1T"
        ),
        state=CalculationRevisionState.BORRADOR,
        source_provenance=(),
        filing_instance_evidence=None,
        rendering_snapshot=rendering,
        created_at=instant,
        updated_at=instant,
    )
    return revision, unit


def _repositories(
    monkeypatch: pytest.MonkeyPatch,
    operation: PinnedAuthorityOperation,
    *,
    foreign_bucket: bool = False,
) -> tuple[CalculationRevision, WorkUnit]:
    revision, unit = _saved(operation)

    class Calculations:
        bucket_id = "other-profile" if foreign_bucket else str(_PROFILE)

        def load(self, *, operation: PinnedAuthorityOperation) -> CalculationRevisionCatalogue:
            assert operation is pinned
            return CalculationRevisionCatalogue(revisions={revision.calculation_revision_id: revision})

    class WorkUnits:
        bucket_id = str(_PROFILE)

        def load(self) -> WorkUnitCatalogue:
            return WorkUnitCatalogue(work_units={unit.work_unit_id: unit})

    class Filings:
        bucket_id = str(_PROFILE)

        def load(self, *, operation: PinnedAuthorityOperation) -> ModeloRecordCatalogue:
            assert operation is pinned
            return ModeloRecordCatalogue()

    class CreditResolutions:
        bucket_id = str(_PROFILE)

        def load_for_work(self, *, modelo: str, filing_year: int, period: str) -> tuple[()]:
            assert (modelo, filing_year, period) == (str(unit.modelo), unit.filing_year, unit.period.registry_token)
            return ()

    pinned = operation

    def factory(profile: str, *, operation: PinnedAuthorityOperation) -> SimpleNamespace:
        assert profile == str(_PROFILE)
        assert operation is pinned
        return SimpleNamespace(
            calculation=Calculations(),
            work_unit=WorkUnits(),
            filing=Filings(),
            credit_resolution=CreditResolutions(),
        )

    monkeypatch.setattr(snapshot_composition, "build_verification_repository_bundle", factory)
    return revision, unit


def test_composed_loader_uses_exact_saved_revision_and_full_digest(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision, unit = _repositories(monkeypatch, authority_operation)
    ports = composition.build_google_review_ports(profile_id=_PROFILE, operation=authority_operation)
    snapshot = ports.load_snapshot(revision.calculation_revision_id)
    selection = snapshot.selection
    assert isinstance(selection, CalculationReviewSelection)
    assert selection.profile_id == _PROFILE
    assert selection.work_unit_id == unit.work_unit_id
    assert selection.calculation_revision_id == revision.calculation_revision_id
    assert selection.calculation_revision_id != unit.current_calculation_revision_id
    assert selection.registry_snapshot_ref == revision.registry_snapshot_ref
    assert selection.authority_generation == authority_operation.generation.logical_generation
    registry = authority_operation.snapshot(
        "130", filing_year=_YEAR, period="1T", revision_id=revision.registry_snapshot_ref.revision_id
    )
    assert selection.registry_digest == content_hash_hex(registry.model_dump(mode="json"))
    assert len(selection.registry_digest) == 64


def test_composed_loader_refuses_unknown_saved_revision(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repositories(monkeypatch, authority_operation)
    ports = composition.build_google_review_ports(profile_id=_PROFILE, operation=authority_operation)
    with pytest.raises(ProfileAccessRefusedError):
        ports.load_snapshot("e" * 64)


def test_composed_loader_refuses_foreign_profile_repository(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision, _unit = _repositories(monkeypatch, authority_operation, foreign_bucket=True)
    ports = composition.build_google_review_ports(profile_id=_PROFILE, operation=authority_operation)
    with pytest.raises(ProfileAccessRefusedError):
        ports.load_snapshot(revision.calculation_revision_id)


class _NoStoredRecords:
    """A profile store that holds no record, as for a profile never signed in to Google."""

    def load(self, *_args: object, **_kwargs: object) -> None:
        return None


@pytest.mark.parametrize("root_folder_id", ["", "root-folder-without-receipt"])
def test_composed_root_refuses_a_profile_without_google_with_served_words_and_the_sign_in_step(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch, root_folder_id: str
) -> None:
    monkeypatch.setattr(composition, "resolve_drive_root_folder_id", lambda **_kwargs: root_folder_id)
    monkeypatch.setattr(composition, "secure_object_repository_for_bucket", lambda _profile: _NoStoredRecords())
    ports = composition.build_google_review_ports(profile_id=_PROFILE, operation=authority_operation)
    with pytest.raises(GoogleReviewAccountRequiredError) as refused:
        ports.load_root()
    detail = build_operation_error_detail(refused.value)
    assert detail is not None and detail.refusal_words_language is not None
    locale = detail.refusal_words_language.value
    assert detail.error_code == "REFUSED_GOOGLE_REVIEW_ACCOUNT_REQUIRED"
    assert detail.refusal_words == tr("google_review.account_required", locale=locale)
    assert detail.next_step == OperationSignInGoogleStepV1(words=tr("google_review.next_step.sign_in", locale=locale))
    assert "google_review." not in detail.refusal_words
    assert not root_folder_id or root_folder_id not in detail.refusal_words
