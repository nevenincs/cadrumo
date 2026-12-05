"""An unstated IRPF estimation method holds back only the returns that read it.

The method decides an activity's IRPF instalment and income, so a Modelo 130
cannot be prepared without it. A Modelo 303 reads nothing of it: a profile
that left the method unanswered still creates and calculates its IVA return,
while the profile names the method as a missing answer.
"""

from __future__ import annotations

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.secure_objects_fixture import secure_objects
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    load_test_profile_record,
    replace_test_profile_record,
)
from cadrumo.application.modelo.action_errors import ModeloProfileReadinessError
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.user_profile.completeness import ESTIMATION_REGIME_PATH
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.user_profile.labels import profile_field_label
from cadrumo.domain.user_profile.values import ProfileSetupState

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from .m303_annual_ledger_support import BUCKET_ID, T0, YEAR
from .m303_m390_chain_support import bucket_id, calculate_m303_quarter, store_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

__all__ = ["bucket_id", "secure_objects"]


def _store_profile_without_the_method(secure_objects: SecureObjectRepository) -> None:
    """A completed self-employed profile whose estimation method was never stated."""
    store_profile(secure_objects)
    record = load_test_profile_record(BUCKET_ID)
    replace_test_profile_record(
        record.model_copy(
            update={"facts": tuple(fact for fact in record.facts if fact.path != ESTIMATION_REGIME_PATH)},
        ),
    )
    stored = load_test_profile_record(BUCKET_ID)
    assert stored.setup_state is ProfileSetupState.COMPLETE
    assert not any(fact.path == ESTIMATION_REGIME_PATH for fact in stored.facts)


def test_a_modelo_303_is_created_and_calculated_without_the_estimation_method(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    _store_profile_without_the_method(secure_objects)

    work_unit, result = calculate_m303_quarter(secure_objects, period="1T", operation=operation)

    assert str(work_unit.modelo) == "303"
    assert result.revision.casilla_values


def test_a_modelo_130_is_refused_naming_the_method_without_citing_it_in_the_sentence(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    _store_profile_without_the_method(secure_objects)
    period = Period.from_year_and_code(YEAR, "1T")
    revision = published_authority_operation().snapshot("130", filing_year=YEAR, period=period.registry_token).revision
    work_units = WorkUnitCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)

    with pytest.raises(ModeloProfileReadinessError) as refused:
        create_work_unit(
            bucket_id=BUCKET_ID,
            modelo="130",
            filing_year=YEAR,
            period=period,
            revision_id=revision.id,
            ports=WorkLifecyclePorts(
                work_unit_repository=work_units,
                bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
            ),
            clock=T0,
            operation=operation,
        )

    context = refused.value.context
    assert context is not None
    section, _key = ESTIMATION_REGIME_PATH.split(".", 1)
    label = profile_field_label(section, operation.profile_schema().field(ESTIMATION_REGIME_PATH))
    assert label in str(context["profile_requirements"])
    # The provisions grounding the method are a detail line, not part of the sentence.
    assert "(" not in str(context["profile_requirements"])
    assert context.get("legal_refs")
    assert len(work_units.load()) == 0
