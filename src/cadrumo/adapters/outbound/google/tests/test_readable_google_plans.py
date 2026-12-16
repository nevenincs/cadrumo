"""What the Google transport would write is the person-readable workbook, with no machine stamps.

The scenario export service builds the plan the Sheets preview inventories, and the
review builder produces the plan a review publication writes. Both are read through
this adapter's own payload and developer-metadata assembly, so the assertion is on
the requests Google would receive, not on the plan's intentions.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

import pytest

from .....application.export.google_operation import GoogleSheetsExportService
from .....application.storage.calc_sheets.engine import build_export_plan
from .....application.storage.calc_sheets.review_workbook import build_review_workbook
from .....application.storage.calc_sheets.tests.review_fixture import review_label, review_snapshot
from .....core.config import override_settings
from .....core.external_constants import OutputLanguage
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.calculations.registry.tests.published_authority import published_snapshot
from ..calc_sheets_apply import developer_metadata_pairs, plan_value_payload
from ..calc_sheets_apply_values import written_cell_values

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon


def test_scenario_export_sends_words_and_no_identity_stamps(operation: PinnedAuthorityOperation) -> None:
    snapshot = published_snapshot("130", filing_year=_YEAR, period="1T")
    engine_plan = build_export_plan(snapshot, authority=operation)
    with override_settings(cadrumo_output_language="en"):
        plan = GoogleSheetsExportService().plan(snapshot, prefill_relations=False, authority=operation)

    texts = [value for value in written_cell_values(plan_value_payload(plan)).values() if isinstance(value, str)]

    assert plan.human_presentation
    assert developer_metadata_pairs(plan) == []
    assert "Working document. It does not prove that a return was filed." in texts
    assert "Legal basis" in texts
    assert engine_plan.metadata.registry_sha not in " ".join(texts)
    assert engine_plan.metadata.engine_version not in texts
    assert not [text for text in texts if text in {binding.id for binding in snapshot.revision.bindings}]
    assert not [text for text in texts if re.search(r"\b[0-9a-f]{16,64}\b", text)]


def test_review_publication_carries_no_snapshot_digest_or_publication_stamp(
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = review_snapshot()
    plan = build_review_workbook(
        snapshot,
        publication_id=UUID(int=7),
        exported_at=datetime(_YEAR, 10, 5, tzinfo=UTC),
        label=review_label,
        language=OutputLanguage.ES,
        authority=operation,
    )

    assert developer_metadata_pairs(plan) == []
