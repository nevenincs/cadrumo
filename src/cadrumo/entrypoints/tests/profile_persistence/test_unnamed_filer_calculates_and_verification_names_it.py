"""A filer the profile does not name still has the figures worked out; verification names the gap.

The identification record's "Apellidos y nombre" enters no figure, so neither
creating nor calculating a Modelo 130 waits for it. Verification, which asks
what the export would refuse, names the surnames and name the profile lacks.
"""

from __future__ import annotations

import pytest

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    load_test_profile_record,
    replace_test_profile_record,
)
from cadrumo.application.modelo.export_content_findings import EXPORT_IDENTITY_MISSING_KEY
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import (
    FILE_FLOW_PROFILE_ID,
    T2,
    Repos,
    calculate_baseline_130_revision,
    seed_work_unit,
    verify_revision,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_NAME_PATHS = ("identity.surnames", "identity.name")


def test_a_modelo_130_calculates_without_the_filers_name_and_verification_names_it(repos: Repos) -> None:
    work_unit_repo, calculation_repo, filing_repo, verification_repo, events = repos
    record = load_test_profile_record(FILE_FLOW_PROFILE_ID)
    replace_test_profile_record(
        record.model_copy(update={"facts": tuple(fact for fact in record.facts if fact.path not in _NAME_PATHS)}),
    )

    work_unit = seed_work_unit(work_unit_repo)
    revision = calculate_baseline_130_revision(work_unit)
    report = verify_revision(
        revision.calculation_revision_id,
        revision=revision,
        work_unit=work_unit,
        work_unit_repository=work_unit_repo,
        calculation_repository=calculation_repo,
        verification_repository=verification_repo,
        bucket_event_repository=events,
        filing_repository=filing_repo,
        clock=T2,
    )

    assert revision.casilla_values
    (finding,) = [finding for finding in report.findings if finding.message_locale_key == EXPORT_IDENTITY_MISSING_KEY]
    assert finding.message_facts["profile_fields"] == ",".join(_NAME_PATHS)
