"""Which of this profile's finalized declarations no longer match the live ledger.

``stale_filed_revisions`` decides whether one revision has drifted, but it is
pure over inputs a caller must assemble: the revision catalogue, the work units,
and the live transactions. :func:`read_profile_stale_filings` assembles them from
one profile's stores, and :func:`read_stale_ledger_filings` decides which
revisions belong to the profile at all. The question is the declarations' own:
the ledger is data, and no ledger read or write asks it.

The bucket filter is the part that most needs a home. A revision reaches this
code through a catalogue that is not itself bucket-scoped, so ownership is
established by joining to the work unit and comparing its bucket. Getting that
wrong shows one profile another profile's filings, which is why it is a
cross-aggregate rule rather than a display detail.

The work-unit join also supplies the only address an operator recognises: a
revision id names nothing they filed, whereas modelo, year and period do.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, NonNegativeInt

from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.modelos.calculation_revision import SEALED_REVISION_STATES
from ...domain.modelos.ledger_filing_snapshot import FiledRegisterState
from ...domain.transactions.models import TransactionCatalogue
from ..aggregation.ledger_filing_snapshot import (
    CURRENT_FINGERPRINT_FIELD_SET_VERSION,
    FiledInvoiceReader,
    FiledRegisterReader,
    stale_filed_revisions,
)
from ..ledger.business_money import read_month_totals
from .filed_register_reader import filed_invoice_reader, filed_register_reader

type StaleRevisionDetectorV1 = Callable[..., tuple[tuple[Any, Any], ...]]


if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.calculation_revision import CalculationRevision
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from ..ledger.business_money import MonthTotalsReader
    from .verification_repository_ports import VerificationRepositoryBundle


class ModeloStaleFilingV1(BaseModel):
    """One finalized filing whose ledger basis has since changed.

    Carries the natural filing address rather than only the revision id,
    because that is what an operator can act on.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    filing_year: int
    period: str
    calculation_revision_id: str
    work_unit_id: str
    changed_count: NonNegativeInt
    removed_count: NonNegativeInt
    #: Whether the comparison behind this finding spanned every tax fact this
    #: build knows can move a casilla. False means the filing was sealed under
    #: an older fingerprint field set and was compared under that set, so the
    #: counts are sound but narrower than today's. Reported, never acted on:
    #: a narrow comparison is not evidence of drift, and treating it as drift
    #: would restate every historical filing at once.
    covers_current_fact_set: bool = True
    #: The asset-register comparison, apart from the ledger counts.
    register_state: FiledRegisterState = FiledRegisterState.CURRENT
    register_change_count: NonNegativeInt = 0
    #: The comparison of the invoices the filing read, and the movements paying them.
    invoice_state: FiledRegisterState = FiledRegisterState.CURRENT
    invoice_change_count: NonNegativeInt = 0


class StaleFilingPeriodV1(Protocol):
    """The period surface this query reads."""

    @property
    def registry_token(self) -> str: ...


class StaleFilingWorkUnitV1(Protocol):
    """The work-unit surface this query reads: four fields, no more."""

    @property
    def bucket_id(self) -> str: ...

    @property
    def modelo(self) -> str: ...

    @property
    def filing_year(self) -> int: ...

    @property
    def period(self) -> StaleFilingPeriodV1: ...


class StaleFilingWorkUnitLookupV1(Protocol):
    """The catalogue surface this query reads.

    Structural rather than :class:`WorkUnitCatalogue` because the query calls
    exactly one method on it. A caller's minimal stand-in is then a legitimate
    argument rather than something that has to be waved past the type checker,
    and the real catalogue satisfies it unchanged.
    """

    def get(self, work_unit_id: str, /) -> StaleFilingWorkUnitV1 | None: ...


def read_stale_ledger_filings(
    *,
    bucket_id: str,
    revisions: Mapping[str, CalculationRevision],
    work_units: StaleFilingWorkUnitLookupV1,
    transactions: TransactionCatalogue,
    register_reader: FiledRegisterReader,
    invoice_reader: FiledInvoiceReader,
    detector: StaleRevisionDetectorV1 = stale_filed_revisions,
    fingerprints: Mapping[str, str] | None = None,
) -> tuple[ModeloStaleFilingV1, ...]:
    """Report this bucket's finalized filings that no longer match the ledger.

    A revision whose work unit is missing, or belongs to another profile, is
    excluded: the revision catalogue is not bucket-scoped, so ownership can
    only be established through the work-unit join.

    Args:
        bucket_id: The owning profile bucket.
        revisions: The calculation revisions to consider.
        work_units: The work units the revisions are addressed through.
        transactions: The live ledger the snapshots are re-evaluated against.
        register_reader: The current asset-register view of one revision.
        invoice_reader: The invoice comparison of one revision.
        detector: The staleness decision, injectable so the ownership join can
            be exercised without reproducing a drifted snapshot.
        fingerprints: Every live row's current fingerprint as the store keeps
            them; ``transactions`` then need hold only the rows of snapshots
            fingerprinted under an earlier field set.

    Returns:
        One entry per drifted filing owned by ``bucket_id``.

    Core types:
    :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
    :class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
    """
    findings: list[ModeloStaleFilingV1] = []
    for revision, verdict in detector(
        revisions=revisions,
        catalogue=transactions,
        register_reader=register_reader,
        invoice_reader=invoice_reader,
        fingerprints=fingerprints,
    ):
        work_unit = work_units.get(revision.work_unit_id)
        if work_unit is None or work_unit.bucket_id != bucket_id:
            continue
        findings.append(
            ModeloStaleFilingV1(
                modelo=work_unit.modelo,
                filing_year=work_unit.filing_year,
                period=work_unit.period.registry_token,
                calculation_revision_id=revision.calculation_revision_id,
                work_unit_id=revision.work_unit_id,
                changed_count=len(verdict.changed),
                removed_count=len(verdict.removed),
                covers_current_fact_set=verdict.covers_current_fact_set,
                register_state=verdict.register_state,
                register_change_count=verdict.register_change_count,
                invoice_state=verdict.invoice_state,
                invoice_change_count=verdict.invoice_change_count,
            )
        )
    return tuple(findings)


def read_profile_stale_filings(
    *,
    bucket_id: str,
    repositories: VerificationRepositoryBundle,
    month_totals_reader: MonthTotalsReader | None,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloStaleFilingV1, ...]:
    """Compare every sealed declaration of one profile with the ledger, register and invoices as they are.

    The store keeps every row's current fingerprint beside its month totals, so
    no row is decoded except those of a snapshot taken under an earlier field
    set, which are read by id. A profile with no sealed declaration asks its
    ledger nothing.
    """
    work_units = repositories.work_unit.load()
    revisions = {
        revision_id: revision
        for revision_id, revision in repositories.calculation.load(operation=operation).revisions.items()
        if revision.state in SEALED_REVISION_STATES
    }
    if not revisions:
        return ()
    totals = read_month_totals(month_totals_reader, None, operation=operation)
    fingerprints = None if totals is None else totals.fingerprints
    return read_stale_ledger_filings(
        bucket_id=bucket_id,
        revisions=revisions,
        work_units=work_units,
        transactions=_snapshot_rows(
            revisions,
            repositories.transaction,
            earlier_field_sets_only=fingerprints is not None,
            operation=operation,
        ),
        fingerprints=fingerprints,
        register_reader=filed_register_reader(
            bucket_id=bucket_id,
            work_units=work_units,
            ports=repositories.ledger_membership_ports,
            operation=operation,
        ),
        invoice_reader=filed_invoice_reader(
            bucket_id=bucket_id,
            work_units=work_units,
            ports=repositories.ledger_membership_ports.invoice_catalogue_read_ports,
            operation=operation,
        ),
    )


def _snapshot_rows(
    revisions: Mapping[str, CalculationRevision],
    repository: TransactionCatalogueRepositoryProtocol,
    *,
    earlier_field_sets_only: bool,
    operation: PinnedAuthorityOperation,
) -> TransactionCatalogue:
    """Read by id the rows whose fingerprints the comparison has to compute itself."""
    named = {
        row.transaction_id
        for revision in revisions.values()
        if revision.ledger_filing_snapshot is not None
        and not (
            earlier_field_sets_only
            and revision.ledger_filing_snapshot.fingerprint_field_set_version == CURRENT_FINGERPRINT_FIELD_SET_VERSION
        )
        for row in revision.ledger_filing_snapshot.rows
    }
    return repository.load_by_ids(sorted(named), operation=operation) if named else TransactionCatalogue()


__all__ = ["ModeloStaleFilingV1", "read_profile_stale_filings", "read_stale_ledger_filings"]
