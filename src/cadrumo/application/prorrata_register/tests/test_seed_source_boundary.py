"""A carried seed's recovered source coordinate is validated against the operation reading it."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.form_codes import form_for_role
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.ids import RevisionId
from ....domain.calculations.registry.prorrata_register_catalogue import (
    carried_prior_definitiva_prorrata_provenance,
    general_prorrata_register_regime,
)
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_selected_for
from ....domain.prorrata_register.register import ProrrataRegisterEntry
from ..seed import ProrrataPriorDefinitivaSeed, _seed_source
from ..settlement import PRORRATA_PORCENTAJE_CASILLA

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_EJERCICIO = _HORIZON - 1
_REVISION: RevisionId = revision_selected_for("303", _EJERCICIO, "4T").id


def _seed(*, source_modelo: str, authority: GovernedFactSource) -> ProrrataPriorDefinitivaSeed:
    entry = ProrrataRegisterEntry(
        ejercicio=_EJERCICIO + 1,
        regime=general_prorrata_register_regime(authority=authority),
        especial_transition=None,
        sector_id=None,
        provisional_percentage=Decimal(60),
        provisional_provenance=carried_prior_definitiva_prorrata_provenance(authority=authority),
        source_observation_ref=f"{source_modelo}:{_EJERCICIO}:4T",
        source_registry_snapshot_refs=(
            RegistrySnapshotRef(modelo=source_modelo, revision_id=_REVISION, modelo_year=_EJERCICIO, period="4T"),
        ),
    )
    return ProrrataPriorDefinitivaSeed(
        entry=entry,
        source_modelo=source_modelo,
        source_filing_year=_EJERCICIO,
        source_period="4T",
        source_casilla_id=PRORRATA_PORCENTAJE_CASILLA,
        stamped_revision_id=_REVISION,
    )


def test_a_source_modelo_the_registry_does_not_name_is_refused(*, operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(ValueError, match="unsupported prior settlement source modelo"):
        _seed_source(_seed(source_modelo="999", authority=operation), operation=operation)


def test_a_periodic_source_modelo_is_recovered(*, operation: PinnedAuthorityOperation) -> None:
    periodic = form_for_role("iva.periodic", authority=operation)

    source = _seed_source(_seed(source_modelo=periodic, authority=operation), operation=operation)

    assert source.source_modelo == periodic
    assert source.percentage == Decimal(60)
