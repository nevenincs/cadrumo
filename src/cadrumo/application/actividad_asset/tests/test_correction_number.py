"""A correction's number is the backend's: left out it follows the superseded revision, stated it must agree."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from cadrumo.application.actividad_asset.activity_asset_contracts import ActivityAssetCorrectRequest
from cadrumo.application.actividad_asset.activity_asset_executors import admitted_creation, assigned_correction
from cadrumo.application.actividad_asset.operation_dtos import (
    ActivityAssetCorrectionRevisionSnapshot,
    ActivityAssetRevisionSnapshot,
)
from cadrumo.domain.renta.actividad_asset.election import ActivityAssetAmortizationElection, AmortizationMethod
from cadrumo.domain.renta.actividad_asset.errors import ActividadAssetValidationError
from cadrumo.domain.renta.actividad_asset.lifecycle import ActivityAssetRevision

from .test_register import NAME, register_operations, register_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _request_json(first_id: str, *, number: int | None) -> str:
    base = ActivityAssetCorrectionRevisionSnapshot.from_domain(register_revision())
    document = json.loads(
        ActivityAssetCorrectRequest(
            profile_id=uuid4(),
            revision=base.model_copy(update={"supersedes_revision_id": first_id, "revision_number": 2}),
        ).model_dump_json(),
    )
    if number is None:
        del document["revision"]["revision_number"]
    else:
        document["revision"]["revision_number"] = number
    return json.dumps(document)


def test_a_correction_without_a_number_is_numbered_after_the_revision_it_supersedes() -> None:
    operations, _ = register_operations()
    first = operations.create(register_revision(), NAME).revisions[-1]
    snapshot = ActivityAssetCorrectRequest.model_validate_json(_request_json(first.revision_id, number=None)).revision

    revision = assigned_correction(operations, snapshot)

    assert snapshot.revision_number is None
    assert revision.revision_number == 2
    assert revision.supersedes_revision_id == first.revision_id


def test_a_retry_after_the_correction_applied_rebuilds_the_same_revision_and_writes_nothing() -> None:
    operations, repository = register_operations()
    first = operations.create(register_revision(), NAME).revisions[-1]
    snapshot = ActivityAssetCorrectRequest.model_validate_json(_request_json(first.revision_id, number=None)).revision
    operations.correct(assigned_correction(operations, snapshot))
    before = repository.history

    operations.correct(assigned_correction(operations, snapshot))

    assert repository.history == before


def test_a_stated_number_that_disagrees_is_refused_and_one_that_agrees_is_taken() -> None:
    operations, _ = register_operations()
    first = operations.create(register_revision(), NAME).revisions[-1]
    wrong = ActivityAssetCorrectRequest.model_validate_json(_request_json(first.revision_id, number=5)).revision
    right = ActivityAssetCorrectRequest.model_validate_json(_request_json(first.revision_id, number=2)).revision

    with pytest.raises(ActividadAssetValidationError, match="correction_must_supersede_current"):
        operations.correct(assigned_correction(operations, wrong))
    operations.correct(assigned_correction(operations, right))

    assert operations.inspect("laptop-1")[-1].revision_number == 2


def test_a_correction_that_supersedes_nothing_known_is_refused() -> None:
    operations, _ = register_operations()
    operations.create(register_revision(), NAME)
    snapshot = ActivityAssetCorrectRequest.model_validate_json(_request_json("f" * 64, number=None)).revision

    with pytest.raises(ActividadAssetValidationError, match="correction_must_supersede_current"):
        assigned_correction(operations, snapshot)


def _with_coefficient(revision: ActivityAssetRevision, coefficient: str) -> ActivityAssetRevision:
    election = ActivityAssetAmortizationElection.model_validate(
        {**revision.amortization.model_dump(), "linear_coefficient": Decimal(coefficient)}
    )
    return ActivityAssetRevision.model_validate({**revision.model_dump(), "amortization": election})


def test_a_new_element_whose_coefficient_is_left_out_is_refused_and_one_that_states_it_is_admitted() -> None:
    unstated = ActivityAssetRevisionSnapshot.from_domain(register_revision())
    stated = ActivityAssetRevisionSnapshot.from_domain(_with_coefficient(register_revision(), "0.2"))

    revision, admission_faults = admitted_creation(unstated)
    operations, _ = register_operations()
    with pytest.raises(ActividadAssetValidationError, match="election_requires_fact"):
        operations.create(revision, NAME, admission_faults=admission_faults)
    admitted, no_faults = admitted_creation(stated)
    assert no_faults == ()
    assert admitted.amortization.linear_coefficient == Decimal("0.2")


def test_a_correction_keeping_an_election_recorded_without_a_coefficient_is_admitted() -> None:
    operations, _ = register_operations()
    first = operations.create(register_revision(), NAME).revisions[-1]
    snapshot = ActivityAssetCorrectRequest.model_validate_json(_request_json(first.revision_id, number=None)).revision

    assert assigned_correction(operations, snapshot).amortization == first.amortization


def test_a_correction_that_changes_the_election_must_state_its_coefficient() -> None:
    operations, _ = register_operations()
    first = operations.create(register_revision(method=AmortizationMethod.CONSTANT_PERCENTAGE), NAME).revisions[-1]
    update = {"supersedes_revision_id": first.revision_id, "revision_number": None}
    unstated = ActivityAssetCorrectionRevisionSnapshot.from_domain(register_revision()).model_copy(update=update)
    stated = ActivityAssetCorrectionRevisionSnapshot.from_domain(
        _with_coefficient(register_revision(), "0.2")
    ).model_copy(update=update)

    with pytest.raises(ActividadAssetValidationError, match="election_requires_fact"):
        assigned_correction(operations, unstated)
    assert assigned_correction(operations, stated).amortization.linear_coefficient == Decimal("0.2")
