"""End-to-end tests for period-aware amendment-kind routing.

These tests exercise the real :func:`~application.modelo.amend_modelo_revision`
composition path (no mocks) against seeded Modelo 303 baselines that straddle the
diseño-grounded rectificativa boundary (filing_year 2024, period 09/3T onward — see
:mod:`~core.amendment_kind_regime`). They prove:

* an illegal ``--kind`` for the resolved period is refused, naming the accepted
  kind set;
* a legal ``--kind`` for the resolved period is accepted;
* a pre-rectificativa ``complementaria`` that would lower declared liability is
  refused with guidance toward the solicitud de rectificación procedure, while
  an increase is accepted.

See Also:
    :mod:`~application.modelo._amendment_kind_resolution`
        Period-aware kind gate and complementaria liability-decrease guard under
        test.
    :func:`~core.resolve_amendment_kind_regime`
        Codified per-modelo amendment-kind regime that drives accepted-kind
        resolution.
    :func:`~application.modelo.amend_modelo_revision`
        Public application composition path exercised end to end here.
    :class:`~FilingDeclarationKind`
        Domain enum for ``complementaria``, ``rectificativa``, and
        ``sustitutiva`` values.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.justificante_metadata import persist_justificante_metadata
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.modelo.action_errors import (
    AmendmentComplementariaLiabilityDecreaseError,
    AmendmentKindNotPermittedError,
)
from ....application.modelo.amendment_actions import amend_modelo_revision
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.result_casillas import derive_result_disposition
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from ....domain.modelos.calculation_repository import upsert_calculation_revision
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.calculation_revision_amendment import M303RectificativaMotive
from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidence,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordStatus,
    derive_filing_record_id,
)
from ....domain.modelos.filing_repository import upsert_filing_record
from ....domain.modelos.work_unit import WorkUnit
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...adapter_composition_work_ports import build_amendment_action_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

type _Repos = tuple[
    WorkUnitCatalogueRepository,
    CalculationRevisionCatalogueRepository,
    ModeloRecordCatalogueRepository,
    BucketEventHistoryRepository,
]

_T0 = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
_T1 = datetime(2026, 1, 15, 13, 0, 0, tzinfo=UTC)
_T4 = datetime(2026, 4, 16, 12, 0, 0, tzinfo=UTC)
_PROFILE_ID = "10000000-0000-4000-8000-000000000234"
_BASELINE_JUSTIFICANTE_CSV = "JUST2024303AMENDKIND"
_PROFILE_LABEL = "Amendment kind resolution test profile"
_READY_PROFILE_FACTS = persona_facts_beneath(
    (
        UserProfileFact(path="identity.tax_id", value="X0001500M"),
        UserProfileFact(path="identity.name", value="Ready"),
        UserProfileFact(path="identity.surnames", value="Operator"),
        UserProfileFact(path="activities.description", value="amend-kind-resolution"),
    )
)


_M303_RESULT_CASILLA: CasillaId = validated_casilla_id("71")
_M303_AUTOLIQUIDACION_CASILLA: CasillaId = validated_casilla_id("iva.resultado")


@pytest.fixture
def repos(tmp_path: Path) -> Generator[_Repos]:
    """Yield the shared ready-profile repository bundle for amend-kind-resolution tests."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_PROFILE_ID, label=_PROFILE_LABEL) as profile:
        objects = profile.repository
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=_PROFILE_ID,
                facts=_READY_PROFILE_FACTS,
                created_at=_T0,
                updated_at=_T0,
                context=profile_creation_context_for_test(),
            ),
        )
        yield (
            WorkUnitCatalogueRepository(objects=objects),
            CalculationRevisionCatalogueRepository(objects=objects),
            ModeloRecordCatalogueRepository(objects=objects),
            BucketEventHistoryRepository(objects=objects),
        )


def _correction_disposition(result: Decimal, period: Period, *, authority: GovernedFactSource) -> ResultDisposition:
    """Derive the corrected return's disposition from its final result, as the filing boundary does.

    The baseline here is seeded without a recorded observation, so an
    amendment has no period disposition to carry forward and must state its own.
    """
    disposition = derive_result_disposition(
        Modelo("303").value, {_M303_RESULT_CASILLA: result}, period=period, authority=authority
    )
    assert disposition is not None
    return disposition


def _seed_m303_external_baseline(
    repos_tuple: _Repos,
    *,
    result_casilla_value: Decimal,
    filing_year: int,
    period_code: str,
    operation: PinnedAuthorityOperation,
) -> tuple[WorkUnit, CalculationRevision, ModeloRecord]:
    """Seed a CURRENT M303 filing record carrying ``external_evidence``.

    The single casilla populated is casilla 71 (the canonical final-result
    casilla — see :func:`~core.result_disposition_casilla_ids`), so the
    liability-direction guard has a real value to compare.
    """
    wu_repo, cr_repo, fr_repo, _ = repos_tuple
    period = Period.from_year_and_code(filing_year, period_code)
    work_unit = create_work_unit(
        bucket_id=_PROFILE_ID,
        modelo="303",
        filing_year=filing_year,
        period=period,
        revision_id=published_authority_operation()
        .snapshot("303", filing_year=filing_year, period=period.registry_token)
        .revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=repos_tuple[3]),
        clock=_T0,
        operation=operation,
    )

    # An original declaration has nothing to deduct (casilla 70), so its
    # autoliquidación result equals its final result; the carry check reads the
    # former, the liability-direction guard the latter.
    casilla_values = {_M303_RESULT_CASILLA: result_casilla_value, _M303_AUTOLIQUIDACION_CASILLA: result_casilla_value}
    filing_instance_evidence = general_m303_filing_evidence(
        period,
        reference="test:amend-kind-resolution",
        operation=operation,
    )
    inputs: dict[CasillaId, str] = {}
    overrides_map: dict[str, str] = {}
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id=inputs,
        binding_overrides=overrides_map,
        casilla_values=casilla_values,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )
    filing_id = derive_filing_record_id(
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="aeat-import",
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.PRESENTADO,
        input_values_by_casilla_id=inputs,
        binding_overrides=overrides_map,
        casilla_values=casilla_values,
        observations=registry_grounded_observations(
            modelo=str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
            casilla_values=casilla_values,
        ),
        created_at=_T1,
        updated_at=_T1,
        verified_at=_T1,
        verified_by="aeat-import",
        filed_at=_T1,
        filed_by="aeat-import",
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
    )
    cr_repo.save(
        upsert_calculation_revision(cr_repo.load(operation=operation), revision, authority=operation),
        operation=operation,
    )

    baseline_filing = ModeloRecord(
        filing_record_id=filing_id,
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision_id,
        bucket_id=work_unit.bucket_id,
        modelo=work_unit.modelo,
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        filed_at=_T1,
        filed_by="aeat-import",
        notes=None,
        origin=FilingOrigin.AEAT,
        confirmation=AeatConfirmationState.CONFIRMADA,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
        status=ModeloRecordStatus.VIGENTE,
        external_evidence=ExternalEvidence(
            kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
            reference_id=_BASELINE_JUSTIFICANTE_CSV,
            imported_at=_T1,
        ),
    )
    fr_repo.save(upsert_filing_record(fr_repo.load(operation=operation), baseline_filing), operation=operation)
    # A rectificativa targets the AEAT receipt the baseline's evidence names.
    persist_justificante_metadata(
        _BASELINE_JUSTIFICANTE_CSV,
        modelo="303",
        filing_year=filing_year,
        period=period_code,
        captured_at=_T1,
        presentation_id="1300000000001",
    )

    return work_unit, revision, baseline_filing


def test_rectificativa_kind_refused_for_pre_boundary_period(
    repos: _Repos, *, operation: PinnedAuthorityOperation
) -> None:
    """M303 2T 2024 predates the rectificativa fichero fields; requesting
    ``rectificativa`` is refused, naming the accepted kind set."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="2T",
        operation=operation,
    )

    with (
        pytest.raises(AmendmentKindNotPermittedError) as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("150.00")},
            amendment_kind=FilingDeclarationKind.RECTIFICATIVA,
            reason="illegal rectificativa for a pre-boundary period",
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert exc_info.value.context is not None
    assert exc_info.value.context.get("requested_kind") == "rectificativa"
    accepted = str(exc_info.value.context.get("accepted_kinds"))
    assert "complementaria" in accepted
    assert "sustitutiva" in accepted
    assert "rectificativa" not in accepted


def test_complementaria_permitted_for_pre_boundary_liability_increase(
    repos: _Repos, *, operation: PinnedAuthorityOperation
) -> None:
    """A pre-boundary complementaria that RAISES liability is the lawful, permitted kind."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="2T",
        operation=operation,
    )

    with bundled_indexed_authority().operation() as operation:
        record = amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("150.00")},
            amendment_kind=FilingDeclarationKind.COMPLEMENTARIA,
            reason="under-reported cuota discovered in audit",
            result_disposition=_correction_disposition(
                Decimal("150.00"), Period.from_year_and_code(2024, "2T"), authority=operation
            ),
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert record.amends_filing_record_id == baseline.filing_record_id
    assert record.declaration_kind is FilingDeclarationKind.COMPLEMENTARIA


def test_complementaria_refused_for_pre_boundary_liability_decrease(
    repos: _Repos, *, operation: PinnedAuthorityOperation
) -> None:
    """A pre-boundary complementaria that LOWERS liability is refused — that
    correction is a solicitud de rectificación (LGT art. 120.3), not a
    complementaria (LGT art. 122.2)."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="2T",
        operation=operation,
    )

    with (
        pytest.raises(AmendmentComplementariaLiabilityDecreaseError) as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("40.00")},
            amendment_kind=FilingDeclarationKind.COMPLEMENTARIA,
            reason="illegal liability-decreasing complementaria",
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert exc_info.value.context is not None
    assert Decimal(str(exc_info.value.context.get("baseline_result"))) == Decimal("100")
    assert Decimal(str(exc_info.value.context.get("corrected_result"))) == Decimal("40")


def test_complementaria_kind_refused_for_post_boundary_period(
    repos: _Repos, *, operation: PinnedAuthorityOperation
) -> None:
    """M303 3T 2024 is the diseño's stated rectificativa boundary quarter;
    ``complementaria`` is no longer a permitted kind — rectificativa is the
    unified mechanism from this period onward."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="3T",
        operation=operation,
    )

    with (
        pytest.raises(AmendmentKindNotPermittedError) as exc_info,
        bundled_indexed_authority().operation() as operation,
    ):
        amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("40.00")},
            amendment_kind=FilingDeclarationKind.COMPLEMENTARIA,
            reason="illegal complementaria for a post-boundary period",
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    accepted = (
        str(exc_info.value.context.get("accepted_kinds"))
        if (exc_info.value.context is not None and exc_info.value.context)
        else ""
    )
    # The 2025 IVA manual makes the rectificativa the single correction route from this period.
    assert accepted == "rectificativa"
    assert "complementaria" not in accepted


def test_rectificativa_kind_permits_liability_decrease_post_boundary(
    repos: _Repos, *, operation: PinnedAuthorityOperation
) -> None:
    """Post-boundary, rectificativa may lawfully lower the declared result —
    the liability-decrease guard is complementaria-specific and does not fire."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="3T",
        operation=operation,
    )

    with bundled_indexed_authority().operation() as operation:
        record = amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("40.00")},
            amendment_kind=FilingDeclarationKind.RECTIFICATIVA,
            m303_rectificativa_motive=M303RectificativaMotive.RECTIFICACIONES,
            reason="lawful rectificativa lowering the declared result",
            result_disposition=_correction_disposition(
                Decimal("40.00"), Period.from_year_and_code(2024, "3T"), authority=operation
            ),
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert record.amends_filing_record_id == baseline.filing_record_id
    assert record.declaration_kind is FilingDeclarationKind.RECTIFICATIVA


def test_sustitutiva_kind_permitted_at_every_period(repos: _Repos, *, operation: PinnedAuthorityOperation) -> None:
    """sustitutiva is always in the permitted set, pre- and post-boundary."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="2T",
        operation=operation,
    )

    with bundled_indexed_authority().operation() as operation:
        record = amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("40.00")},
            amendment_kind=FilingDeclarationKind.SUSTITUTIVA,
            reason="material restatement, sustitutiva always permitted",
            result_disposition=_correction_disposition(
                Decimal("40.00"), Period.from_year_and_code(2024, "2T"), authority=operation
            ),
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert record.amends_filing_record_id == baseline.filing_record_id
    assert record.declaration_kind is FilingDeclarationKind.SUSTITUTIVA


def test_an_amendment_cannot_be_filed_as_the_original(repos: _Repos, *, operation: PinnedAuthorityOperation) -> None:
    """The original is the declaration an amendment amends, never one it files as."""
    _, _, baseline = _seed_m303_external_baseline(
        repos,
        result_casilla_value=Decimal("100.00"),
        filing_year=2024,
        period_code="2T",
        operation=operation,
    )

    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AmendmentKindNotPermittedError) as exc_info,
    ):
        amend_modelo_revision(
            ports=build_amendment_action_ports(bucket_id=_PROFILE_ID, operation=operation),
            from_filing_record_id=baseline.filing_record_id,
            overrides={_M303_RESULT_CASILLA: Decimal("150.00")},
            amendment_kind=FilingDeclarationKind.ORIGINAL,
            reason="an original is not an amendment",
            result_disposition=_correction_disposition(
                Decimal("150.00"), Period.from_year_and_code(2024, "2T"), authority=operation
            ),
            actor="operator-A",
            clock=_T4,
            operation=operation,
        )
    assert exc_info.value.context is not None
    assert exc_info.value.context.get("requested_kind") == "original"
    assert "original" not in str(exc_info.value.context.get("accepted_kinds"))
