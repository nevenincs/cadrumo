"""Real-behavior tests for the encrypted reconciliation-record store.

The reconciliation detail no longer rides in the ``MODELO_RECONCILED``
bucket-event payload. It is persisted as a
:class:`~application.modelo.ModeloReconciliationRecord` in the
``AUDIT``-class profile-scoped
:data:`~adapters.persistence.storage.MODELO_RECONCILIATION_RECORDS_NAMESPACE`
namespace, co-written with the slim event in one SQL unit of work.

Two properties of that store are correctness risks in encrypted storage rather
than matters of effort, so each carries a gate here rather than a review:

* The object key must admit N reconciliations per work unit without collapsing
  them, and must admit the runs that carry no persisted calculation revision at
  all. A key that silently collapsed runs would destroy exactly the history the
  store exists to preserve.
* The record and the event must land together. A crash between them would
  desynchronise the event log from the detail store.

Every test drives the real stack: real
:class:`~cadrumo.adapters.persistence.storage.tests.ephemeral_bucket_session.EphemeralBucketSession`, real per-bucket SQLite,
real serializer, real production write and read paths. No doubles.
"""

from __future__ import annotations

import json
import textwrap
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from .....application.modelo.reconciliation import (
    ModeloReconciliationCommand,
    PreparedModeloReconciliation,
)
from .....application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from .....application.modelo.reconciliation_records import (
    ModeloReconciliationAdvisory,
    ModeloReconciliationDiff,
    ModeloReconciliationDiffKind,
    ModeloReconciliationRecord,
    ModeloReconciliationVerdict,
    count_modelo_reconciliations,
    list_modelo_reconciliations,
    page_modelo_reconciliations,
)
from .....application.workflow.persistence import workflow_state_repository
from .....core.period import Period
from .....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID
from .....domain.buckets.event import BucketEventType
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.schema_references import RegistrySnapshotRef
from .....tests.inventory import FIXTURES_DIR
from ....inbound.justificante.parser import parse_justificante
from ...storage.errors import SecureObjectRevisionConflictError
from ...storage.secure_object_namespaces import MODELO_RECONCILIATION_RECORDS_NAMESPACE
from ...storage.tests.active_profile_isolated_backend_fixture import (
    active_profile_isolated_backend_fixture,
)
from ..buckets import BucketEventHistoryRepository
from ..modelo_reconciliation import (
    ModeloReconciliationRecordRepository,
    adopt_modelo_reconciliation_routes,
    modelo_reconciliation_record_key,
)
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from .published_authority_support import published_authority_operation
from .reconciliation_persist_support import (
    modelo_reconcile,
    persist_receipt_matching_revision,
    persist_work_unit,
    reconcile_parsed_justificante,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

MODELO_130_FIXTURE = FIXTURES_DIR / "justificantes" / "modelo_130_2026Q1.pdf"
# Modelo 111 declares the casilla its receipt total reconciles against.
MODELO_111_FIXTURE = FIXTURES_DIR / "justificantes" / "modelo_111_2026Q1.pdf"
_PROFILE_ID = "11111111-1111-4111-8111-111111111111"
_WORK_UNIT_TIMESTAMP = datetime(2026, 5, 28, 13, 30, 0, tzinfo=UTC)
_RECONCILED_AT = datetime(2026, 6, 1, 9, 15, 30, tzinfo=UTC)


# Seeded through a detached WorkflowState, never a repository read: the
# capsule publishes by an atomic no-replace rename onto ``buckets/<profile-id>``,
# which a workflow-state repository construction would otherwise materialise
# first and collide with.
_isolated_backend = active_profile_isolated_backend_fixture(
    bucket_id=_PROFILE_ID,
    profile_overrides={"identity.tax_id": "00000000T"},
)


def _active_bucket_id() -> str:
    bucket_id = workflow_state_repository().load().active_profile_bucket_id()
    assert bucket_id is not None
    return bucket_id


def _seed_work_unit(*, modelo: str = "130", filing_year: int = 2026, period: str = "1T") -> str:
    bucket_id = _active_bucket_id()
    typed_period = Period.from_year_and_code(filing_year, period)
    # The law-determined revision id, never a fabricated pin: the snapshot
    # resolver asserts the work unit's stored revision equals the one the law
    # selects, so a fabricated pin diverts reconcile into a snapshot_unavailable
    # advisory instead of reaching the branch under test.
    revision_id = (
        published_authority_operation()
        .snapshot(modelo, filing_year=filing_year, period=typed_period.registry_token)
        .revision.id
    )
    return persist_work_unit(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=period,
        revision_id=revision_id,
        timestamp=_WORK_UNIT_TIMESTAMP,
    )


def _seed_calculated_work_unit(*, authority: PinnedAuthorityOperation) -> str:
    """Seed the receipt's work unit with a saved calculation its printed total compares equal with."""
    receipt = parse_justificante(MODELO_111_FIXTURE, authority=authority)
    work_unit_id = _seed_work_unit(
        modelo=receipt.modelo,
        filing_year=int(receipt.period.filing_year),
        period=receipt.period.registry_token,
    )
    work_unit = WorkUnitCatalogueRepository().load().get(work_unit_id)
    assert work_unit is not None
    persist_receipt_matching_revision(
        work_unit, receipt, operation=published_authority_operation(), clock=_WORK_UNIT_TIMESTAMP
    )
    return work_unit_id


def _registry_snapshot_ref_for_work_unit(work_unit_id: str) -> RegistrySnapshotRef:
    work_unit = WorkUnitCatalogueRepository().load().get(work_unit_id)
    assert work_unit is not None
    return RegistrySnapshotRef(
        modelo=work_unit.modelo,
        revision_id=work_unit.revision_id,
        modelo_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    )


def _reconcile(work_unit_id: str, *, operation: PinnedAuthorityOperation) -> None:
    modelo_reconcile(
        ModeloReconciliationCommand(
            work_unit_id=work_unit_id,
            source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
            source_path=MODELO_111_FIXTURE,
            actor="tester",
        ),
        operation=operation,
    )


def _fully_populated_record(
    *,
    work_unit_id: str,
    bucket_event_id: str,
    reconciled_at: datetime = _RECONCILED_AT,
) -> ModeloReconciliationRecord:
    """Build a record with EVERY defaultable field set to a non-default value.

    A save-drops-field regression is invisible when the fixture leaves a
    defaultable field at its default, because the reload re-defaults it and the
    equality still holds. So every default here is displaced: ``source_ref`` is
    non-empty, both containers carry real entries, the diff's ``diff_kind`` is
    the non-default ``CASILLA``, both of its value strings and both of its
    grounding tuples are populated, and the advisory's ``context`` mapping is
    non-empty.
    """
    return ModeloReconciliationRecord(
        bucket_event_id=bucket_event_id,
        bucket_id=_active_bucket_id(),
        work_unit_id=work_unit_id,
        registry_snapshot_ref=_registry_snapshot_ref_for_work_unit(work_unit_id),
        source_kind=ModeloReconciliationEvidenceKind.DECLARATION,
        source_ref="/operator/evidence/modelo-100-2024-declaracion.pdf",
        source_pdf_sha256="d" * 64,
        verdict=ModeloReconciliationVerdict.MISMATCHES,
        diffs=(
            ModeloReconciliationDiff(
                field_name="0604",
                work_unit_value=f"{Decimal('1234.56'):.2f}",
                evidence_value=f"{Decimal('1200.00'):.2f}",
                kind="casilla_value_mismatch",
                diff_kind=ModeloReconciliationDiffKind.CASILLA,
                legal_refs=("ley-35-2006:art-79", "ley-35-2006:art-80"),
                source_refs=("aeat-dr-100-2024-dictionary",),
            ),
            ModeloReconciliationDiff(
                field_name="total_ingresar",
                work_unit_value=f"{Decimal('500.00'):.2f}",
                evidence_value=f"{Decimal('999.99'):.2f}",
                kind="total_ingresar_mismatch",
                diff_kind=ModeloReconciliationDiffKind.TOTAL,
                legal_refs=("rd-439-2007:art-110",),
                source_refs=("aeat-dr-131-2024",),
            ),
        ),
        advisories=(
            ModeloReconciliationAdvisory(
                code="totals_not_reconciled",
                message="filed totals were not reconciled against the computed result",
                context={"reason": "no_persisted_revision", "modelo": "100"},
            ),
        ),
        actor="operator",
        reconciled_at=reconciled_at,
    )


def test_record_roundtrips_with_every_defaultable_field_populated_non_default() -> None:
    """A fully populated record survives save -> load with strict equality.

    Real encryption, real SQLite, real serializer. Strict equality across the
    boundary is the assertion: a field silently dropped on write, or re-defaulted
    on read, breaks it.
    """
    work_unit_id = _seed_work_unit()
    record = _fully_populated_record(work_unit_id=work_unit_id, bucket_event_id="e" * 64)
    repository = ModeloReconciliationRecordRepository()

    repository.save(record)
    loaded = repository.load(
        modelo_reconciliation_record_key(work_unit_id=work_unit_id, bucket_event_id="e" * 64),
    )

    assert loaded == record
    assert loaded is not None
    # Spelled out so a wholesale-equality pass over two identically-defaulted
    # models could not be mistaken for evidence that the containers survived.
    assert len(loaded.diffs) == 2
    assert loaded.diffs[0].legal_refs == ("ley-35-2006:art-79", "ley-35-2006:art-80")
    assert loaded.diffs[0].diff_kind is ModeloReconciliationDiffKind.CASILLA
    assert len(loaded.advisories) == 1
    assert loaded.advisories[0].context == {"reason": "no_persisted_revision", "modelo": "100"}
    assert loaded.source_ref.endswith("modelo-100-2024-declaracion.pdf")
    assert loaded.source_pdf_sha256 == "d" * 64


def test_record_requires_the_canonical_registry_snapshot_reference() -> None:
    work_unit_id = _seed_work_unit()
    record = _fully_populated_record(work_unit_id=work_unit_id, bucket_event_id="7" * 64)
    payload = record.model_dump()
    del payload["registry_snapshot_ref"]

    with pytest.raises(ValidationError, match="registry_snapshot_ref"):
        ModeloReconciliationRecord.model_validate(payload)


def test_anti_tautology_stored_payload_with_a_deleted_field_refuses_on_load() -> None:
    """Deleting a field from the stored payload makes the read refuse.

    The proof that the roundtrip above is not tautological. The record is
    re-persisted through the production encryption path with one required field
    removed from the envelope's payload; the strict model must refuse it. The
    positive control re-persists the SAME bytes unmodified and loads cleanly, so
    a refusal caused by the mutation procedure itself rather than by the missing
    field could not be mistaken for the property under test.
    """
    work_unit_id = _seed_work_unit()
    record = _fully_populated_record(work_unit_id=work_unit_id, bucket_event_id="f" * 64)
    repository = ModeloReconciliationRecordRepository()
    objects = repository.secure_object_repository
    prepared = repository.to_secure_object_write(record)
    key = prepared.object_key

    def _persist(envelope_bytes: bytes) -> None:
        objects.save(
            namespace=MODELO_RECONCILIATION_RECORDS_NAMESPACE.namespace,
            object_key=key,
            classification=MODELO_RECONCILIATION_RECORDS_NAMESPACE.sensitivity,
            schema_version=MODELO_RECONCILIATION_RECORDS_NAMESPACE.schema_version,
            written_at=prepared.written_at,
            payload=envelope_bytes,
        )

    # Positive control: the untouched bytes load back to the same record.
    _persist(prepared.payload)
    assert repository.load(key) == record

    envelope = json.loads(prepared.payload.decode("utf-8"))
    del envelope["payload"]["verdict"]
    _persist(json.dumps(envelope).encode("utf-8"))

    with pytest.raises(ValidationError):
        repository.load(key)


def test_a_record_stored_before_its_source_digest_was_carried_still_loads() -> None:
    """A stored payload without ``source_pdf_sha256`` reads back with the digest absent.

    Records persisted before the digest was carried hold no such key; they stay
    readable under the same schema version instead of refusing, and report no
    digest rather than inventing one.
    """
    work_unit_id = _seed_work_unit()
    record = _fully_populated_record(work_unit_id=work_unit_id, bucket_event_id="c" * 64)
    repository = ModeloReconciliationRecordRepository()
    objects = repository.secure_object_repository
    prepared = repository.to_secure_object_write(record)
    envelope = json.loads(prepared.payload.decode("utf-8"))
    assert envelope["payload"]["source_pdf_sha256"] == "d" * 64
    del envelope["payload"]["source_pdf_sha256"]

    objects.save(
        namespace=MODELO_RECONCILIATION_RECORDS_NAMESPACE.namespace,
        object_key=prepared.object_key,
        classification=MODELO_RECONCILIATION_RECORDS_NAMESPACE.sensitivity,
        schema_version=MODELO_RECONCILIATION_RECORDS_NAMESPACE.schema_version,
        written_at=prepared.written_at,
        payload=json.dumps(envelope).encode("utf-8"),
    )
    loaded = repository.load(prepared.object_key)

    assert loaded is not None
    assert loaded.source_pdf_sha256 is None
    assert loaded == record.model_copy(update={"source_pdf_sha256": None})


def test_n_records_for_one_work_unit_persist_distinctly_and_all_read_back() -> None:
    """Several reconciliations of ONE work unit keep separate rows.

    The key derives from the co-written bucket event id, so distinct runs key
    distinctly. A key that collapsed them (a work-unit-only key, or one derived
    from a revision) would leave one row here.
    """
    work_unit_id = _seed_work_unit()
    repository = ModeloReconciliationRecordRepository()
    event_ids = ["a" * 64, "b" * 64, "c" * 64]

    for offset, event_id in enumerate(event_ids):
        repository.save(
            _fully_populated_record(
                work_unit_id=work_unit_id,
                bucket_event_id=event_id,
                reconciled_at=_RECONCILED_AT + timedelta(minutes=offset),
            ),
        )

    keys = {modelo_reconciliation_record_key(work_unit_id=work_unit_id, bucket_event_id=e) for e in event_ids}
    assert len(keys) == 3
    stored = tuple(repository.iter_records())
    assert {record.bucket_event_id for record in stored} == set(event_ids)

    with bundled_indexed_authority().operation() as operation:
        entries = list_modelo_reconciliations(
            bucket_id=_active_bucket_id(),
            operation=operation,
            work_unit_id=work_unit_id,
        )
    assert [entry.event_id for entry in entries] == event_ids


def test_repeated_reconciliation_of_one_work_unit_records_every_run(
    operation: PinnedAuthorityOperation,
) -> None:
    """End-to-end: three real reconciliations of one work unit list as three.

    Drives the production verb rather than the repository, so it gates the key
    as the write path actually composes it.
    """
    work_unit_id = _seed_calculated_work_unit(authority=operation)

    _reconcile(work_unit_id, operation=operation)
    _reconcile(work_unit_id, operation=operation)
    _reconcile(work_unit_id, operation=operation)

    with bundled_indexed_authority().operation() as operation:
        entries = list_modelo_reconciliations(
            bucket_id=_active_bucket_id(),
            operation=operation,
            work_unit_id=work_unit_id,
        )

    assert len(entries) == 3
    assert len({entry.event_id for entry in entries}) == 3
    assert [entry.reconciled_at for entry in entries] == sorted(entry.reconciled_at for entry in entries)


def test_history_pages_newest_first_by_profile_and_by_work_unit_with_their_totals(
    operation: PinnedAuthorityOperation,
) -> None:
    """Real reconciliations page from their keyed lookups; each lookup's total is the store's own count.

    A store whose records lost their lookups is refused until adoption gives
    them back, and adopting twice changes nothing.
    """
    BucketEventHistoryRepository().secure_object_repository.adopt_row_layout()
    unit_a = _seed_calculated_work_unit(authority=operation)
    unit_b = _seed_work_unit()
    for unit in (unit_a, unit_b, unit_a, unit_b, unit_a):
        _reconcile(unit, operation=operation)
    bucket_id = _active_bucket_id()

    def listing(work_unit_id: str | None) -> list[str]:
        served: list[str] = []
        before: int | None = None
        while page := page_modelo_reconciliations(
            bucket_id=bucket_id, work_unit_id=work_unit_id, before_route_id=before, limit=2
        ):
            served.extend(entry.event_id for _route_id, entry in page)
            before = page[-1][0]
        return served

    with bundled_indexed_authority().operation() as reading:
        written = [entry.event_id for entry in list_modelo_reconciliations(bucket_id=bucket_id, operation=reading)]
        by_unit = {
            unit: [
                entry.event_id
                for entry in list_modelo_reconciliations(bucket_id=bucket_id, operation=reading, work_unit_id=unit)
            ]
            for unit in (unit_a, unit_b)
        }
    pages = {None: listing(None), unit_a: listing(unit_a), unit_b: listing(unit_b)}
    totals = {scope: count_modelo_reconciliations(bucket_id=bucket_id, work_unit_id=scope) for scope in pages}

    repository = ModeloReconciliationRecordRepository()
    with repository.secure_object_repository.engine.begin() as connection:
        connection.execute(text("DELETE FROM secure_object_route"))
    with pytest.raises(ProfileStoreNeedsUpgradeError):
        count_modelo_reconciliations(bucket_id=bucket_id, work_unit_id=None)
    adopt_modelo_reconciliation_routes(repository, bucket_id)
    adopt_modelo_reconciliation_routes(repository, bucket_id)

    assert pages[None] == written[::-1]
    assert pages[unit_a] == by_unit[unit_a][::-1]
    assert pages[unit_b] == by_unit[unit_b][::-1]
    assert totals == {None: 5, unit_a: 3, unit_b: 2}
    assert count_modelo_reconciliations(bucket_id=bucket_id, work_unit_id=unit_a) == 3
    assert sorted(listing(None)) == sorted(written)


def test_reconciliation_with_no_persisted_revision_still_persists_and_reads_back(
    operation: PinnedAuthorityOperation,
) -> None:
    """A run that has no calculation revision at all is storable.

    Modelo 131 declares a ``reconciliation_total_casilla_ids`` map, so with no
    persisted revision the receipt-total reconcile emits exactly
    ``no_persisted_revision`` and still produces a report. A receipt naming
    another taxpayer is a real identity disagreement, so the run is reported as
    ``mismatches`` rather than refused for the missing calculation. The store
    must hold that run: this is the case a revision-derived key could not have
    stored, which is why the key derives from none.
    """
    work_unit_id = _seed_work_unit(modelo="131", filing_year=2024, period="1T")
    receipt = parse_justificante(MODELO_130_FIXTURE, authority=operation).model_copy(
        update={
            "modelo": "131",
            "ejercicio": "2024",
            "period": Period.from_year_and_code(2024, "1T"),
            "tax_id": "00000001R",
            "total_a_ingresar": Decimal("500.00"),
            "total_a_devolver": None,
        },
    )

    work_unit = WorkUnitCatalogueRepository().load().get(work_unit_id)
    assert work_unit is not None
    report = reconcile_parsed_justificante(
        work_unit=work_unit,
        source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
        source_ref="test://m131-no-revision",
        actor="operator",
        justificante=receipt,
        operation=operation,
    )

    assert report.verdict is ModeloReconciliationVerdict.MISMATCHES
    assert report.calculation_revision_id is None
    assert "no_persisted_revision" in {
        advisory.context.get("reason") for advisory in report.advisories if advisory.code == "totals_not_reconciled"
    }
    with bundled_indexed_authority().operation() as operation:
        entries = list_modelo_reconciliations(
            bucket_id=_active_bucket_id(),
            operation=operation,
            work_unit_id=work_unit_id,
        )
    assert len(entries) == 1
    stored = tuple(ModeloReconciliationRecordRepository().iter_records())
    assert len(stored) == 1
    advisory_reasons = {advisory.context.get("reason") for advisory in stored[0].advisories}
    assert "no_persisted_revision" in advisory_reasons
    assert entries[0].advisories == stored[0].advisories


def test_grounded_diffs_survive_the_persist_and_read_back_cycle() -> None:
    """Stored grounding reaches the read API, never re-derived from the registry."""
    work_unit_id = _seed_work_unit()
    record = _fully_populated_record(work_unit_id=work_unit_id, bucket_event_id="d" * 64)
    ModeloReconciliationRecordRepository().save(record)

    with bundled_indexed_authority().operation() as operation:
        entries = list_modelo_reconciliations(
            bucket_id=_active_bucket_id(),
            operation=operation,
            work_unit_id=work_unit_id,
        )

    assert len(entries) == 1
    entry = entries[0]
    assert entry.diff_count == 2
    assert entry.diffs == record.diffs
    assert "ley-35-2006:art-79" in entry.diffs[0].legal_refs
    assert entry.diffs[0].source_refs == ("aeat-dr-100-2024-dictionary",)


def test_finalise_reconciliation_issues_exactly_one_atomic_persistence_call() -> None:
    """The write path hands BOTH writes to one atomic persistence call.

    The companion runtime test below proves that a batch rolls back as a unit.
    The application owns the one-call composition through its persistence port;
    the adapter owns the concrete ``save_many`` batch. Keeping that boundary
    explicit prevents the application from reaching through the port to a
    storage implementation while still refusing a split event/record write.
    The composition is gated structurally, by reading the source of the
    function that performs it: exactly one ``persist_with_event`` call carrying
    both objects. Splitting it into two sequential calls reopens the
    desynchronisation window and reds this test, which a rollback test alone
    does not.
    """
    import ast
    import inspect

    source = inspect.getsource(PreparedModeloReconciliation.persist)
    tree = ast.parse(textwrap.dedent(source))
    atomic_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "persist_with_event"
    ]

    assert len(atomic_calls) == 1, "the record and event must use ONE atomic persistence call, not two"
    (atomic_call,) = atomic_calls
    assert len(atomic_call.args) == 2
    assert {keyword.arg for keyword in atomic_call.keywords} == set()


def test_a_failed_write_in_the_batch_rolls_the_whole_batch_back(
    operation: PinnedAuthorityOperation,
) -> None:
    """A failure on the record write rolls the co-written event write back.

    The runtime half of the atomicity proof: because both writes go to one
    :meth:`~adapters.persistence.storage.SecureObjectRepository.save_many` they
    share a single session scope. Here the record write carries an absent-row
    compare-and-swap guard against a key that already exists, which fails INSIDE
    that session; the event-catalogue write queued ahead of it must not survive.
    """
    work_unit_id = _seed_calculated_work_unit(authority=operation)
    _reconcile(work_unit_id, operation=operation)

    catalogue_repo = BucketEventHistoryRepository()
    objects = catalogue_repo.secure_object_repository
    record_repo = ModeloReconciliationRecordRepository(objects=objects)
    stored = tuple(record_repo.iter_records())
    assert len(stored) == 1
    existing = stored[0]

    catalogue = catalogue_repo.load()
    events_before = catalogue.for_bucket(
        _active_bucket_id(),
        event_types=(BucketEventType.MODELO_RECONCILED,),
    )
    assert len(events_before) == 1

    from .....domain.buckets.event import BucketEvent, BucketEventObjectType, derive_bucket_event_id
    from .....domain.buckets.event_repository import append_bucket_event

    second_at = _RECONCILED_AT + timedelta(hours=1)
    payload = {"work_unit_id": work_unit_id, "verdict": ModeloReconciliationVerdict.MATCHES.value, "diffs": "0"}
    second_event = BucketEvent(
        event_id=derive_bucket_event_id(
            bucket_id=_active_bucket_id(),
            event_type=BucketEventType.MODELO_RECONCILED,
            occurred_at=second_at,
            actor="tester",
            object_type=BucketEventObjectType.WORK_UNIT,
            object_id=work_unit_id,
            payload=payload,
        ),
        bucket_id=_active_bucket_id(),
        event_type=BucketEventType.MODELO_RECONCILED,
        occurred_at=second_at,
        actor="tester",
        object_type=BucketEventObjectType.WORK_UNIT,
        object_id=work_unit_id,
        payload_version=1,
        payload=payload,
    )
    advanced_catalogue = append_bucket_event(catalogue, second_event)

    # The record write addresses the row that already exists while asserting it
    # is absent, so it raises after the catalogue write has been applied in the
    # same session.
    doomed_record_write = record_repo.to_secure_object_write(
        existing,
        expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID,
    )

    with pytest.raises(SecureObjectRevisionConflictError):
        objects.save_many(
            (
                catalogue_repo.to_secure_object_write(advanced_catalogue),
                doomed_record_write,
            ),
        )

    events_after = (
        BucketEventHistoryRepository()
        .load()
        .for_bucket(
            _active_bucket_id(),
            event_types=(BucketEventType.MODELO_RECONCILED,),
        )
    )
    assert len(events_after) == 1
    assert {event.event_id for event in events_after} == {event.event_id for event in events_before}


def test_repository_binds_the_registered_namespace_contract() -> None:
    """The repository restates no namespace constant of its own.

    Sensitivity, schema version and namespace all read off the registered
    definition, so the registry-wide schema-lineage gate (which binds every
    registered namespace to the from-birth durability floor and a complete
    upgrade chain) governs this store too rather than being sidestepped by a
    local literal.
    """
    definition = MODELO_RECONCILIATION_RECORDS_NAMESPACE

    assert ModeloReconciliationRecordRepository.namespace == definition.namespace
    assert ModeloReconciliationRecordRepository.schema_version == definition.schema_version
    assert ModeloReconciliationRecordRepository.sensitivity is definition.sensitivity
    assert ModeloReconciliationRecordRepository.payload_type is ModeloReconciliationRecord
