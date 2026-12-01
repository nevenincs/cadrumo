"""Verification of a filer the stored profile names raises no identity finding.

Over a real encrypted bucket and the bundled authority, the export identity
rule verification asks reads the same stored profile the export reads; a
profile stating the tax id, surnames and name leaves nothing for it to name.
"""

from __future__ import annotations

import pytest

from cadrumo.application.modelo.export_content_findings import EXPORT_IDENTITY_MISSING_KEY
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import (
    T2,
    Repos,
    calculate_baseline_130_revision,
    seed_work_unit,
    verify_revision,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_verification_of_a_filer_the_profile_names_finds_no_identity_gap(repos: Repos) -> None:
    work_unit_repo, calculation_repo, filing_repo, verification_repo, events = repos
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

    assert [finding for finding in report.findings if finding.message_locale_key == EXPORT_IDENTITY_MISSING_KEY] == []
