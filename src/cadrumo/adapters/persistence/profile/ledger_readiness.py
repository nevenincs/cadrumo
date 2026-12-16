"""Stored ledger readiness outcomes per checked period, and the change record that tells when they went stale.

A period's readiness check reads every invoice, the profile record, the usage
ratios and the period's movements, so running it on each summary is slow. Its
outcome is kept here: the report the check served, encrypted under the
profile's key, and beside it in plain tables the codes of its issues and what
it was computed from. A reader trusts a stored outcome only while nothing it
was computed from has moved.

The non-ledger inputs are named by one digest the caller computes. The ledger
is followed through its store's change counter: every write of the
transaction repository records, in its own transaction, the counter after it,
how many steps it took and the filing months it touched, or no months when it
may reach any period (a row naming an invoice, or a write whose months cannot
be told). An outcome stays current through writes that touched none of its
period's months, and only while those records account for every step of the
counter since the outcome was computed; any step they do not explain makes
it stale.

The outcomes are read and written through the profile's
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy import delete, func, insert, select

from ....application.ledger.readiness_outcomes import IssueCode, LedgerChanges, StoredReadiness
from ....core.secure_object_write import SecureObjectRevisionAssertion, SecureObjectWrite
from ..storage.secure_object_namespaces import (
    INVOICE_CATALOGUE_NAMESPACE,
    LEDGER_READINESS_REPORT_NAMESPACE,
    TRANSACTION_CATALOGUE_NAMESPACE,
    USAGE_RATIO_PROFILE_NAMESPACE,
)
from ..storage.sql.secure_object_writes import namespace_revision_id, read_namespace_generation, routed_lookups_held
from ..storage.sql.tables import ledger_change_table, ledger_readiness_issue_table, ledger_readiness_period_table
from .invoices import invoice_citing_lookup

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from ..storage.sql.secure_objects import SecureObjectRepository
    from .ledger_month_totals import MonthDelta

_LEDGER: Final = TRANSACTION_CATALOGUE_NAMESPACE.namespace
_REPORTS: Final = LEDGER_READINESS_REPORT_NAMESPACE.namespace
_CHANGE = ledger_change_table
_PERIOD = ledger_readiness_period_table
_ISSUE = ledger_readiness_issue_table


def record_ledger_change(
    session: Connection, bucket_id: str, delta: MonthDelta | None, touched_ids: Sequence[str], *, steps: int
) -> None:
    """Record, inside a ledger write's own transaction, the counter it reached and the months it touched.

    The write may reach any period, and records no months, when its months
    cannot be told or a row it writes, replaces or removes names an invoice
    or is named by one.
    """
    cited = bool(touched_ids) and bool(
        routed_lookups_held(
            session, INVOICE_CATALOGUE_NAMESPACE.namespace, [invoice_citing_lookup(row) for row in touched_ids]
        )
    )
    months = None if delta is None or delta.linked or cited else ",".join(sorted(delta.months))
    session.execute(
        insert(_CHANGE).values(
            bucket_id=bucket_id,
            ledger_generation=read_namespace_generation(session, _LEDGER),
            increments=steps,
            months=months,
        )
    )


def report_object_key(bucket_id: str, period: str) -> str:
    """Return the storage key of one period's stored readiness report."""
    return f"ledger-readiness:{bucket_id}:{period}"


class LedgerReadinessStore:
    """The stored readiness outcomes of one bucket, over its secure-object repository."""

    def __init__(
        self, objects: SecureObjectRepository, bucket_id: str, *, layouts_ready: Sequence[Callable[[], None]] = ()
    ) -> None:
        """Bind the store to ``bucket_id``'s outcomes in ``objects``.

        ``layouts_ready`` are the checks that refuse a ledger or invoice store
        awaiting its upgrade; a kept outcome is not served from a store its
        own reads would refuse.
        """
        self._objects = objects
        self._bucket_id = bucket_id
        self._layouts_ready = tuple(layouts_ready)

    def ledger_generation(self) -> int:
        """Return the transaction store's change counter now, refusing a store that awaits its upgrade."""
        for ready in self._layouts_ready:
            ready()
        with self._objects.guarded_session_scope() as session:
            return read_namespace_generation(session, _LEDGER)

    def input_revisions(self) -> tuple[tuple[str, str], ...]:
        """Return the invoice and usage-ratio stores, each paired with its revision now."""
        return tuple(
            (namespace, self._objects.namespace_revision(namespace))
            for namespace in (INVOICE_CATALOGUE_NAMESPACE.namespace, USAGE_RATIO_PROFILE_NAMESPACE.namespace)
        )

    def sources_revision(self, generation: int, revisions: Iterable[tuple[str, str]]) -> tuple[str, str]:
        """Return the ledger and invoice store revisions at counter ``generation`` and ``revisions``."""
        return namespace_revision_id(_LEDGER, generation), dict(revisions)[INVOICE_CATALOGUE_NAMESPACE.namespace]

    def stored(self, periods: Iterable[str]) -> dict[str, StoredReadiness]:
        """Return what each of ``periods`` that has a stored outcome was computed from."""
        wanted = sorted(set(periods))
        if not wanted:
            return {}
        with self._objects.guarded_session_scope() as session:
            rows = session.execute(
                select(_PERIOD.c.period, _PERIOD.c.inputs, _PERIOD.c.ledger_generation, _PERIOD.c.checked_count).where(
                    _PERIOD.c.bucket_id == self._bucket_id, _PERIOD.c.period.in_(wanted)
                )
            ).all()
        return {
            str(period): StoredReadiness(str(inputs), int(generation), int(checked))
            for period, inputs, generation, checked in rows
        }

    def stored_periods(self) -> tuple[str, ...]:
        """Return every period this bucket has a stored outcome for."""
        with self._objects.guarded_session_scope() as session:
            return tuple(
                str(period)
                for period in session.execute(
                    select(_PERIOD.c.period).where(_PERIOD.c.bucket_id == self._bucket_id).order_by(_PERIOD.c.period)
                ).scalars()
            )

    def changes_since(self, generation: int, current: int) -> LedgerChanges:
        """Return the recorded ledger writes after counter ``generation`` up to ``current``."""
        if current == generation:
            return LedgerChanges(explained=True, months=frozenset())
        with self._objects.guarded_session_scope() as session:
            # Counter steps are counted over every bucket's records: the counter is the namespace's, not the bucket's.
            steps = session.execute(
                select(func.coalesce(func.sum(_CHANGE.c.increments), 0)).where(
                    _CHANGE.c.ledger_generation > generation, _CHANGE.c.ledger_generation <= current
                )
            ).scalar_one()
            touched = session.execute(
                select(_CHANGE.c.months).where(
                    _CHANGE.c.bucket_id == self._bucket_id,
                    _CHANGE.c.ledger_generation > generation,
                    _CHANGE.c.ledger_generation <= current,
                )
            ).scalars()
            months: set[str] | None = set()
            for recorded in touched:
                if recorded is None:
                    months = None
                    break
                months.update(month for month in str(recorded).split(",") if month)
        return LedgerChanges(
            explained=int(steps) == current - generation, months=None if months is None else frozenset(months)
        )

    def issue_codes(self, period: str) -> tuple[IssueCode, ...]:
        """Return the codes of ``period``'s stored issues, in their report's order."""
        with self._objects.guarded_session_scope() as session:
            rows = session.execute(
                select(_ISSUE.c.anchor, _ISSUE.c.reason, _ISSUE.c.invoice_id)
                .where(_ISSUE.c.bucket_id == self._bucket_id, _ISSUE.c.period == period)
                .order_by(_ISSUE.c.ordinal)
            ).all()
        return tuple(IssueCode(str(anchor), str(reason), invoice_id) for anchor, reason, invoice_id in rows)

    def report_payload(self, period: str) -> bytes | None:
        """Return ``period``'s stored report as the bytes it was stored as, or ``None`` when none is stored."""
        records = self._objects.load_many_current(
            _REPORTS,
            (report_object_key(self._bucket_id, period),),
            expected_class=LEDGER_READINESS_REPORT_NAMESPACE.sensitivity,
            current_version=LEDGER_READINESS_REPORT_NAMESPACE.schema_version,
            refuse_legacy=_refuse_legacy,
        )
        return next((bytes(record.payload) for record in records), None)

    def store(
        self,
        period: str,
        *,
        stored: StoredReadiness,
        issues: Sequence[IssueCode],
        report: bytes,
        revisions: Iterable[tuple[str, str]],
    ) -> bool:
        """Store ``period``'s outcome, unless the ledger or any of ``revisions`` moved since it was computed.

        ``revisions`` pairs each other namespace the outcome was read from with
        the revision it was read at. The report and its plain codes commit in
        one transaction, asserted against those revisions and the ledger's
        counter, so an outcome is never stored over newer state. Returns
        whether it was stored.
        """
        from ..storage.errors import SecureObjectRevisionConflictError

        assertions = tuple(
            SecureObjectRevisionAssertion(
                namespace=namespace, object_key="readiness-input", expected_revision_id=revision, whole_namespace=True
            )
            for namespace, revision in (
                (_LEDGER, namespace_revision_id(_LEDGER, stored.ledger_generation)),
                *revisions,
            )
        )

        def write_codes(session: Connection) -> None:
            scope = (_PERIOD.c.bucket_id == self._bucket_id, _PERIOD.c.period == period)
            session.execute(delete(_PERIOD).where(*scope))
            session.execute(delete(_ISSUE).where(_ISSUE.c.bucket_id == self._bucket_id, _ISSUE.c.period == period))
            session.execute(
                insert(_PERIOD).values(
                    bucket_id=self._bucket_id,
                    period=period,
                    inputs=stored.inputs,
                    ledger_generation=stored.ledger_generation,
                    checked_count=stored.checked_count,
                )
            )
            if issues:
                session.execute(
                    insert(_ISSUE),
                    [
                        {
                            "bucket_id": self._bucket_id,
                            "period": period,
                            "ordinal": ordinal,
                            "anchor": issue.anchor,
                            "reason": issue.reason,
                            "invoice_id": issue.invoice_id,
                        }
                        for ordinal, issue in enumerate(issues)
                    ],
                )
            # Records no stored outcome predates any longer are no longer read.
            oldest = session.execute(select(func.min(_PERIOD.c.ledger_generation))).scalar_one()
            if oldest is not None:
                session.execute(delete(_CHANGE).where(_CHANGE.c.ledger_generation <= int(oldest)))

        try:
            self._objects.apply_batch(
                (
                    SecureObjectWrite(
                        namespace=_REPORTS,
                        object_key=report_object_key(self._bucket_id, period),
                        classification=LEDGER_READINESS_REPORT_NAMESPACE.sensitivity,
                        schema_version=LEDGER_READINESS_REPORT_NAMESPACE.schema_version,
                        written_at=datetime.now(UTC),
                        payload=report,
                    ),
                ),
                assertions=assertions,
                update_routing=write_codes,
            )
        except SecureObjectRevisionConflictError:
            return False
        return True


def _refuse_legacy(_object_keys: tuple[str, ...]) -> None:
    from ....domain.transactions.errors import LedgerStorageError

    raise LedgerStorageError(
        "a stored ledger readiness report cannot be read",
        context={"repository": "ledger_readiness", "operation": "decode"},
    )


__all__ = [
    "LedgerReadinessStore",
    "record_ledger_change",
    "report_object_key",
]
