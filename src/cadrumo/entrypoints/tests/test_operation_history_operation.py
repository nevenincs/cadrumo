"""The registered operation history read, over the real journal and a real encrypted profile."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.operations.durability_router import DurabilityRoutedOperationPersistence
from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.run_index import ActiveProfileRunIndexer, OperationRunIndexStore
from cadrumo.adapters.persistence.operations.secure_references import (
    OperationSecureReferenceRepository,
    operation_secure_reference_repository,
)
from cadrumo.adapters.persistence.operations.tests.profile_operation_supervisor import (
    SupervisedProfile,
    supervised_profile,
)
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.application.operation_history.list_operation import (
    OPERATIONS_HISTORY_LIST_DEFINITION_ID,
    OPERATIONS_HISTORY_PAGE_SIZE_MAX,
    OperationHistoryCursorV1,
    OperationHistoryFilterV1,
    OperationHistoryListRequest,
    OperationHistoryRecordGap,
    OperationHistoryResultV1,
    OperationHistoryRowV1,
    build_operation_history_list_definition,
    build_operation_history_list_registration,
    read_operation_history,
)
from cadrumo.application.operation_history.run_index import UNREADABLE_OPERATION_IDS_MAX
from cadrumo.application.operations.access_resolution import OperationAccessContext, resolve_operation_access
from cadrumo.application.operations.capabilities import OperationRequestStoragePolicy
from cadrumo.application.operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.persistence.events import OperationPhaseEvent, OperationTerminalEvent
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.application.operations.persistence.leases import OperationOwnerLease, operation_conflict_scope_reference
from cadrumo.application.operations.provenance import OperationAdmissionProvenance
from cadrumo.application.operations.registry import OperationPublicDefinitionRegistrationV1
from cadrumo.application.persistence_errors import PersistenceDegradationError
from cadrumo.application.user_profile.access_contracts import ProfileAccessBinding
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import content_hash_hex
from cadrumo.core.operations import (
    OperationDurability,
    OperationEffect,
    OperationFrontendProjection,
    OperationLifecycle,
    OperationTerminalCondition,
    profile_operation_subject,
)
from cadrumo.core.paths import effective_storage_root
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo.entrypoints.operation_history_composition import (
    compose_operation_history_ports,
    index_profile_operation_history,
)
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    Availability,
    DisclosureCategory,
    OperationAccessRequest,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_NOW = datetime.now(UTC).replace(microsecond=0)
_T0 = _NOW - timedelta(days=19)
_MARKER = "history-private-marker-never-in-a-row"
_LEDGER_READS = ("list", "view", "status", "check", "history", "track", "preflight", "review")


def _composed() -> tuple[tuple[OperationDefinition, OperationPublicDefinitionRegistrationV1], ...]:
    definition = build_operation_history_list_definition(compose_operation_history_ports)
    return ((definition, build_operation_history_list_registration(definition)),)


@dataclass(frozen=True, slots=True)
class _Journal:
    """The shared journal and the exact profile's admission custody a test writes into."""

    profile_id: UUID
    operands: OperationSecureReferenceRepository

    @property
    def directory(self) -> Path:
        return effective_storage_root() / storage_location(StorageCategory.OPERATION_JOURNAL).subpath

    def provenance(
        self, identity: OperationIdentity, *, profile_id: UUID | None = None
    ) -> OperationAdmissionProvenance:
        owner = self.profile_id if profile_id is None else profile_id
        return OperationAdmissionProvenance(
            identity=identity,
            profile_binding=ProfileAccessBinding(
                profile_id=owner,
                installation_id=uuid4(),
                os_owner_id=_MARKER,
                custody_generation=1,
                dek_epoch=uuid4(),
            ),
            approved_scope=AccessScope(
                operations=frozenset({identity.definition_id}),
                actions=frozenset({AccessAction.SUBMIT}),
                disclosures=frozenset(),
                periods=None,
                allow_period_independent=True,
                allow_delegation=False,
            ),
            admitted_request=OperationAccessRequest(
                profile_id=owner,
                definition_id=identity.definition_id,
                action=AccessAction.SUBMIT,
                frontend=OperationFrontendProjection.CLI,
                periods=frozenset(),
                period_independent=True,
                destination_id=uuid4(),
            ),
            authority_generation=content_hash_hex({"publication": "history-test"}),
            request_fingerprint=content_hash_hex({"request": _MARKER}),
        )

    def admit(self, identity: OperationIdentity, *, profile_id: UUID | None = None) -> str:
        """Store this invocation's admission record in the profile's custody and name it."""
        return asyncio.run(self.operands.put(self.provenance(identity, profile_id=profile_id), written_at=_NOW))

    def identity(
        self, number: int, *, definition_id: str | None = None, subject_ref: str | None = None
    ) -> OperationIdentity:
        """The invocation identity of the ``number``-th record; it names this profile unless told otherwise.

        Each record defaults to a definition of its own: records of one definition and subject share one lease scope.
        """
        return OperationIdentity(
            operation_id=f"{number:x}".rjust(64, "0"),
            definition_id=definition_id or f"ledger.{_LEDGER_READS[number % len(_LEDGER_READS)]}",
            subject_ref=subject_ref or profile_operation_subject(str(self.profile_id)),
        )

    def write(
        self,
        identity: OperationIdentity,
        *,
        started_at: datetime,
        reference: str | None,
        state: str = "running",
        indexed: bool = True,
    ) -> None:
        """Create one real journal record at its initial revision, as a profile worker would have.

        The worker indexes each run it admits for its profile; ``indexed`` false
        leaves the record as one written before the profile had a run index.
        """
        snapshot = _snapshot(identity, started_at=started_at, reference=reference, state=state)
        lease = self.lease(identity, started_at=started_at)
        root = effective_storage_root()
        asyncio.run(OperationLeaseFilesystemRepository(storage_root=root).acquire(lease, observed_at=started_at))
        asyncio.run(OperationJournalRepository(storage_root=root).create(snapshot, lease=lease))
        if indexed:
            asyncio.run(self.indexer().admitted(snapshot))

    def lease(self, identity: OperationIdentity, *, started_at: datetime) -> OperationOwnerLease:
        """The owner lease a worker holds for ``identity`` from ``started_at``."""
        return OperationOwnerLease(
            operation_id=identity.operation_id,
            scope_ref=operation_conflict_scope_reference(
                definition_id=identity.definition_id, subject_ref=identity.subject_ref
            ),
            owner_id="b" * 64,
            token="c" * 64,
            acquired_at=started_at,
            expires_at=started_at + timedelta(hours=1),
        )

    def indexer(self) -> ActiveProfileRunIndexer:
        """The run indexer a worker of this profile journals through."""
        bucket_id = str(self.profile_id)
        return ActiveProfileRunIndexer(
            lambda: OperationRunIndexStore(
                objects=lambda: secure_object_repository_for_bucket(bucket_id), bucket_id=bucket_id
            )
        )

    def admitted(
        self, number: int, *, started_at: datetime, state: str = "running", definition_id: str | None = None
    ) -> None:
        """Write a record whose admission record this profile's custody holds and names."""
        identity = self.identity(number, definition_id=definition_id)
        self.write(identity, started_at=started_at, reference=self.admit(identity), state=state)


def _snapshot(
    identity: OperationIdentity, *, started_at: datetime, reference: str | None, state: str
) -> OperationPersistedSnapshot:
    terminal = {
        "succeeded": (OperationTerminalCondition.SUCCEEDED, OperationEffect.NONE),
        "refused": (OperationTerminalCondition.REFUSED, OperationEffect.NONE),
        "interrupted": (OperationTerminalCondition.INTERRUPTED, OperationEffect.UNKNOWN),
    }.get(state)
    updated_at = started_at + timedelta(minutes=1)
    receipt: OperationTerminalReceipt | None = None
    events: tuple[OperationPhaseEvent | OperationTerminalEvent, ...]
    if terminal is None:
        settling = state == "settling"
        lifecycle = OperationLifecycle.SETTLING if settling else OperationLifecycle.RUNNING
        effect = OperationEffect.UNKNOWN if settling else OperationEffect.NONE
        phase_code: str | None = "phase.read"
        events = (
            OperationPhaseEvent(
                identity=identity,
                revision=0,
                sequence=1,
                timestamp=updated_at,
                code="phase.read",
                phase_code="phase.read",
            ),
        )
    else:
        condition, effect = terminal
        lifecycle = OperationLifecycle.TERMINAL
        phase_code = None
        receipt = OperationTerminalReceipt(
            identity=identity,
            revision=0,
            condition=condition,
            effect=effect,
            settled_at=updated_at,
            result_ref="result:private-reference" if condition is OperationTerminalCondition.SUCCEEDED else None,
            refusal_ref="REFUSED_PROFILE_ACCESS" if condition is OperationTerminalCondition.REFUSED else None,
        )
        events = (
            OperationTerminalEvent(
                identity=identity,
                revision=0,
                sequence=1,
                timestamp=updated_at,
                code="operation.terminal",
                receipt=receipt,
            ),
        )
    return OperationPersistedSnapshot(
        identity=identity,
        definition_contract_digest="c" * 64,
        request_storage=OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL,
        request_reference="d" * 64,
        credential_free_request_json='{"request":"' + _MARKER + '"}',
        admission_provenance_reference=reference,
        revision=0,
        lifecycle=lifecycle,
        terminal_condition=None if receipt is None else receipt.condition,
        effect=effect,
        phase_code=phase_code,
        started_at=started_at,
        updated_at=updated_at,
        execution_deadline=None,
        cleanup_deadline=None,
        cancellation_requested_at=None,
        cancellation_acknowledged_at=None,
        cancellation_deferred=False,
        event_cursor=1,
        terminal_receipt=receipt,
        events=events,
    )


def _journal(profile: SupervisedProfile) -> _Journal:
    return _Journal(
        profile_id=profile.profile_id,
        operands=operation_secure_reference_repository(
            objects=secure_object_repository_for_bucket(str(profile.profile_id))
        ),
    )


def _read(
    profile: SupervisedProfile,
    *,
    limit: int = 100,
    after: OperationHistoryCursorV1 | None = None,
    language: OutputLanguage = OutputLanguage.ES,
    narrowed: OperationHistoryFilterV1 | None = None,
) -> OperationHistoryResultV1:
    return asyncio.run(
        read_operation_history(
            compose_operation_history_ports(str(profile.profile_id)),
            profile_id=profile.profile_id,
            language=language,
            limit=limit,
            after=after,
            observed_at=_NOW,
            filter=narrowed,
        )
    )


def test_an_installation_with_no_journal_has_a_genuinely_empty_history(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        empty = _read(profile)

    assert (empty.runs, empty.run_count, empty.next_cursor) == ((), 0, None)
    assert (empty.unreadable_records, empty.unverifiable_records) == (0, 0)


def test_the_profile_runs_are_listed_newest_first_with_their_state_kept_verbatim(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, started_at=_T0, state="running")
        journal.admitted(
            2, definition_id="live.notifications.latest", started_at=_T0 + timedelta(hours=1), state="settling"
        )
        journal.admitted(3, definition_id="ledger.add", started_at=_T0 + timedelta(hours=2), state="succeeded")
        journal.admitted(
            4, definition_id="auth.session.acquire", started_at=_T0 + timedelta(hours=3), state="interrupted"
        )
        journal.admitted(5, definition_id="modelo.work.verify", started_at=_T0 + timedelta(hours=4), state="refused")
        listed = _read(profile)

    assert [row.operation_id[-1] for row in listed.runs] == ["5", "4", "3", "2", "1"]
    assert listed.run_count == 5
    assert (listed.unreadable_records, listed.unverifiable_records) == (0, 0)
    by_number = {row.operation_id[-1]: row for row in listed.runs}
    assert by_number["1"].lifecycle is OperationLifecycle.RUNNING
    assert by_number["1"].phase_code == "phase.read"
    assert by_number["1"].receipt is None
    assert by_number["2"].lifecycle is OperationLifecycle.SETTLING
    assert by_number["2"].effect is OperationEffect.UNKNOWN
    assert by_number["2"].register_page == "aeat-sync"
    assert by_number["3"].register_page == "ledger"
    assert by_number["3"].receipt is not None
    assert by_number["3"].receipt.condition is OperationTerminalCondition.SUCCEEDED
    assert by_number["3"].receipt.result_stored
    assert by_number["4"].effect is OperationEffect.UNKNOWN
    assert by_number["4"].receipt is not None
    assert by_number["4"].receipt.condition is OperationTerminalCondition.INTERRUPTED
    assert by_number["4"].receipt.effect is OperationEffect.UNKNOWN
    assert by_number["5"].receipt is not None
    assert by_number["5"].receipt.refusal_ref == "REFUSED_PROFILE_ACCESS"
    assert by_number["5"].receipt.result_stored is False
    assert listed.output_language is OutputLanguage.ES
    assert (by_number["3"].name, by_number["3"].description) == (
        "Añadir un movimiento",
        "Añade a mano un movimiento a tus registros.",
    )
    assert by_number["4"].name == "Iniciar sesión en la AEAT"


def test_each_run_is_named_in_the_language_asked_and_a_retired_operation_by_nothing(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, definition_id="ledger.add", started_at=_T0, state="succeeded")
        journal.admitted(2, definition_id="synthetic.retired.read", started_at=_T0 + timedelta(hours=1))
        hungarian = _read(profile, language=OutputLanguage.HU)
        english = _read(profile, language=OutputLanguage.EN)

    by_number = {row.operation_id[-1]: row for row in hungarian.runs}
    assert hungarian.output_language is OutputLanguage.HU
    assert by_number["1"].name == "Tétel hozzáadása"
    assert {row.operation_id[-1]: row.name for row in english.runs}["1"] == "Add a movement"
    assert (by_number["2"].name, by_number["2"].description) == (None, None)
    assert by_number["2"].definition_id == "synthetic.retired.read"


def test_a_row_carries_no_request_result_or_private_reference(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, started_at=_T0, state="succeeded")
        listed = _read(profile)

    serialized = listed.model_dump_json()
    assert _MARKER not in serialized
    assert "private-reference" not in serialized
    assert str(profile.profile_id) not in serialized.replace(f'"profile_id":"{profile.profile_id}"', "")
    private_fields = {
        "subject_ref",
        "request_reference",
        "credential_free_request_json",
        "result_ref",
        "diagnostic_ref",
    }
    assert private_fields.isdisjoint(OperationHistoryRowV1.model_fields)
    assert private_fields.isdisjoint(OperationHistoryResultV1.model_fields)


def test_another_profiles_runs_are_neither_listed_nor_counted(tmp_path: Path) -> None:
    other = uuid4()
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, started_at=_T0, state="succeeded")
        # Admitted by another profile's worker: its admission record lives in that profile's own custody.
        foreign = journal.identity(2, subject_ref=profile_operation_subject(str(other)))
        journal.write(
            foreign,
            started_at=_T0 + timedelta(hours=1),
            reference=content_hash_hex(journal.provenance(foreign, profile_id=other).model_dump(mode="json")),
            indexed=False,
        )
        # A run keyed by something other than a profile, admitted by a profile this custody does not know.
        elsewhere = journal.identity(3, definition_id="workflow.run.read", subject_ref="0123456789abcdef")
        journal.write(
            elsewhere,
            started_at=_T0 + timedelta(hours=2),
            reference=content_hash_hex(journal.provenance(elsewhere, profile_id=other).model_dump(mode="json")),
            indexed=False,
        )
        listed = _read(profile)

    assert [row.operation_id[-1] for row in listed.runs] == ["1"]
    assert listed.run_count == 1
    assert (listed.unreadable_records, listed.unverifiable_records) == (0, 0)


def test_a_worker_bound_to_another_profile_refuses_to_read_the_history(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        ports = compose_operation_history_ports(str(profile.profile_id))
        with pytest.raises(ProfileAccessRefusedError) as refused:
            asyncio.run(
                read_operation_history(
                    ports,
                    profile_id=uuid4(),
                    language=OutputLanguage.EN,
                    limit=10,
                    after=None,
                    observed_at=_NOW,
                )
            )
        settled = profile.run(
            definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(uuid4())),
            payload=OperationHistoryListRequest(profile_id=uuid4(), output_language=OutputLanguage.EN),
        )

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert settled.receipt.condition is OperationTerminalCondition.REFUSED
    assert settled.receipt.result_ref is None


def test_pages_continue_from_the_cursor_without_repeating_or_skipping_a_run(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        for number in range(1, 6):
            journal.admitted(number, started_at=_T0 + timedelta(hours=number), state="succeeded")
        # Two runs begun in the same instant keep one stable order by identity.
        journal.admitted(6, started_at=_T0 + timedelta(hours=5), state="succeeded")
        first = _read(profile, limit=2)
        second = _read(profile, limit=2, after=first.next_cursor)
        third = _read(profile, limit=2, after=second.next_cursor)
        past_the_oldest = _read(profile, limit=2, after=third.runs[-1].cursor)

    pages = (first, second, third)
    assert [len(page.runs) for page in pages] == [2, 2, 2]
    assert [page.next_cursor is not None for page in pages] == [True, True, False]
    assert past_the_oldest.runs == ()
    assert past_the_oldest.next_cursor is None
    assert all(page.run_count == 6 for page in pages)
    listed = [row.operation_id[-1] for page in pages for row in page.runs]
    assert listed == ["6", "5", "4", "3", "2", "1"]
    assert first.next_cursor == first.runs[-1].cursor


@dataclass(slots=True)
class _JournalReads:
    """How often a read scanned the journal and how many records each of its journal reads named."""

    scans: int = 0
    loaded: int = 0


def _read_counting(profile: SupervisedProfile, *, limit: int) -> tuple[OperationHistoryResultV1, _JournalReads]:
    ports = compose_operation_history_ports(str(profile.profile_id))
    reads = _JournalReads()

    async def journal_ids() -> tuple[str, ...]:
        reads.scans += 1
        return await ports.journal_ids()

    async def load_many(
        operation_ids: Sequence[str],
    ) -> tuple[OperationPersistedSnapshot | OperationHistoryRecordGap, ...]:
        reads.loaded += len(operation_ids)
        return await ports.load_many(operation_ids)

    result = asyncio.run(
        read_operation_history(
            replace(ports, journal_ids=journal_ids, load_many=load_many),
            profile_id=profile.profile_id,
            language=OutputLanguage.ES,
            limit=limit,
            after=None,
            observed_at=_NOW,
        )
    )
    return result, reads


def test_a_page_reads_only_the_records_it_lists_whatever_the_journal_holds(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        _read(profile)
        for number in range(1, 9):
            journal.admitted(number, started_at=_T0 + timedelta(hours=number), state="succeeded")
        page, reads = _read_counting(profile, limit=3)

    assert _numbers(page) == [8, 7, 6]
    assert page.run_count == 8
    assert page.next_cursor == page.runs[-1].cursor
    assert (reads.scans, reads.loaded) == (0, 3)


def test_runs_recorded_before_the_profile_had_an_index_are_indexed_by_its_first_read_alone(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        for number in range(1, 6):
            identity = journal.identity(number)
            journal.write(
                identity,
                started_at=_T0 + timedelta(hours=number),
                reference=journal.admit(identity),
                state="refused" if number == 2 else "succeeded",
                indexed=False,
            )
        first, first_reads = _read_counting(profile, limit=2)
        second, second_reads = _read_counting(profile, limit=2)
        refused = _read(profile, narrowed=OperationHistoryFilterV1(outcome=OperationTerminalCondition.REFUSED))

    assert _numbers(first) == _numbers(second) == [5, 4]
    assert first.run_count == second.run_count == 5
    assert first_reads.scans == 1
    assert (second_reads.scans, second_reads.loaded) == (0, 2)
    assert _numbers(refused) == [2]


def test_opening_the_profile_indexes_its_earlier_runs_so_the_first_read_scans_nothing(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        for number in range(1, 4):
            identity = journal.identity(number)
            journal.write(
                identity,
                started_at=_T0 + timedelta(hours=number),
                reference=journal.admit(identity),
                state="succeeded",
                indexed=False,
            )
        index_profile_operation_history(str(profile.profile_id))
        index_profile_operation_history(str(profile.profile_id))
        first, reads = _read_counting(profile, limit=2)

    assert _numbers(first) == [3, 2]
    assert first.run_count == 3
    assert (reads.scans, reads.loaded) == (0, 2)


def test_a_run_that_settled_where_its_worker_could_not_index_it_is_listed_with_its_outcome(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        _read(profile)
        identity = journal.identity(1)
        reference = journal.admit(identity)
        # Indexed while it ran; its settlement then reached the journal alone.
        asyncio.run(
            journal.indexer().admitted(_snapshot(identity, started_at=_T0, reference=reference, state="running"))
        )
        journal.write(identity, started_at=_T0, reference=reference, state="succeeded", indexed=False)
        succeeded = OperationHistoryFilterV1(outcome=OperationTerminalCondition.SUCCEEDED)
        listed = _read(profile, narrowed=succeeded)
        again, reads = _read_counting(profile, limit=5)

    assert _numbers(listed) == [1]
    assert listed.run_count == 1
    assert listed.runs[0].receipt is not None
    # The outcome was recorded by the first read, so the next one reads only its page.
    assert (reads.scans, reads.loaded) == (0, 1)
    assert _numbers(again) == [1]


def test_a_settled_run_is_indexed_with_its_outcome_by_the_worker_that_settles_it(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        _read(profile)
        identity = journal.identity(1)
        reference = journal.admit(identity)
        journal.write(identity, started_at=_T0, reference=reference, state="succeeded", indexed=False)
        asyncio.run(
            journal.indexer().admitted(_snapshot(identity, started_at=_T0, reference=reference, state="running"))
        )
        asyncio.run(
            journal.indexer().settled(_snapshot(identity, started_at=_T0, reference=reference, state="succeeded"))
        )
        listed, reads = _read_counting(profile, limit=5)
        refused = _read(profile, narrowed=OperationHistoryFilterV1(outcome=OperationTerminalCondition.REFUSED))

    assert _numbers(listed) == [1]
    assert (reads.scans, reads.loaded) == (0, 1)
    assert (refused.runs, refused.run_count) == ((), 0)


def test_an_indexed_run_whose_record_is_gone_is_passed_over_and_a_damaged_one_is_counted(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        _read(profile)
        for number in range(1, 5):
            journal.admitted(number, started_at=_T0 + timedelta(hours=number), state="succeeded")
        (journal.directory / f"{journal.identity(4).operation_id}.json").unlink()
        (journal.directory / f"{journal.identity(2).operation_id}.json").write_text("{damaged", encoding="utf-8")
        first = _read(profile, limit=2)

    assert _numbers(first) == [3, 1]
    assert first.unreadable_records == 1
    assert first.unreadable_operation_ids == (journal.identity(2).operation_id,)
    assert first.next_cursor is None


def test_a_run_is_indexed_before_its_record_and_withdrawn_when_the_record_is_not_created(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        _read(profile)
        root = effective_storage_root()
        durable = OperationJournalRepository(storage_root=root)
        leases = OperationLeaseFilesystemRepository(storage_root=root)
        persistence = DurabilityRoutedOperationPersistence(
            journal=durable,
            event_stream=durable,
            reader=durable,
            leases=leases,
            operands=journal.operands,
            run_index=journal.indexer(),
        )
        kept = journal.identity(1)
        created = _snapshot(kept, started_at=_T0, reference=journal.admit(kept), state="succeeded")
        asyncio.run(leases.acquire(journal.lease(kept, started_at=_T0), observed_at=_T0))
        asyncio.run(persistence.create(created, lease=journal.lease(kept, started_at=_T0)))
        refused = journal.identity(2)
        # No lease is held for this run, so the journal refuses its record.
        with pytest.raises(RepositoryError):
            asyncio.run(
                persistence.create(
                    _snapshot(refused, started_at=_T0, reference=journal.admit(refused), state="succeeded"),
                    lease=journal.lease(refused, started_at=_T0),
                )
            )
        listed, reads = _read_counting(profile, limit=5)

    assert _numbers(listed) == [1]
    assert listed.run_count == 1
    assert (reads.scans, reads.loaded) == (0, 1)


def _filtered_journal(profile: SupervisedProfile) -> None:
    """Twelve runs a day apart: ledger, AEAT and profile pages, settled three ways, one still running."""
    journal = _journal(profile)
    plan = (
        ("ledger.add", "succeeded"),
        ("live.notifications.latest", "refused"),
        ("user-profile.patch", "succeeded"),
        ("ledger.list", "interrupted"),
        ("live.census.capture", "succeeded"),
        ("ledger.view", "running"),
    ) * 2
    for number, (definition_id, state) in enumerate(plan, start=1):
        journal.admitted(
            number,
            definition_id=f"{definition_id}" if number <= 6 else f"{definition_id}.again",
            started_at=_T0 + timedelta(days=number),
            state=state,
        )


def _numbers(page: OperationHistoryResultV1) -> list[int]:
    return [int(row.operation_id, 16) for row in page.runs]


def test_a_filter_narrows_the_runs_by_page_outcome_and_start_and_pages_within_them(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        _filtered_journal(profile)
        everything = _read(profile)
        on_ledger = _read(profile, narrowed=OperationHistoryFilterV1(page="ledger"))
        refused = _read(profile, narrowed=OperationHistoryFilterV1(outcome=OperationTerminalCondition.REFUSED))
        started = _read(
            profile,
            narrowed=OperationHistoryFilterV1(
                started_from=_T0 + timedelta(days=3), started_before=_T0 + timedelta(days=6)
            ),
        )
        combined = OperationHistoryFilterV1(
            page="ledger", outcome=OperationTerminalCondition.SUCCEEDED, started_before=_T0 + timedelta(days=12)
        )
        first = _read(profile, limit=1, narrowed=combined)
        second = _read(profile, limit=1, after=first.next_cursor, narrowed=combined)
        nowhere = _read(profile, narrowed=OperationHistoryFilterV1(page="calendar"))

    assert everything.run_count == 12
    assert everything.register_pages == ("aeat-sync", "ledger", "profile")
    assert _numbers(on_ledger) == [12, 10, 7, 6, 4, 1]
    assert on_ledger.run_count == 6
    assert {row.register_page for row in on_ledger.runs} == {"ledger"}
    # The pages to pick from stay the profile's own, whatever the filter keeps.
    assert on_ledger.register_pages == everything.register_pages
    assert _numbers(refused) == [8, 2]
    # A run still going has not settled with any outcome.
    assert all(row.receipt is not None for row in refused.runs)
    # The start bound is inclusive and the end bound exclusive.
    assert _numbers(started) == [5, 4, 3]
    assert (_numbers(first), _numbers(second)) == ([7], [1])
    assert first.run_count == second.run_count == 2
    assert first.next_cursor is not None
    assert second.next_cursor is None
    # A filter that keeps nothing is an empty page of a history that is not empty.
    assert (nowhere.runs, nowhere.run_count) == ((), 0)
    assert nowhere.register_pages == everything.register_pages


def test_the_registered_read_carries_the_filter_to_the_page(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        _filtered_journal(profile)
        settled = profile.run(
            definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile.profile_id)),
            # As the window sends it, over the wire.
            payload=OperationHistoryListRequest.model_validate_json(
                json.dumps(
                    {
                        "profile_id": str(profile.profile_id),
                        "output_language": "es",
                        "filter": {"page": "aeat-sync", "outcome": "succeeded"},
                    }
                )
            ),
        )
        page = profile.result(settled, OperationHistoryResultV1)

    assert _numbers(page) == [11, 5]
    assert page.run_count == 2
    assert page.register_pages == ("aeat-sync", "ledger", "profile")


def test_an_unreadable_record_is_counted_and_never_makes_the_history_look_empty(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.directory.mkdir(parents=True, exist_ok=True)
        (journal.directory / f"{'9' * 64}.json").write_text("{not a journal record", encoding="utf-8")
        only_damage = _read(profile)
        journal.admitted(1, started_at=_T0, state="succeeded")
        both = _read(profile)

    assert only_damage.runs == ()
    assert only_damage.run_count == 0
    assert only_damage.unreadable_records == 1
    assert [row.operation_id[-1] for row in both.runs] == ["1"]
    assert both.unreadable_records == 1
    assert only_damage.unreadable_operation_ids == both.unreadable_operation_ids == ("9" * 64,)


def test_more_unreadable_records_than_the_bound_are_all_counted_and_the_first_named_in_order(tmp_path: Path) -> None:
    damaged = [f"{number:064x}" for number in range(1, UNREADABLE_OPERATION_IDS_MAX + 3)]
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.directory.mkdir(parents=True, exist_ok=True)
        for operation_id in damaged:
            (journal.directory / f"{operation_id}.json").write_text("{damaged", encoding="utf-8")
        listed = _read(profile)

    assert listed.unreadable_records == len(damaged)
    assert listed.unreadable_operation_ids == tuple(damaged[:UNREADABLE_OPERATION_IDS_MAX])


def test_a_run_that_names_this_profile_without_proof_is_counted_as_unverifiable(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, started_at=_T0, state="succeeded")
        # Names this profile and holds no admission reference at all.
        journal.write(journal.identity(2), started_at=_T0 + timedelta(hours=1), reference=None)
        # Names this profile; its admission record is not in this profile's custody.
        journal.write(journal.identity(3), started_at=_T0 + timedelta(hours=2), reference="e" * 64)
        # Its admission record is held but names another invocation.
        journal.write(
            journal.identity(4),
            started_at=_T0 + timedelta(hours=3),
            reference=journal.admit(journal.identity(0xF)),
        )
        # Its admission record is held and names a different profile.
        journal.write(
            journal.identity(5),
            started_at=_T0 + timedelta(hours=4),
            reference=journal.admit(journal.identity(5), profile_id=uuid4()),
        )
        listed = _read(profile)

    assert [row.operation_id[-1] for row in listed.runs] == ["1"]
    assert listed.unverifiable_records == 4
    assert listed.unreadable_records == 0


def test_a_journal_that_cannot_be_scanned_refuses_instead_of_reading_as_empty(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.directory.parent.mkdir(parents=True, exist_ok=True)
        journal.directory.write_text("not a directory", encoding="utf-8")
        with pytest.raises(PersistenceDegradationError):
            _read(profile)


def test_the_registered_read_settles_with_no_effect_and_projects_the_page(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        journal = _journal(profile)
        journal.admitted(1, started_at=_T0, state="settling")
        journal.admitted(2, started_at=_T0 + timedelta(hours=1), state="succeeded")
        settled = profile.run(
            definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile.profile_id)),
            payload=OperationHistoryListRequest(
                profile_id=profile.profile_id, output_language=OutputLanguage.CA, limit=1
            ),
        )
        page = profile.result(settled, OperationHistoryResultV1)

    assert settled.receipt.condition is OperationTerminalCondition.SUCCEEDED
    assert settled.receipt.effect is OperationEffect.NONE
    assert page.profile_id == profile.profile_id
    assert page.output_language is OutputLanguage.CA
    assert [row.operation_id[-1] for row in page.runs] == ["2"]
    assert page.run_count == 2
    assert page.next_cursor == page.runs[0].cursor


def test_the_history_read_is_ephemeral_so_listing_adds_no_run_to_the_journal() -> None:
    contract = build_operation_history_list_registration(
        build_operation_history_list_definition(compose_operation_history_ports)
    ).contract

    assert contract.durability is OperationDurability.EPHEMERAL
    assert contract.permitted_effects == frozenset({OperationEffect.NONE})


def test_access_is_the_signed_in_profile_own_period_independent_read(tmp_path: Path) -> None:
    with supervised_profile(tmp_path / "profile", _composed()) as profile:
        request = OperationRequest(
            definition_id=OPERATIONS_HISTORY_LIST_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile.profile_id)),
            payload=OperationHistoryListRequest(profile_id=profile.profile_id, output_language=OutputLanguage.EN),
        )
        context = OperationAccessContext(
            profile_id=profile.profile_id,
            destination_id=uuid4(),
            action=AccessAction.RESULT,
            frontend=OperationFrontendProjection.CLI,
            contract=profile.registry.lookup_public_contract(OPERATIONS_HISTORY_LIST_DEFINITION_ID),
            published_authority=Availability.AVAILABLE,
        )
        resolved = resolve_operation_access(registry=profile.registry, request=request, context=context)
        with pytest.raises(ProfileAccessRefusedError) as foreign:
            resolve_operation_access(
                registry=profile.registry, request=request, context=replace(context, profile_id=uuid4())
            )

    assert resolved.request.period_independent
    assert not resolved.policy.requires_all_periods
    assert {item.category for item in resolved.policy.disclosures} == {DisclosureCategory.PROFILE_VALUES}
    assert foreign.value.reason is AccessDenialCode.PROFILE_MISMATCH


@pytest.mark.parametrize(
    "fields",
    (
        {"limit": 0},
        {"limit": OPERATIONS_HISTORY_PAGE_SIZE_MAX + 1},
        {"limit": "5"},
        {"after": {"started_at": _T0.replace(tzinfo=None).isoformat(), "operation_id": "a" * 64}},
        {"after": {"started_at": _T0.isoformat(), "operation_id": "short"}},
        {"include": "payloads"},
        {"output_language": "xx"},
        {"output_language": None},
        {"filter": {"page": ""}},
        {"filter": {"page": "Ledger"}},
        {"filter": {"page": "x" * 65}},
        {"filter": {"outcome": "pending"}},
        {"filter": {"started_from": _T0.replace(tzinfo=None).isoformat()}},
        {"filter": {"started_from": _T0.isoformat(), "started_before": _T0.isoformat()}},
        {"filter": {"definition_id": "ledger.add"}},
    ),
)
def test_the_request_is_strict_and_bounded(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        OperationHistoryListRequest.model_validate({"profile_id": uuid4(), "output_language": "es", **fields})


def test_the_result_refuses_a_page_that_is_out_of_order_or_larger_than_the_profile_history() -> None:
    row = OperationHistoryRowV1(
        operation_id="a" * 64,
        definition_id="ledger.list",
        name="Movimientos",
        description="Lista los movimientos de tus registros.",
        register_page="ledger",
        started_at=_T0,
        updated_at=_T0,
        lifecycle=OperationLifecycle.RUNNING,
        effect=OperationEffect.NONE,
        phase_code=None,
        cancellation_requested=False,
        receipt=None,
    )
    older = row.model_copy(update={"operation_id": "b" * 64, "started_at": _T0 - timedelta(hours=1)})
    fields = {
        "profile_id": uuid4(),
        "output_language": OutputLanguage.ES,
        "observed_at": _NOW,
        "next_cursor": None,
        "unreadable_records": 0,
        "unverifiable_records": 0,
    }

    OperationHistoryResultV1.model_validate({**fields, "runs": (row, older), "run_count": 2})
    with pytest.raises(ValidationError):
        OperationHistoryResultV1.model_validate({**fields, "runs": (older, row), "run_count": 2})
    with pytest.raises(ValidationError):
        OperationHistoryResultV1.model_validate({**fields, "runs": (row, older), "run_count": 1})
    with pytest.raises(ValidationError):
        OperationHistoryResultV1.model_validate({**fields, "runs": (row,), "run_count": 2, "next_cursor": older.cursor})


@pytest.mark.parametrize(
    ("count", "named", "admitted"),
    (
        (3, ("a" * 64, "b" * 64), True),
        (1, ("a" * 64, "b" * 64), False),
        (2, ("b" * 64, "a" * 64), False),
        (2, ("a" * 64, "a" * 64), False),
    ),
    ids=("fewer_than_counted", "more_than_counted", "out_of_order", "repeated"),
)
def test_the_result_names_unreadable_records_once_in_order_and_never_more_than_it_counts(
    count: int, named: tuple[str, ...], admitted: bool
) -> None:
    fields = {
        "profile_id": uuid4(),
        "output_language": OutputLanguage.ES,
        "observed_at": _NOW,
        "runs": (),
        "run_count": 0,
        "next_cursor": None,
        "unreadable_records": count,
        "unreadable_operation_ids": named,
        "unverifiable_records": 0,
    }
    if admitted:
        assert OperationHistoryResultV1.model_validate(fields).unreadable_operation_ids == named
        return
    with pytest.raises(ValidationError, match="unreadable records"):
        OperationHistoryResultV1.model_validate(fields)


def test_a_row_is_worded_by_both_its_name_and_its_description_or_by_neither() -> None:
    row = {
        "operation_id": "a" * 64,
        "definition_id": "ledger.list",
        "register_page": "ledger",
        "started_at": _T0,
        "updated_at": _T0,
        "lifecycle": OperationLifecycle.RUNNING,
        "effect": OperationEffect.NONE,
        "phase_code": None,
        "cancellation_requested": False,
        "receipt": None,
    }

    OperationHistoryRowV1.model_validate({**row, "name": None, "description": None})
    with pytest.raises(ValidationError):
        OperationHistoryRowV1.model_validate({**row, "name": "Movimientos", "description": None})
    with pytest.raises(ValidationError):
        OperationHistoryRowV1.model_validate({**row, "name": None, "description": "Lista los movimientos."})
