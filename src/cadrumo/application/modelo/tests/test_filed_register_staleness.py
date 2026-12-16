"""A sealed revision goes stale against the asset register as a state of the read, never by changing."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import newest_authored_edition
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
)
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.invoice_fingerprint import InvoiceFingerprintVerdict
from ....domain.modelos.ledger_filing_snapshot import FiledRegisterState
from ....domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from ....domain.transactions.models import TransactionCatalogue
from ...actividad_asset.history import ActivityAssetHistory
from ...aggregation.ledger_filing_snapshot import stale_filed_revisions
from ...aggregation.ledger_membership import LedgerMembershipPorts
from ...aggregation.tests.ledger_source_mesh_support import (
    InMemoryTransactionCatalogueRepository,
    activity_asset_ledger_membership,
    machine_asset,
    machine_claim,
    resolve_m100,
)
from ...aggregation.tests.test_modelo_bindings_asset_disposal import disposed_asset_history
from ...ledger.stale_filing_query import read_stale_ledger_filings
from ..calculation_resolution import calculation_source_provenance_refs
from ..filed_register_reader import filed_register_reader
from .empty_borrador_revision_support import empty_borrador_revision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "28282828-2828-4828-8828-282828282828"
_OTHER_BUCKET_ID = "39393939-3939-4939-8939-393939393939"
_AT = datetime(1980, 4, 20, 12, 0, tzinfo=UTC)
_YEAR = newest_authored_edition("100")
# The disposal fixture sells in June of the year after the asset enters service.
_IN_SERVICE = date(_YEAR - 1, 1, 1)
_DISPOSAL = date(_YEAR, 6, 30)


def _work_unit(revision_id: str, *, bucket_id: str = _BUCKET_ID) -> WorkUnit:
    period = Period.from_year_and_code(_YEAR, "0A")
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=bucket_id,
            modelo="100",
            filing_year=_YEAR,
            period=period,
            revision_id=revision_id,
        ),
        bucket_id=bucket_id,
        modelo=ModeloCode("100"),
        filing_year=_YEAR,
        period=period,
        revision_id=revision_id,
        name=f"100-{_YEAR}-0A",
        created_at=_AT,
        updated_at=_AT,
    )


def _filed(
    history: ActivityAssetHistory, *, state: CalculationRevisionState, operation: PinnedAuthorityOperation
) -> tuple[WorkUnit, CalculationRevision]:
    """Calculate through the real resolver and seal what its provenance says."""
    snapshot = published_snapshot("100", filing_year=_YEAR, period="0A")
    work_unit = _work_unit(snapshot.revision.id)
    provenance = calculation_source_provenance_refs(resolve_m100(history, operation=operation).provenance)
    revision = empty_borrador_revision(work_unit, snapshot.snapshot_ref, provenance, at=_AT)
    return work_unit, revision.model_copy(update={"state": state})


def _stale(work_unit: WorkUnit, revision: CalculationRevision, register: ActivityAssetHistory):
    membership = activity_asset_ledger_membership(
        work_unit,
        register,
        InMemoryTransactionCatalogueRepository(bucket_id=_BUCKET_ID),
        modelo="100",
        period_code="0A",
    )
    return stale_filed_revisions(
        revisions={revision.calculation_revision_id: revision},
        catalogue=TransactionCatalogue(),
        register_reader=lambda _revision: membership.activity_asset_consumption,
        invoice_reader=lambda _revision: InvoiceFingerprintVerdict(),
    )


def test_a_claim_recorded_after_filing_makes_the_filed_revision_stale_without_touching_it(
    operation: PinnedAuthorityOperation,
) -> None:
    asset = machine_asset("a" * 64)
    work_unit, filed = _filed(
        ActivityAssetHistory(revisions=(asset,)), state=CalculationRevisionState.PRESENTADO, operation=operation
    )
    before = filed.model_dump()

    ((found, verdict),) = _stale(
        work_unit, filed, ActivityAssetHistory(revisions=(asset,), claims=(machine_claim(asset),))
    )

    assert found is filed
    assert filed.model_dump() == before
    assert verdict.is_stale is True
    assert verdict.register_state is FiledRegisterState.CHANGED
    assert verdict.register_change_count == 1
    assert (verdict.changed, verdict.removed) == ((), ())


def test_superseding_a_consumed_claim_after_filing_counts_both_sides(operation: PinnedAuthorityOperation) -> None:
    asset = machine_asset("a" * 64)
    original = machine_claim(asset)
    replacement = original.model_copy(update={"amount": Decimal("100.00"), "supersedes_claim_id": original.claim_id})
    work_unit, filed = _filed(
        ActivityAssetHistory(revisions=(asset,), claims=(original,)),
        state=CalculationRevisionState.PRESENTADO,
        operation=operation,
    )

    ((_, verdict),) = _stale(work_unit, filed, ActivityAssetHistory(revisions=(asset,), claims=(original, replacement)))

    assert verdict.register_state is FiledRegisterState.CHANGED
    assert verdict.register_change_count == 2


def test_an_unchanged_register_leaves_the_filed_revision_current(operation: PinnedAuthorityOperation) -> None:
    asset = machine_asset("a" * 64)
    history = ActivityAssetHistory(revisions=(asset,), claims=(machine_claim(asset),))
    work_unit, filed = _filed(history, state=CalculationRevisionState.PRESENTADO, operation=operation)

    assert _stale(work_unit, filed, history) == ()


def test_a_draft_stays_with_the_verify_gate_and_is_not_reported_here(operation: PinnedAuthorityOperation) -> None:
    asset = machine_asset("a" * 64)
    work_unit, draft = _filed(
        ActivityAssetHistory(revisions=(asset,)), state=CalculationRevisionState.BORRADOR, operation=operation
    )

    assert _stale(work_unit, draft, ActivityAssetHistory(revisions=(asset,), claims=(machine_claim(asset),))) == ()


def test_an_unreadable_register_is_reported_as_unavailable_and_not_as_drift(
    operation: PinnedAuthorityOperation,
) -> None:
    asset = machine_asset("a" * 64)
    _, filed = _filed(
        ActivityAssetHistory(revisions=(asset,)), state=CalculationRevisionState.PRESENTADO, operation=operation
    )

    ((_, verdict),) = stale_filed_revisions(
        revisions={filed.calculation_revision_id: filed},
        catalogue=TransactionCatalogue(),
        register_reader=lambda _revision: None,
        invoice_reader=lambda _revision: InvoiceFingerprintVerdict(),
    )

    assert verdict.is_stale is False
    assert verdict.register_state is FiledRegisterState.UNAVAILABLE
    assert verdict.register_change_count == 0


def test_the_status_query_carries_the_state_and_keeps_other_profiles_out(operation: PinnedAuthorityOperation) -> None:
    asset = machine_asset("a" * 64)
    claim = machine_claim(asset)
    work_unit, filed = _filed(
        ActivityAssetHistory(revisions=(asset,)), state=CalculationRevisionState.PRESENTADO, operation=operation
    )
    claimed = filed.activity_asset_consumption.model_copy(update={"claim_ids": (claim.claim_id,)})

    def read(bucket_id: str):
        return read_stale_ledger_filings(
            bucket_id=bucket_id,
            revisions={filed.calculation_revision_id: filed},
            work_units=WorkUnitCatalogue(work_units={work_unit.work_unit_id: work_unit}),
            transactions=TransactionCatalogue(),
            register_reader=lambda _revision: claimed,
            invoice_reader=lambda _revision: InvoiceFingerprintVerdict(),
        )

    (finding,) = read(_BUCKET_ID)

    assert finding.register_state is FiledRegisterState.CHANGED
    assert finding.register_change_count == 1
    assert (finding.changed_count, finding.removed_count) == (0, 0)
    assert read(_OTHER_BUCKET_ID) == ()


def test_the_reader_answers_what_was_recorded_outside_this_profile_and_none_for_an_unknown_revision(
    operation: PinnedAuthorityOperation,
) -> None:
    asset = machine_asset("a" * 64)
    work_unit, filed = _filed(
        ActivityAssetHistory(revisions=(asset,), claims=(machine_claim(asset),)),
        state=CalculationRevisionState.PRESENTADO,
        operation=operation,
    )
    unknown = _work_unit("no-such-revision")
    ports = cast("LedgerMembershipPorts", object())

    def read(unit: WorkUnit, *, bucket_id: str) -> object:
        catalogue = WorkUnitCatalogue(work_units={unit.work_unit_id: unit})
        target = filed.model_copy(update={"work_unit_id": unit.work_unit_id})
        return filed_register_reader(bucket_id=bucket_id, work_units=catalogue, ports=ports, operation=operation)(
            target
        )

    assert read(work_unit, bucket_id=_OTHER_BUCKET_ID) == filed.activity_asset_consumption
    assert read(unknown, bucket_id=_BUCKET_ID) is None


def test_a_claim_of_an_earlier_year_that_moves_a_filed_baja_makes_it_stale(operation: PinnedAuthorityOperation) -> None:
    """The gain of the disposal year goes from 897.53 to 1,200.00 with no claim of that year and no new baja revision."""
    unclaimed = disposed_asset_history(in_service=_IN_SERVICE, on=_DISPOSAL)
    claimed = disposed_asset_history(in_service=_IN_SERVICE, on=_DISPOSAL, prior_claim="1200.00")
    work_unit, filed = _filed(unclaimed, state=CalculationRevisionState.PRESENTADO, operation=operation)

    ((found, verdict),) = _stale(work_unit, filed, claimed)

    assert found is filed
    assert verdict.register_state is FiledRegisterState.CHANGED
    assert verdict.register_change_count == 1
    assert _stale(work_unit, filed, unclaimed) == ()
