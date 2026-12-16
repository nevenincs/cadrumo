"""Registry contract for codified result-disposition casilla ids."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest

from cadrumo.core.period import Period
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.result_casillas import (
    derive_result_disposition,
    result_disposition_casilla_ids,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ..conformance.registry_schema_support import committed_registry_tree

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(autouse=True)
def _pinned_generation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        yield operation


_ANY_PERIOD = Period.from_year_and_code(filing_year_envelope().horizon, "1T")
"""A positive result pays in every period, so the period this contract derives it in does not matter."""


def test_codified_result_disposition_specs_resolve_against_bundled_revisions(
    operation: PinnedAuthorityOperation,
) -> None:
    modelos, _catalogues = committed_registry_tree()

    checked_revisions: list[str] = []
    offences: list[str] = []
    for modelo in modelos:
        result_ids = result_disposition_casilla_ids(modelo.id, authority=operation)
        if result_ids is None:
            continue
        for revision_id, revision in modelo.revisions.items():
            checked_revisions.append(f"{modelo.id}:{revision_id}")
            declared_ids = {casilla.id for casilla in revision.casillas}
            revision_result_ids = tuple(casilla_id for casilla_id in result_ids if casilla_id in declared_ids)
            if not revision_result_ids:
                offences.append(
                    f"modelo {modelo.id} revision {revision_id}: none of the codified result casilla ids "
                    f"{result_ids!r} are declared by the bundled revision",
                )
                continue
            values = {casilla_id: Decimal("1") for casilla_id in revision_result_ids}
            try:
                disposition = derive_result_disposition(modelo.id, values, period=_ANY_PERIOD, authority=operation)
            except Exception as exc:
                offences.append(f"modelo {modelo.id} revision {revision_id}: resolver raised {exc!r}")
                continue
            if disposition is not ResultDisposition.INGRESO:
                offences.append(
                    f"modelo {modelo.id} revision {revision_id}: positive values across all canonical "
                    f"casilla.id keys produced {disposition!r}, expected {ResultDisposition.INGRESO!r}",
                )

    assert checked_revisions, "no bundled revisions exercised a codified result-disposition spec"
    assert not offences, "codified result-disposition casilla ids are not registry-backed:\n  " + "\n  ".join(
        offences,
    )
