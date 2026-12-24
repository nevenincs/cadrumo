"""Tests for bulk filed-declaration capture report models."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Never, cast, override

import pytest

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ....core.casilla_value_kind import CasillaValueKind
from ....core.filed_history_discovery_signal import FiledHistoryDiscoverySignal
from ....core.logging import flush_logging
from ....core.observed_header_fact import ObservedHeaderFact
from ....core.operations import OperationEffect
from ....core.period import Period
from ....core.time.clock import today_madrid
from ....domain.buckets.event import BucketEvent
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.modelos.filing_kind_evidence import SubmittedFileFilingKindMarker
from ...auth.certificate_secret_backend import CertificateSecretBackendFactory
from ...auth.operator_scope_ports import OperatorScopePorts
from ...auth.protocols import BrowserSessionFactoryPort
from ...storage.sync_runs.records import SyncRunRecord
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..errors import (
    LiveApplicationError,
    LiveIvaSurfaceTimeoutError,
)
from ..filed_bulk_capture_operation import bulk_capture_effect
from ..filed_capture_queries import (
    await_filed_register_walk,
    filed_data_capture_failure_row,
    list_filed_data_bulk,
)
from ..filed_data import BulkFiledDataListingReport
from ..filed_data_capture import (
    capture_filed_data,
    capture_filed_data_bulk,
    capture_source_filed_data,
)
from ..filed_data_ports import (
    FiledDataCapturePort,
    FiledEffectGuard,
    FiledRegisterDeclarationProtocol,
)
from ..filed_history_discovery import (
    FiledHistoryDiscoveryPair,
    FiledHistoryDiscoveryReport,
    FiledHistoryOnboardingRun,
)
from ..filed_history_pull import filed_history_pair_outcomes, pull_filed_history
from ..filed_observation_ports import (
    FiledObservationArtefactProtocol,
    FiledObservationPersistencePorts,
    FiledObservedCasillaProtocol,
)
from ..filed_register_ledger import FiledRegisterLedger
from ..iva_remote_state_ports import IvaRemoteStatePort
from ..notification_ports import NotificationDocumentsProtocol, NotificationSnapshotQueryProtocol, NotificationsPorts
from ..remote_state_models import (
    BulkFiledDataCaptureReport,
    FiledCapturePairOutcome,
    FiledDataCaptureFailureRow,
)
from ..session import SessionWriteReporter
from .filed_observation_test_support import in_memory_filed_observation_test_bundle, nothing_held, nothing_stored
from .walked_register_questions import TEST_SIGN_IN_METHOD, WalkedRegisterQuestions, walked_question_forms

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@dataclass(frozen=True, slots=True)
class _Declaration:
    """Minimal inward register-row fake for application tests."""

    modelo: str = "303"
    ejercicio: int = 2025
    period: Period = field(default_factory=lambda: Period.from_year_and_code(2025, "1T"))
    expediente_id: str = "12345678901234567890"
    estado: str = "ALTA"
    tipo_solicitud: str | None = None
    observaciones: str | None = None
    justificante_link_text: str | None = None
    archive_link_text: str | None = None
    declaration_copy_link_text: str | None = None
    justificante_cell_index: int = 7
    archive_cell_index: int | None = 8
    declaration_copy_cell_index: int | None = None
    presented_at: datetime = datetime(2025, 4, 15, 9, 30, tzinfo=UTC)


def _declaration() -> FiledRegisterDeclarationProtocol:
    return _Declaration()


def _assert_unsupported_surface_failures(report: BulkFiledDataCaptureReport | BulkFiledDataListingReport) -> None:
    """Both modelos without an authenticated filed-declarations read surface fail for 2024."""
    failures = {failure.modelo: failure for failure in report.failures}
    assert set(failures) == {"151", "721"}
    assert failures["151"].year == 2024
    assert failures["151"].error_type == "LiveApplicationInputError"
    assert "declares no authenticated filed-declarations read surface" in failures["151"].message
    assert failures["721"].year == 2024
    assert failures["721"].error_type == "LiveApplicationInputError"
    assert "declares no authenticated filed-declarations read surface" in failures["721"].message


def _denied_guard(events: list[str]) -> type:
    """An effect guard that records its entry and refuses it as an inactive grant."""

    class DeniedGuard:
        async def __aenter__(self) -> None:
            events.append("guard")
            raise ProfileAccessRefusedError(AccessDenialCode.GRANT_INACTIVE)

        async def __aexit__(self, exc_type, exc, traceback) -> bool:
            del exc_type, exc, traceback
            return False

    return DeniedGuard


def test_single_capture_revocation_after_remote_fetch_discards_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The single-file route must fence artefacts before its first local write."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    events: list[str] = []

    class Staged:
        def persist_artefacts(self, sink):
            del sink
            events.append("persist")
            raise AssertionError("revoked single capture persisted artefacts")

    class Register:
        walk_timeout_ms = 1000

        async def walk(self, *, modelo: str, ejercicio: int):
            assert (modelo, ejercicio) == ("303", 2025)
            return (_declaration(),)

        async def capture_observation_deferred(self, declaration):
            assert declaration == _declaration()
            events.append("remote")
            return Staged()

    class Port:
        @asynccontextmanager
        async def open_register(
            self,
            *,
            operation: str,
            authority_operation: PinnedAuthorityOperation | None = None,
            effect_guard: FiledEffectGuard | None = None,
            on_session_write: SessionWriteReporter | None = None,
        ) -> AsyncGenerator[Register]:
            assert operation == "live-filed-read"
            assert effect_guard is denied_guard
            assert on_session_write is None
            yield Register()

    denied_guard = _denied_guard(events)

    bundle = in_memory_filed_observation_test_bundle()
    with bundled_indexed_authority().operation() as operation, pytest.raises(ProfileAccessRefusedError) as refusal:
        asyncio.run(
            capture_filed_data(
                filed_data_port=cast(FiledDataCapturePort, Port()),
                modelo="303",
                year=2025,
                output_root=tmp_path,
                ports=bundle.ports,
                effect_guard=denied_guard,
                operation=operation,
            )
        )
    assert refusal.value.reason is AccessDenialCode.GRANT_INACTIVE
    assert events == ["remote", "guard"]


def test_source_capture_revocation_after_remote_fetch_discards_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source capture must never persist a downloaded batch after revocation."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    events: list[str] = []

    class Staged:
        def persist_artefacts(self, sink):
            del sink
            events.append("persist")
            raise AssertionError("revoked source capture persisted artefacts")

    class Port:
        async def capture_source_observations_deferred(
            self,
            revision,
            *,
            filing_year,
            period,
            operation,
            effect_guard: FiledEffectGuard | None = None,
            on_session_write: SessionWriteReporter | None = None,
            authority_operation: PinnedAuthorityOperation,
        ):
            del revision
            assert (filing_year, period, operation) == (2025, Period.from_year_and_code(2025, "1T"), "live-filed-read")
            assert effect_guard is denied_guard
            assert on_session_write is None
            events.append("remote")
            return Staged()

    denied_guard = _denied_guard(events)

    bundle = in_memory_filed_observation_test_bundle()
    with bundled_indexed_authority().operation() as operation, pytest.raises(ProfileAccessRefusedError) as refusal:
        asyncio.run(
            capture_source_filed_data(
                filed_data_port=cast(FiledDataCapturePort, Port()),
                modelo="303",
                year=2025,
                period=Period.from_year_and_code(2025, "1T"),
                output_root=tmp_path,
                ports=bundle.ports,
                effect_guard=denied_guard,
                operation=operation,
            )
        )
    assert refusal.value.reason is AccessDenialCode.GRANT_INACTIVE
    assert events == ["remote", "guard"]


def test_source_capture_revocation_before_finalization_preserves_first_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calculation writes require a fresh fence after artefacts have settled."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    events: list[str] = []

    class Staged:
        def persist_artefacts(self, sink):
            del sink
            events.append("artefacts")
            return ()

    class Port:
        async def capture_source_observations_deferred(
            self,
            revision,
            *,
            filing_year,
            period,
            operation,
            effect_guard: FiledEffectGuard | None = None,
            on_session_write: SessionWriteReporter | None = None,
            authority_operation: PinnedAuthorityOperation,
        ):
            del revision, filing_year, period, operation
            assert effect_guard is Guard
            assert on_session_write is None
            events.append("remote")
            return Staged()

    class Guard:
        async def __aenter__(self) -> None:
            events.append("guard")
            if events.count("guard") == 2:
                raise ProfileAccessRefusedError(AccessDenialCode.GRANT_INACTIVE)

        async def __aexit__(self, exc_type, exc, traceback) -> bool:
            del exc_type, exc, traceback
            return False

    def forbidden_finalization(*args, **kwargs):
        del args, kwargs
        raise AssertionError("revoked source capture finalized calculations")

    monkeypatch.setattr(capture_module, "finalize_filed_capture", forbidden_finalization)
    bundle = in_memory_filed_observation_test_bundle()
    with bundled_indexed_authority().operation() as operation, pytest.raises(ProfileAccessRefusedError):
        asyncio.run(
            capture_source_filed_data(
                filed_data_port=cast(FiledDataCapturePort, Port()),
                modelo="303",
                year=2025,
                period=Period.from_year_and_code(2025, "1T"),
                output_root=tmp_path,
                ports=bundle.ports,
                effect_guard=Guard,
                operation=operation,
            )
        )
    assert events == ["remote", "guard", "artefacts", "guard"]


async def _slow_empty_declarations() -> tuple[FiledRegisterDeclarationProtocol, ...]:
    await asyncio.sleep(0.05)
    return ()


def test_bulk_failure_row_preserves_declaration_coordinates() -> None:
    row = filed_data_capture_failure_row(
        modelo="303",
        year=2025,
        declaration=_declaration(),
        error=ValueError("AEAT row did not expose a justificante link"),
    )

    assert row == FiledDataCaptureFailureRow(
        modelo="303",
        year=2025,
        period=Period.from_year_and_code(2025, "1T"),
        expediente_id="12345678901234567890",
        error_type="ValueError",
        message="AEAT row did not expose a justificante link",
    )


def test_filed_register_walk_timeout_reports_modelo_year_context() -> None:
    with pytest.raises(LiveIvaSurfaceTimeoutError) as raised:
        asyncio.run(
            await_filed_register_walk(
                _slow_empty_declarations(),
                modelo="303",
                year=2026,
                timeout_ms=1,
            ),
        )

    assert raised.value.surface == "filed_declarations_register_walk"
    assert raised.value.timeout_ms == 1
    assert raised.value.context is not None
    assert raised.value.context["progress"] == {"modelo": "303", "year": 2026}


def test_bulk_report_counts_successes_and_failures_explicitly() -> None:
    failure = filed_data_capture_failure_row(
        modelo="130",
        year=2025,
        error=RuntimeError("modelo not offered by AEAT form"),
    )

    report = BulkFiledDataCaptureReport(
        output_root="var/aeat/filed-declarations",
        modelos=("130", "303"),
        year_from=2025,
        year_to=2025,
        captured_count=1,
        reached_count=1,
        pair_outcomes=(
            FiledCapturePairOutcome(
                modelo="130",
                year=2025,
                walk_attempted=True,
                walk_completed=False,
                row_count=0,
                reached_count=0,
                captured_count=0,
            ),
            FiledCapturePairOutcome(
                modelo="303",
                year=2025,
                walk_attempted=True,
                walk_completed=True,
                row_count=1,
                reached_count=1,
                captured_count=1,
            ),
        ),
        failed_count=1,
        observation_paths=("303/2025/1T/manifest.json",),
        artefact_refs=("sha256:abc123",),
        casilla_count=12,
        calculation_observation_count=1,
        calculation_observation_keys=("303:2025:1T",),
        failures=(failure,),
    )

    assert report.modelos == ("130", "303")
    assert report.captured_count == 1
    assert report.failed_count == 1
    assert report.failures[0].modelo == "130"
    report.require_consistent()


@pytest.mark.parametrize("dry_run", [False, True])
def test_bulk_capture_reports_registry_unsupported_modelos_as_local_boundaries(tmp_path: Path, dry_run: bool) -> None:
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                year_from=2024,
                year_to=2024,
                output_root=tmp_path,
                ports=(bundle := in_memory_filed_observation_test_bundle()).ports,
                filed_data_port=bundle.filed_data_port,
                modelos=("151", "721"),
                dry_run=dry_run,
                operation=operation,
            ),
        )

    assert report.modelos == ("151", "721")
    assert report.captured_count == 0
    assert report.dry_run is dry_run
    assert report.failed_count == 2
    _assert_unsupported_surface_failures(report)


def test_bulk_capture_report_exposes_its_evidence_notices_channel(tmp_path: Path) -> None:
    """The report carries ``evidence_notices``, and a caller can read it off the report.

    The per-artefact evidence advisories are raised during enrolment and accumulated
    during capture; the report is what carries them out to a caller. When it did not,
    :func:`pull_filed_history` read the attribute anyway and raised ``AttributeError``
    on a path nothing in this suite executed — so the missing channel and the caller
    that wanted it were both invisible.

    Asserts the attribute READS and is the declared empty tuple, not that it holds any
    particular advisory: this scenario is refused before live contact and captures
    nothing, so an empty channel is the correct answer here and a populated expectation
    would be manufactured from a capture that never happened.
    """
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                year_from=2024,
                year_to=2024,
                output_root=tmp_path,
                ports=(bundle := in_memory_filed_observation_test_bundle()).ports,
                filed_data_port=bundle.filed_data_port,
                modelos=("151",),
                operation=operation,
            ),
        )

    assert report.evidence_notices == ()


def test_bulk_capture_accepts_limit_for_locally_bounded_unsupported_modelos(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                year_from=2024,
                year_to=2024,
                output_root=tmp_path,
                ports=(bundle := in_memory_filed_observation_test_bundle()).ports,
                filed_data_port=bundle.filed_data_port,
                modelos=("151",),
                limit=10,
                operation=operation,
            ),
        )

    assert report.modelos == ("151",)
    assert report.captured_count == 0
    assert report.failed_count == 1
    assert report.failures[0].modelo == "151"
    assert "declares no authenticated filed-declarations read surface" in report.failures[0].message


def test_bulk_listing_reports_registry_unsupported_modelos_as_local_boundaries() -> None:
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            list_filed_data_bulk(
                held_observation=nothing_held,
                stored_figures=nothing_stored,
                filed_data_port=in_memory_filed_observation_test_bundle().filed_data_port,
                year_from=2024,
                year_to=2024,
                modelos=("151", "721"),
                operation=operation,
            ),
        )

    assert report.modelos == ("151", "721")
    assert report.row_count == 0
    assert report.failed_count == 2
    _assert_unsupported_surface_failures(report)


def test_truncated_register_read_reuses_the_per_pair_failure_taxonomy() -> None:
    """A refused short register read becomes an ordinary per-pair failure row, not a new channel.

    The bulk sweep's walk arm folds any walk exception into a
    :class:`FiledDataCaptureFailureRow` and moves to the next pair, so a
    register read that refuses because the grid declared more records than it
    rendered needs no bulk-level mechanism of its own -- it only needs to be a
    plain exception the arm already catches, mapped with its type and its
    operator-facing reason intact. Both halves are asserted here: that the
    refusal is catchable by that arm at all, and that nothing about it is lost
    on the way into the report -- the row's message is length-bounded, so a
    refusal wording that pushed its counts past the bound would arrive with the
    only actionable part cut off.
    """
    assert issubclass(LiveApplicationError, Exception), (
        "the bulk walk arm catches Exception; a refusal outside it escapes"
    )

    refusal = LiveApplicationError(
        "declaraciones register modelo 100 ejercicio 2026 rendered 3 row(s) but its pager "
        "declares 8 in total; refusing an under-reported filing history",
        context={"modelo": "100", "ejercicio": 2026, "rendered_count": 3, "declared_total": 8},
    )

    row = filed_data_capture_failure_row(modelo="100", year=2026, error=refusal)

    assert row.modelo == "100"
    assert row.year == 2026
    assert row.period is None
    assert row.expediente_id is None
    assert row.error_type == "LiveApplicationError"
    assert "rendered 3 row(s)" in row.message
    assert "declares 8 in total" in row.message
    assert "under-reported filing history" in row.message
    assert not row.message.endswith("…"), "the refusal wording overran the row's message bound and lost its tail"


@dataclass(frozen=True, slots=True)
class _AccountingObservation:
    """Synthetic declaration observations consumed by the real persistence funnel."""

    modelo: str
    ejercicio: int
    period: Period
    expediente_id: str
    presented_at: datetime
    status: str = "ALTA"
    authenticated_identity: str = "X0001500M"
    artefacts: tuple[FiledObservationArtefactProtocol, ...] = ()
    casillas: tuple[FiledObservedCasillaProtocol, ...] = ()
    headers: tuple[ObservedHeaderFact, ...] = ()
    metadata: Mapping[str, str] = field(default_factory=dict)
    filing_kind_marker: SubmittedFileFilingKindMarker | None = None

    @property
    def registry_snapshot_ref(self) -> RegistrySnapshotRef:
        """Identify the existing annual Modelo 100 fixture revision."""
        return RegistrySnapshotRef(
            modelo=self.modelo,
            revision_id=str(self.ejercicio),
            modelo_year=self.ejercicio,
            period=self.period.registry_token,
        )


_UNREAD_REASON = "synthetic layout refusal"
_NOT_GIVEN_REASON = "synthetic download failure"


class _AccountingRegister:
    """Control only register rows and remote capture failures for actual orchestration."""

    walk_timeout_ms = 1000

    def __init__(
        self,
        rows: Mapping[tuple[str, int], tuple[_Declaration, ...]],
        *,
        fail_walk: bool = False,
        fail_capture: str | None = None,
        unread: frozenset[str] = frozenset(),
        file_not_given: frozenset[str] = frozenset(),
    ) -> None:
        self.rows = rows
        self.fail_walk = fail_walk
        self.fail_capture = fail_capture
        #: Expedientes whose document arrives and whose figures the reader refuses.
        self.unread = unread
        #: Expedientes whose submitted file the AEAT does not give.
        self.file_not_given = file_not_given
        self.walks: list[tuple[str, int]] = []
        self.captures: list[str] = []
        self.opened = 0
        #: The verified session and browser this register lends to a later stage, when it lends any.
        self.signed_in: object | None = None

    sign_in_method = TEST_SIGN_IN_METHOD

    @property
    def question_forms(self) -> tuple[WalkedRegisterQuestions]:
        return walked_question_forms(self)

    async def walk(self, *, modelo: str, ejercicio: int) -> tuple[_Declaration, ...]:
        """Return independent full register counts before the use case applies a cap."""
        self.walks.append((modelo, ejercicio))
        if self.fail_walk:
            raise RuntimeError("synthetic register walk refusal")
        return self.rows.get((modelo, ejercicio), ())

    async def capture_observation(
        self, declaration: FiledRegisterDeclarationProtocol, *, artefact_sink=None
    ) -> _AccountingObservation:
        """Return captured facts or a deterministic remote acquisition failure."""
        self.captures.append(declaration.expediente_id)
        if declaration.expediente_id == self.fail_capture:
            raise RuntimeError("synthetic declaration capture failure")
        return _AccountingObservation(
            modelo=declaration.modelo,
            ejercicio=declaration.ejercicio,
            period=declaration.period,
            expediente_id=declaration.expediente_id,
            presented_at=declaration.presented_at,
            metadata=(
                {"submitted_file_extraction_error": _UNREAD_REASON} if declaration.expediente_id in self.unread else {}
            )
            | (
                {"submitted_file_capture_error": _NOT_GIVEN_REASON}
                if declaration.expediente_id in self.file_not_given
                else {}
            ),
        )

    @asynccontextmanager
    async def open_register(self, **_kwargs: object) -> AsyncGenerator[_AccountingRegister]:
        """Supply one explicit synthetic acquisition session, without authentication or network."""
        self.opened += 1
        yield self


class _AccountingRunRepository:
    """Retain provenance written by the actual bulk finalizer."""

    def __init__(self) -> None:
        self.records: list[SyncRunRecord] = []
        self.events: list[BucketEvent] = []

    def save_with_bucket_event(self, record: SyncRunRecord, event: BucketEvent) -> None:
        """Accept the writer's exact record and event together."""
        self.records.append(record)
        self.events.append(event)


def _annual_declaration(year: int, suffix: str) -> _Declaration:
    """Create distinct real rows for one annual filed period."""
    return _Declaration(
        modelo="100",
        ejercicio=year,
        period=Period.from_year_and_code(year, "0A"),
        expediente_id="1234567890123456789" + suffix,
    )


@pytest.mark.parametrize("dry_run", [False, True], ids=["persisted", "preview"])
def test_bulk_pair_accounting_distinguishes_preview_rows_and_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    """The cap bounds what is read of the listed rows; the register is still asked for every pair."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    register = _AccountingRegister({("100", 2025): (_annual_declaration(2025, "1"), _annual_declaration(2025, "2"))})
    repository = _AccountingRunRepository()
    bundle = in_memory_filed_observation_test_bundle()
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=bundle.ports,
                year_from=2024,
                year_to=2025,
                modelos=("100",),
                output_root=tmp_path,
                limit=1,
                dry_run=dry_run,
                sync_run_repository=repository,
                operation=operation,
            )
        )
    report.require_consistent()
    assert register.walks == [("100", 2025), ("100", 2024)]
    assert register.captures == ["12345678901234567891"]
    assert [(pair.modelo, pair.year) for pair in report.pair_outcomes] == [("100", 2025), ("100", 2024)]
    first, capped = report.pair_outcomes
    assert first.walk_attempted and first.walk_completed
    assert (first.row_count, first.reached_count, first.captured_count) == (2, 1, 0 if dry_run else 1)
    assert capped.walk_attempted and capped.walk_completed
    assert (capped.row_count, capped.reached_count, capped.captured_count) == (0, 0, 0)
    assert report.reached_count == 1
    assert report.captured_count == (0 if dry_run else 1)
    assert len(repository.records) == (0 if dry_run else 1)
    assert report.calculation_observation_count == (0 if dry_run else 1)
    discovery = FiledHistoryDiscoveryReport(
        pairs=(
            FiledHistoryDiscoveryPair(
                modelo="100", ejercicio=2025, signals=(FiledHistoryDiscoverySignal.PROFILE_APPLICABILITY,)
            ),
            FiledHistoryDiscoveryPair(
                modelo="100", ejercicio=2024, signals=(FiledHistoryDiscoverySignal.PROFILE_APPLICABILITY,)
            ),
        )
    )
    pairs = filed_history_pair_outcomes(discovery, report)
    run = FiledHistoryOnboardingRun(
        pairs=pairs, dry_run=dry_run, reached_count=report.reached_count, captured_count=report.captured_count
    )
    assert [pair.row_count for pair in pairs] == [2, 0]
    assert [pair.walk_completed for pair in pairs] == [True, True]
    # The capped year was asked and the register listed nothing for it: that is a real answer.
    assert [(pair.modelo, pair.ejercicio) for pair in run.genuinely_empty_pairs] == [("100", 2024)]


def test_a_bulk_capture_revoked_after_the_remote_read_discards_the_fetched_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    events: list[str] = []

    class Staged:
        def persist_artefacts(self, sink: object) -> None:
            del sink
            events.append("persist")

    class Register(_AccountingRegister):
        async def capture_observation_deferred(self, declaration: FiledRegisterDeclarationProtocol) -> Staged:
            del declaration
            events.append("remote")
            return Staged()

    repository = _AccountingRunRepository()
    with bundled_indexed_authority().operation() as operation, pytest.raises(ProfileAccessRefusedError) as refusal:
        asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(
                    FiledDataCapturePort, Register({("100", 2025): (_annual_declaration(2025, "1"),)})
                ),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=(("100", 2025),),
                output_root=tmp_path,
                sync_run_repository=repository,
                effect_guard=_denied_guard(events),
                operation=operation,
            )
        )

    assert refusal.value.reason is AccessDenialCode.GRANT_INACTIVE
    assert events == ["remote", "guard"]
    assert repository.records == []


class _MemoryLedger:
    """Keep the register ledger in memory, counting its writes."""

    def __init__(self) -> None:
        self.ledger = FiledRegisterLedger()
        self.stores = 0

    def load(self) -> FiledRegisterLedger:
        return self.ledger

    def store(self, ledger: FiledRegisterLedger) -> None:
        self.ledger = ledger
        self.stores += 1


def test_a_second_capture_asks_nothing_again_and_reads_only_what_is_not_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    closed = today_madrid().year - 3
    first_row, second_row = _annual_declaration(closed, "1"), _annual_declaration(closed, "2")
    register = _AccountingRegister({("100", closed): (first_row,)})
    ledger = _MemoryLedger()
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=ledger)

    def capture(**scope: object) -> BulkFiledDataCaptureReport:
        with bundled_indexed_authority().operation() as operation:
            return asyncio.run(
                capture_filed_data_bulk(
                    filed_data_port=cast(FiledDataCapturePort, register),
                    ports=ports,
                    pairs=(("100", closed),),
                    output_root=tmp_path,
                    sync_run_repository=_AccountingRunRepository(),
                    operation=operation,
                    **cast(Any, scope),
                )
            )

    first = capture()
    assert (register.walks, register.captures, register.opened) == ([("100", closed)], [first_row.expediente_id], 1)
    assert (first.captured_count, first.failures, ledger.stores) == (1, (), 1)

    # Everything is remembered and held: no register, no question, no receipt.
    again = capture()
    assert (register.walks, register.captures, register.opened) == ([("100", closed)], [first_row.expediente_id], 1)
    assert again.captured_count == 0 and again.failures == ()
    assert [(pair.walk_completed, pair.row_count) for pair in again.pair_outcomes] == [(True, 1)]

    # A full sync asks again, finds one new row, and reads every receipt.
    register.rows = {("100", closed): (first_row, second_row)}
    full = capture(full=True)
    assert register.walks == [("100", closed)] * 2
    assert register.captures == [first_row.expediente_id, first_row.expediente_id, second_row.expediente_id]
    assert full.captured_count == 2

    # A preview keeps nothing: it neither stores the ledger nor counts as an answer.
    stores = ledger.stores
    capture(full=True, dry_run=True)
    assert ledger.stores == stores


def test_a_return_held_without_its_figures_is_reported_by_every_sync_until_its_documents_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bytes in custody and figures read are two facts: the first is not fetched again, the second not forgotten."""
    from .. import filed_data_capture as capture_module
    from ..filed_capture_accumulator import FILED_FIGURES_UNREAD_ERROR_TYPE

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    closed = today_madrid().year - 3
    unread_row, read_row = _annual_declaration(closed, "1"), _annual_declaration(closed, "2")
    register = _AccountingRegister(
        {("100", closed): (unread_row, read_row)}, unread=frozenset({unread_row.expediente_id})
    )
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=_MemoryLedger())

    def capture() -> BulkFiledDataCaptureReport:
        with bundled_indexed_authority().operation() as operation:
            return asyncio.run(
                capture_filed_data_bulk(
                    filed_data_port=cast(FiledDataCapturePort, register),
                    ports=ports,
                    pairs=(("100", closed),),
                    output_root=tmp_path,
                    sync_run_repository=_AccountingRunRepository(),
                    operation=operation,
                )
            )

    def unread_rows(report: BulkFiledDataCaptureReport) -> list[tuple[str | None, str, str]]:
        return [(row.expediente_id, row.error_type, row.message) for row in report.failures]

    still_unread = [(unread_row.expediente_id, FILED_FIGURES_UNREAD_ERROR_TYPE, _UNREAD_REASON)]
    first = capture()
    fetched = [unread_row.expediente_id, read_row.expediente_id]
    assert register.captures == fetched
    # Both documents are kept; only the one whose figures were read counts as captured.
    assert (first.reached_count, first.captured_count, first.calculation_observation_count) == (2, 1, 1)
    assert unread_rows(first) == still_unread
    assert len(first.evidence_notices) == 1

    # The next sync asks the AEAT for neither document again and still says which return it cannot read.
    again = capture()
    assert register.captures == fetched
    (pair,) = again.pair_outcomes
    assert (pair.row_count, pair.held_count, pair.reached_count, pair.captured_count) == (2, 1, 0, 0)
    assert unread_rows(again) == still_unread
    assert len(again.evidence_notices) == 1

    # Once the held documents read, the same sync heals the state without a request.
    def now_reads(observation: object) -> _AccountingObservation:
        held = cast(_AccountingObservation, observation)
        figure = SimpleNamespace(casilla_id="0001", value="synthetic", value_kind=CasillaValueKind.TEXT)
        return replace(held, metadata={}, casillas=(cast(FiledObservedCasillaProtocol, figure),))

    cast(Any, ports.transformation).rereads = now_reads
    healed = capture()
    assert register.captures == fetched
    assert (healed.captured_count, healed.failures, healed.evidence_notices) == (1, (), ())
    assert (capture().captured_count, capture().failures) == (0, ())


def _capture_one_pair(
    register: _AccountingRegister, ports: FiledObservationPersistencePorts, pair: tuple[str, int], tmp_path: Path
) -> BulkFiledDataCaptureReport:
    with bundled_indexed_authority().operation() as operation:
        return asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=ports,
                pairs=(pair,),
                output_root=tmp_path,
                sync_run_repository=_AccountingRunRepository(),
                operation=operation,
            )
        )


def _reported(report: BulkFiledDataCaptureReport) -> list[tuple[str | None, str]]:
    return [(row.expediente_id, row.error_type) for row in report.failures]


def test_a_return_stored_without_the_file_aeat_did_not_give_is_fetched_again_and_reported_until_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module
    from ..filed_capture_accumulator import FILED_DOCUMENT_NOT_HELD_ERROR_TYPE

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    closed = today_madrid().year - 3
    row = _annual_declaration(closed, "1")
    register = _AccountingRegister({("100", closed): (row,)}, file_not_given=frozenset({row.expediente_id}))
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=_MemoryLedger())
    not_held = [(row.expediente_id, FILED_DOCUMENT_NOT_HELD_ERROR_TYPE)]

    first = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert register.captures == [row.expediente_id]
    assert _reported(first) == not_held
    assert [failure.message for failure in first.failures] == [_NOT_GIVEN_REASON]

    # What is stored of it is not its file: the next sync asks the AEAT for it again and says so until it has it.
    again = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert register.captures == [row.expediente_id] * 2
    (pair,) = again.pair_outcomes
    assert (pair.row_count, pair.held_count) == (1, 0)
    assert _reported(again) == not_held

    register.file_not_given = frozenset()
    held = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert register.captures == [row.expediente_id] * 3
    assert held.failures == ()
    after = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert (register.captures, after.failures) == ([row.expediente_id] * 3, ())
    assert [pair.held_count for pair in after.pair_outcomes] == [1]


def test_a_return_calculation_history_refused_is_stored_again_from_what_is_held_and_reported_until_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    closed = today_madrid().year - 3
    row = _annual_declaration(closed, "1")
    register = _AccountingRegister({("100", closed): (row,)})
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=_MemoryLedger())
    transformation = cast(Any, ports.transformation)
    transformation.enrolment_refused = frozenset({row.expediente_id})

    first = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert (register.captures, first.calculation_observation_count) == ([row.expediente_id], 0)
    refused = _reported(first)
    assert [expediente for expediente, _error in refused] == [row.expediente_id]

    # Its documents are held, so nothing is asked of the AEAT; its figures are still not taken, and that is said.
    again = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert (register.captures, register.opened) == ([row.expediente_id], 1)
    assert (_reported(again), again.calculation_observation_count) == (refused, 0)

    transformation.enrolment_refused = frozenset()
    taken = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert (register.captures, register.opened) == ([row.expediente_id], 1)
    assert (taken.failures, taken.calculation_observation_count) == ((), 1)
    after = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    assert (after.failures, after.calculation_observation_count, after.captured_count) == ((), 0, 0)


class _ReadWithAnotherDesign(_AccountingObservation):
    """A return as an earlier build kept it: read, with the design of another year."""

    @property
    @override
    def registry_snapshot_ref(self) -> RegistrySnapshotRef:
        """Name an edition that is not the one the return's own year is written in."""
        return super().registry_snapshot_ref.model_copy(update={"revision_id": "another-year"})


def test_a_return_read_with_another_design_is_read_again_from_custody_and_both_pulls_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    closed = today_madrid().year - 3
    row = _annual_declaration(closed, "1")
    register = _AccountingRegister({("100", closed): (row,)})
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=_MemoryLedger())
    _capture_one_pair(register, ports, ("100", closed), tmp_path)
    key = (row.modelo, row.ejercicio, row.period, row.expediente_id)
    current = cast(_AccountingObservation, ports.observation_persistence.held_observation(key))
    kept = _ReadWithAnotherDesign(**{item.name: getattr(current, item.name) for item in fields(current)})
    with bundled_indexed_authority().operation() as operation:
        ports.observation_persistence.persist_observation(kept, operation=operation)
    read_again: list[object] = []

    def rereads(observation: object) -> _AccountingObservation:
        read_again.append(observation)
        return current

    cast(Any, ports.transformation).rereads = rereads
    ordinary = _capture_one_pair(register, ports, ("100", closed), tmp_path)
    settled = _capture_one_pair(register, ports, ("100", closed), tmp_path)

    # Nothing is asked of the AEAT for it, and once read it is not read a second time.
    assert (register.captures, read_again) == ([row.expediente_id], [kept])
    assert (ordinary.failures, ordinary.calculation_observation_count) == ((), 1)
    assert (settled.failures, settled.captured_count) == ((), 0)
    with bundled_indexed_authority().operation() as operation:
        full = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=ports,
                pairs=(("100", closed),),
                output_root=tmp_path,
                sync_run_repository=_AccountingRunRepository(),
                full=True,
                operation=operation,
            )
        )
    assert (full.failures, full.calculation_observation_count) == (ordinary.failures, 1)


def test_a_pair_the_sweep_was_stopped_before_is_reported_as_not_asked_never_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    year = today_madrid().year - 3
    register = _AccountingRegister({})
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=(("100", year), ("130", year)),
                output_root=tmp_path,
                dry_run=True,
                cancelled=lambda: bool(register.walks),
                operation=operation,
            )
        )

    assert register.walks == [("100", year)]
    assert [(failure.modelo, failure.error_type) for failure in report.failures] == [
        ("130", "filed_register_not_asked")
    ]
    asked, stopped = report.pair_outcomes
    assert asked.walk_completed and not (stopped.walk_attempted or stopped.walk_completed)


@pytest.mark.parametrize("failed_capture", [False, True], ids=["same-period", "remote-failure"])
def test_bulk_pair_accounting_preserves_same_period_and_failed_capture_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_capture: bool
) -> None:
    """Independent row and capture facts survive latest-per-period calculation selection."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    register = _AccountingRegister(
        {("100", 2025): (_annual_declaration(2025, "1"), _annual_declaration(2025, "2"))},
        fail_capture="12345678901234567892" if failed_capture else None,
    )
    repository = _AccountingRunRepository()
    bundle = in_memory_filed_observation_test_bundle()
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=bundle.ports,
                year_from=2025,
                year_to=2025,
                modelos=("100",),
                output_root=tmp_path,
                sync_run_repository=repository,
                operation=operation,
            )
        )
    report.require_consistent()
    (pair,) = report.pair_outcomes
    assert pair.walk_attempted and pair.walk_completed
    assert pair.row_count == 2
    assert pair.reached_count == pair.captured_count == (1 if failed_capture else 2)
    assert report.calculation_observation_keys == ("100:2025:0A",)
    assert report.calculation_observation_count == 1
    assert len(report.observation_paths) == (1 if failed_capture else 2)
    assert len(register.captures) == 2
    assert report.failed_count == (1 if failed_capture else 0)
    if failed_capture:
        assert report.failures[0].expediente_id == "12345678901234567892"
    assert len(repository.records) == 1
    assert repository.records[0].unit_count == report.reached_count
    discovery = FiledHistoryDiscoveryReport(
        pairs=(
            FiledHistoryDiscoveryPair(
                modelo="100", ejercicio=2025, signals=(FiledHistoryDiscoverySignal.PROFILE_APPLICABILITY,)
            ),
        )
    )
    (history_pair,) = filed_history_pair_outcomes(discovery, report)
    assert history_pair.row_count == 2
    assert history_pair.captured_count == (1 if failed_capture else 2)
    assert history_pair.reached_count == report.reached_count
    assert not history_pair.is_a_genuine_empty


def test_bulk_pair_accounting_keeps_planning_refusals_and_failed_walks_distinct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locally refused pair and a contacted unreadable pair retain their actual walk facts."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    register = _AccountingRegister({}, fail_walk=True)
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                year_from=2025,
                year_to=2025,
                modelos=("151", "100"),
                output_root=tmp_path,
                dry_run=True,
                operation=operation,
            )
        )
    report.require_consistent()
    local, remote = report.pair_outcomes
    assert (local.modelo, remote.modelo) == ("151", "100")
    assert not local.walk_attempted and not local.walk_completed
    assert remote.walk_attempted and not remote.walk_completed
    assert [(pair.row_count, pair.reached_count, pair.captured_count) for pair in report.pair_outcomes] == [
        (0, 0, 0)
    ] * 2
    assert register.walks == [("100", 2025)]
    assert report.failed_count == 2


def test_bulk_capture_refuses_duplicate_coordinates_before_register_contact(tmp_path: Path) -> None:
    """Repeated caller coordinates must be refused rather than overwritten in the accounting join."""
    register = _AccountingRegister({})
    with bundled_indexed_authority().operation() as operation, pytest.raises(ValueError, match="unique modelo/year"):
        asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                year_from=2025,
                year_to=2025,
                modelos=("100", "100"),
                output_root=tmp_path,
                dry_run=True,
                operation=operation,
            )
        )
    assert register.opened == 0
    assert register.walks == []


def _ragged_grid() -> tuple[tuple[str, int], ...]:
    """Modelo 130 for two years and modelo 100 for one year inside 130's span, in walk order."""
    last = datetime.now(UTC).year - 1
    return (("130", last), ("100", last - 1), ("130", last - 2))


@pytest.mark.parametrize("dry_run", [False, True], ids=["persisted", "preview"])
def test_exact_pair_capture_reads_only_the_nominated_pairs_in_walk_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    """A ragged grid is not widened to its modelos-by-years rectangle, and each pair is asked once."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    grid = _ragged_grid()
    year = grid[0][1]
    register = _AccountingRegister({("100", year - 1): (_annual_declaration(year - 1, "1"),)})
    repository = _AccountingRunRepository()
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=grid,
                output_root=tmp_path,
                dry_run=dry_run,
                sync_run_repository=repository,
                operation=operation,
            )
        )
    report.require_consistent()
    assert sorted(register.walks) == sorted(grid)
    assert register.opened == 1
    assert report.modelos == ("130", "100")
    assert (report.year_from, report.year_to) == (year - 2, year)
    walked = {(pair.modelo, pair.year) for pair in report.pair_outcomes if pair.walk_attempted}
    assert walked == set(grid)
    unwalked = [pair for pair in report.pair_outcomes if not pair.walk_attempted]
    assert {(pair.modelo, pair.year) for pair in unwalked} == {("130", year - 1), ("100", year), ("100", year - 2)}
    assert all(not pair.walk_completed and pair.row_count == 0 for pair in unwalked)
    if dry_run:
        assert report.dry_run
        assert report.captured_count == 0
        assert report.observation_paths == ()
        assert repository.records == []
    else:
        assert report.captured_count == 1
        assert len(repository.records) == 1


def test_exact_pair_capture_reports_a_refusal_on_each_nominated_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    grid = _ragged_grid()
    register = _AccountingRegister({}, fail_walk=True)
    with bundled_indexed_authority().operation() as operation:
        report = asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=grid,
                output_root=tmp_path,
                dry_run=True,
                operation=operation,
            )
        )
    report.require_consistent()
    # The sweep stops asking a register that fails three questions running; the rest are reported as not asked.
    assert set(register.walks) <= set(grid)
    assert [(failure.modelo, failure.year) for failure in report.failures] == list(grid)
    assert {failure.error_type for failure in report.failures} <= {
        "filed_register_form_undrivable",
        "filed_register_not_asked",
    }
    assert report.failed_count == len(grid)


@pytest.mark.parametrize(
    "scope",
    [{"modelos": ("100",)}, {"year_from": 1}, {"year_to": 1}],
    ids=["modelos", "year_from", "year_to"],
)
def test_exact_pair_capture_is_exclusive_with_the_rectangle(tmp_path: Path, scope: dict[str, object]) -> None:
    register = _AccountingRegister({})
    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(ValueError, match="either exact pairs"),
    ):
        asyncio.run(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=_ragged_grid(),
                output_root=tmp_path,
                dry_run=True,
                operation=operation,
                **cast(dict[str, Any], scope),
            )
        )
    assert register.opened == 0


def test_exact_pair_capture_refuses_duplicate_or_empty_pairs(tmp_path: Path) -> None:
    register = _AccountingRegister({})
    grid = _ragged_grid()
    for pairs in ((grid[0], grid[0]), ()):
        with (
            bundled_indexed_authority().operation() as operation,
            pytest.raises(ValueError, match=r"unique modelo/year|at least one"),
        ):
            asyncio.run(
                capture_filed_data_bulk(
                    filed_data_port=cast(FiledDataCapturePort, register),
                    ports=in_memory_filed_observation_test_bundle().ports,
                    pairs=pairs,
                    output_root=tmp_path,
                    dry_run=True,
                    operation=operation,
                )
            )
    assert register.opened == 0


# A dry run with injected discovery never opens a session, scope or remote read port.
_UNREACHED_PORT: object = object()


def _unreached_wallet_target(day: date) -> Never:
    raise AssertionError(f"a dry run never resolves a wallet target ({day})")


def test_pull_filed_history_walks_only_what_discovery_nominated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery's ragged grid reaches the register as exactly its pairs, with no rectangle refusals."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    grid = _ragged_grid()
    # The profile may expect a modelo Cadrumo has no register read for.
    unreadable = ("036", grid[0][1])
    signal = (FiledHistoryDiscoverySignal.PROFILE_APPLICABILITY,)
    discovery = FiledHistoryDiscoveryReport(
        pairs=tuple(
            FiledHistoryDiscoveryPair(modelo=modelo, ejercicio=year, signals=signal)
            for modelo, year in (unreadable, *grid)
        )
    )
    register = _AccountingRegister({})

    async def discover(**_kwargs: object) -> FiledHistoryDiscoveryReport:
        return discovery

    with bundled_indexed_authority().operation() as operation:
        run = asyncio.run(
            pull_filed_history(
                certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, _UNREACHED_PORT),
                browser_session_factory=cast(BrowserSessionFactoryPort, _UNREACHED_PORT),
                operator_scope_ports=cast(OperatorScopePorts, _UNREACHED_PORT),
                filed_data_port=cast(FiledDataCapturePort, register),
                iva_remote_state_port=cast(IvaRemoteStatePort, _UNREACHED_PORT),
                notifications_ports=cast(NotificationsPorts, _UNREACHED_PORT),
                ports=in_memory_filed_observation_test_bundle().ports,
                output_root=tmp_path,
                iva_wallet_target=_unreached_wallet_target,
                dry_run=True,
                discover=discover,
                operation=operation,
            )
        )
    assert sorted(register.walks) == sorted(grid)
    assert [(pair.modelo, pair.ejercicio) for pair in run.pairs] == [unreadable, *grid]
    not_walked, *walked = run.pairs
    assert not (not_walked.walk_attempted or not_walked.walk_completed or not_walked.refused)
    assert not_walked not in run.genuinely_empty_pairs
    assert all(pair.walk_completed and not pair.refused for pair in walked)
    assert run.stage_failures == ()


def test_a_pull_names_each_listed_return_it_could_not_read_and_is_never_a_clean_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A return the register listed and the pull did not store is counted, named by pair and logged by type."""
    from .. import filed_data_capture as capture_module
    from ..filed_history_operation import settled_filed_history_effect

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    year = _ragged_grid()[1][1]
    unread, read = _annual_declaration(year, "1"), _annual_declaration(year, "2")
    register = _AccountingRegister({("100", year): (unread, read)}, fail_capture=unread.expediente_id)
    signal = (FiledHistoryDiscoverySignal.PROFILE_APPLICABILITY,)

    async def discover(**_kwargs: object) -> FiledHistoryDiscoveryReport:
        return FiledHistoryDiscoveryReport(
            pairs=(FiledHistoryDiscoveryPair(modelo="100", ejercicio=year, signals=signal),)
        )

    with (
        bundled_indexed_authority().operation() as operation,
        caplog.at_level(logging.INFO, logger=capture_module.__name__),
    ):
        run = asyncio.run(
            pull_filed_history(
                certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, _UNREACHED_PORT),
                browser_session_factory=cast(BrowserSessionFactoryPort, _UNREACHED_PORT),
                operator_scope_ports=cast(OperatorScopePorts, _UNREACHED_PORT),
                filed_data_port=cast(FiledDataCapturePort, register),
                iva_remote_state_port=cast(IvaRemoteStatePort, _UNREACHED_PORT),
                notifications_ports=cast(NotificationsPorts, _UNREACHED_PORT),
                ports=in_memory_filed_observation_test_bundle().ports,
                output_root=tmp_path,
                iva_wallet_target=_unreached_wallet_target,
                dry_run=True,
                discover=discover,
                operation=operation,
            )
        )

    (pair,) = run.pairs
    assert (pair.row_count, pair.reached_count) == (2, 1)
    assert pair.refused and pair.failure_type == "RuntimeError"
    assert f"filed_capture: modelo 100 ejercicio {year}: 1 of 2 listed declarations not read: RuntimeError" in (
        run.stage_failures
    )
    # The same run, had it written, settles as incomplete.
    written = run.model_copy(update={"dry_run": False})
    assert settled_filed_history_effect(written) is OperationEffect.NONE
    assert settled_filed_history_effect(written, wrote=True) is OperationEffect.PARTIAL
    gave_up = [record.getMessage() for record in caplog.records if "read gave up" in record.getMessage()]
    assert gave_up == [f"filed declaration read gave up modelo=100 ejercicio={year} error=RuntimeError cause=none"]
    assert unread.expediente_id not in caplog.text


@pytest.mark.parametrize("dry_run", [False, True], ids=["persisted", "preview"])
def test_a_pull_opens_one_register_and_asks_each_pair_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    """Discovery and the capture are two readings of one sweep on one open register; a preview keeps nothing."""
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")
    register = _AccountingRegister({})
    ledger = _MemoryLedger()
    ports = replace(in_memory_filed_observation_test_bundle().ports, register_ledger=ledger)

    with bundled_indexed_authority().operation() as operation:
        run = asyncio.run(
            pull_filed_history(
                certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, _UNREACHED_PORT),
                browser_session_factory=cast(BrowserSessionFactoryPort, _UNREACHED_PORT),
                operator_scope_ports=cast(OperatorScopePorts, _UNREACHED_PORT),
                filed_data_port=cast(FiledDataCapturePort, register),
                iva_remote_state_port=cast(IvaRemoteStatePort, _UNREACHED_PORT),
                notifications_ports=cast(NotificationsPorts, _UNREACHED_PORT),
                ports=ports,
                output_root=tmp_path,
                iva_wallet_target=_unreached_wallet_target,
                sync_run_repository=_AccountingRunRepository(),
                dry_run=dry_run,
                operation=operation,
            )
        )

    assert register.opened == 1
    assert register.walks and len(register.walks) == len(set(register.walks))
    assert ledger.stores == (0 if dry_run else 1)
    # A pair the registry does not plan a capture for is refused before the register; every other was answered.
    planned = [pair for pair in run.pairs if pair.failure_type != "LiveApplicationInputError"]
    assert planned and all(pair.walk_completed and not pair.refused for pair in planned)


def test_a_pull_lends_the_open_register_session_and_browser_to_the_notifications_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notifications stage reads with what the register opened, and nothing proves the session twice."""
    from .. import filed_data_capture as capture_module
    from .. import filed_history_pull as pull_module
    from .. import notifications as notifications_module

    async def proven_again(**_kwargs: object) -> Never:
        raise AssertionError("the session the register was opened with was proven again")

    profile_id = "11111111-1111-4111-8111-111111111111"
    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: profile_id)
    monkeypatch.setattr(pull_module, "require_active_bucket_id", lambda: profile_id)
    monkeypatch.setattr(notifications_module, "active_verified_session", proven_again)
    lent = SimpleNamespace(session=SimpleNamespace(identity_nif=None), settings=object())
    register = _AccountingRegister({})
    register.signed_in = lent
    read_in: list[object] = []

    class Query:
        async def fetch(self, session: object, *, settings: object, browser: object = None) -> Never:
            assert (session, settings) == (lent.session, lent.settings)
            read_in.append(browser)
            raise OSError("synthetic notifications failure")

    def repository(_bucket_id: str) -> Never:
        raise AssertionError("nothing is stored when the read failed")

    with bundled_indexed_authority().operation() as operation:
        run = asyncio.run(
            pull_filed_history(
                certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, _UNREACHED_PORT),
                browser_session_factory=cast(BrowserSessionFactoryPort, _UNREACHED_PORT),
                operator_scope_ports=cast(OperatorScopePorts, _UNREACHED_PORT),
                filed_data_port=cast(FiledDataCapturePort, register),
                iva_remote_state_port=cast(IvaRemoteStatePort, _UNREACHED_PORT),
                notifications_ports=NotificationsPorts(
                    snapshot_query=cast(NotificationSnapshotQueryProtocol, Query()),
                    snapshot_repository_factory=repository,
                    documents=cast(NotificationDocumentsProtocol, _UNREACHED_PORT),
                ),
                ports=replace(in_memory_filed_observation_test_bundle().ports, register_ledger=_MemoryLedger()),
                output_root=tmp_path,
                iva_wallet_target=_unreached_wallet_target,
                sync_run_repository=_AccountingRunRepository(),
                operation=operation,
            )
        )

    assert register.opened == 1
    assert read_in == [lent]
    assert run.notificaciones_status == "failed"


@pytest.mark.parametrize(
    ("sync_run_ref", "effect"),
    [
        (None, OperationEffect.NONE),
        ("sync-run:filed_declarations:" + "a" * 64, OperationEffect.UPDATED),
    ],
    ids=["no-sync-run", "recorded-sync-run"],
)
def test_bulk_capture_effect_is_an_update_only_when_a_sync_run_was_recorded(
    sync_run_ref: str | None, effect: OperationEffect
) -> None:
    report = BulkFiledDataCaptureReport(
        output_root="var/aeat/filed-declarations",
        modelos=("303",),
        year_from=2025,
        year_to=2025,
        captured_count=0,
        reached_count=0,
        failed_count=0,
        pair_outcomes=(),
        observation_paths=(),
        artefact_refs=(),
        casilla_count=0,
        calculation_observation_count=0,
        calculation_observation_keys=(),
        sync_run_ref=sync_run_ref,
    )

    assert bulk_capture_effect(report) is effect


_APART_YEAR = _Declaration().ejercicio


class _OpenGuard:
    """An effect guard that admits every local write and counts none."""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        del exc_type, exc, traceback
        return False


class _DownloadingApartRegister(_AccountingRegister):
    """A register whose form gives addresses at once and whose downloads the test holds or fails."""

    def __init__(
        self,
        rows: Mapping[tuple[str, int], tuple[_Declaration, ...]],
        *,
        concurrent_downloads: int = 4,
        fail_download: frozenset[str] = frozenset(),
        fail_capture: str | None = None,
        release_after_taken: int = 0,
    ) -> None:
        super().__init__(rows, fail_capture=fail_capture)
        self.concurrent_downloads = concurrent_downloads
        #: Expedientes whose download fails once handed to the pool.
        self.fail_download = fail_download
        #: Downloads are answered only once the form has taken this many returns' addresses.
        self.release_after_taken = release_after_taken
        self.events: list[str] = []
        self.downloading = 0
        self.most_downloading = 0
        self.released = asyncio.Event()

    def _staged(self, declaration: FiledRegisterDeclarationProtocol) -> object:
        register = self

        class Staged:
            def persist_artefacts(self, sink: object) -> _AccountingObservation:
                del sink
                register.events.append(f"store:{declaration.expediente_id}")
                return _AccountingObservation(
                    modelo=declaration.modelo,
                    ejercicio=declaration.ejercicio,
                    period=declaration.period,
                    expediente_id=declaration.expediente_id,
                    presented_at=declaration.presented_at,
                )

        return Staged()

    async def take_observation_deferred(self, declaration: FiledRegisterDeclarationProtocol) -> object:
        register = self
        self.events.append(f"take:{declaration.expediente_id}")
        # The form waits on the AEAT here, which is when a handed download runs.
        await asyncio.sleep(0)
        if sum(event.startswith("take:") for event in self.events) >= self.release_after_taken:
            self.released.set()

        class Downloads:
            async def download(self) -> object:
                register.downloading += 1
                register.most_downloading = max(register.most_downloading, register.downloading)
                register.events.append(f"download:{declaration.expediente_id}")
                try:
                    await register.released.wait()
                    await asyncio.sleep(0)
                    if declaration.expediente_id in register.fail_download:
                        raise RuntimeError("synthetic download failure")
                    return register._staged(declaration)
                finally:
                    register.downloading -= 1
                    register.events.append(f"downloaded:{declaration.expediente_id}")

        return Downloads()

    async def capture_observation_deferred(self, declaration: FiledRegisterDeclarationProtocol) -> object:
        self.events.append(f"in_place:{declaration.expediente_id}")
        self.captures.append(declaration.expediente_id)
        if declaration.expediente_id == self.fail_capture:
            raise RuntimeError("synthetic declaration capture failure")
        return self._staged(declaration)


def _apart_rows(count: int) -> dict[tuple[str, int], tuple[_Declaration, ...]]:
    """Spread ``count`` synthetic annual returns over two years of one modelo."""
    older = count // 2
    return {
        ("100", _APART_YEAR): tuple(_annual_declaration(_APART_YEAR, str(n)) for n in range(count - older)),
        ("100", _APART_YEAR - 1): tuple(
            replace(_annual_declaration(_APART_YEAR - 1, str(n)), expediente_id=f"2234567890123456789{n}")
            for n in range(older)
        ),
    }


def _capture_apart(
    register: _DownloadingApartRegister,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    **scope: Any,
) -> BulkFiledDataCaptureReport:
    from .. import filed_data_capture as capture_module

    monkeypatch.setattr(capture_module, "require_active_bucket_id", lambda: "11111111-1111-4111-8111-111111111111")

    async def capture(operation: PinnedAuthorityOperation) -> BulkFiledDataCaptureReport:
        return await asyncio.wait_for(
            capture_filed_data_bulk(
                filed_data_port=cast(FiledDataCapturePort, register),
                ports=in_memory_filed_observation_test_bundle().ports,
                pairs=tuple(register.rows),
                output_root=tmp_path,
                sync_run_repository=_AccountingRunRepository(),
                effect_guard=cast(FiledEffectGuard, _OpenGuard),
                operation=operation,
                **scope,
            ),
            timeout=60,
        )

    with bundled_indexed_authority().operation() as operation:
        return asyncio.run(capture(operation))


def _named(events: list[str], kind: str) -> list[str]:
    return [event.partition(":")[2] for event in events if event.startswith(f"{kind}:")]


def test_the_form_takes_every_return_while_at_most_four_are_downloaded_and_stores_only_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _apart_rows(10)
    listed = [row.expediente_id for pair in rows.values() for row in pair]
    # No download ends before the form has taken the last return: a form that waited for one would never get there.
    register = _DownloadingApartRegister(rows, release_after_taken=len(listed))

    report = _capture_apart(register, tmp_path, monkeypatch)

    report.require_consistent()
    events = register.events
    assert _named(events, "take") == listed
    assert register.most_downloading == 4
    assert _named(events, "in_place") == []
    assert sorted(_named(events, "downloaded")) == sorted(listed)
    # Returns are stored in the order the form took them, and none before the last download has ended.
    assert _named(events, "store") == listed
    assert events.index(f"store:{listed[0]}") > max(events.index(f"downloaded:{one}") for one in listed)
    assert report.failed_count == 0
    assert [(pair.row_count, pair.reached_count, pair.captured_count) for pair in report.pair_outcomes] == [
        (5, 5, 5),
        (5, 5, 5),
    ]


def test_a_return_whose_download_fails_is_read_again_on_the_form_after_every_download_and_keeps_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from .. import filed_data_capture as capture_module

    rows = _apart_rows(6)
    listed = [row.expediente_id for pair in rows.values() for row in pair]
    register = _DownloadingApartRegister(rows, fail_download=frozenset({listed[1], listed[4]}))

    with caplog.at_level(logging.INFO, logger=capture_module.__name__):
        report = _capture_apart(register, tmp_path, monkeypatch)

    report.require_consistent()
    events = register.events
    assert _named(events, "in_place") == [listed[1], listed[4]]
    assert events.index(f"in_place:{listed[1]}") > max(events.index(f"downloaded:{one}") for one in listed)
    assert _named(events, "store") == listed
    assert report.failed_count == 0
    assert report.reached_count == report.captured_count == len(listed)
    # Records reach their handlers from a dispatch thread.
    assert flush_logging()
    (counted,) = [record.getMessage() for record in caplog.records if "downloads deferred=" in record.getMessage()]
    assert "deferred=6 retried=2 failed=0" in counted
    assert all(one not in caplog.text for one in listed)


def test_a_return_that_fails_on_the_form_too_is_reported_as_one_read_in_place_and_the_others_are_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from .. import filed_data_capture as capture_module

    rows = _apart_rows(4)
    listed = [row.expediente_id for pair in rows.values() for row in pair]
    lost = listed[2]
    in_place = _DownloadingApartRegister(_apart_rows(4), concurrent_downloads=1, fail_capture=lost)
    expected = _capture_apart(in_place, tmp_path / "in_place", monkeypatch)
    register = _DownloadingApartRegister(rows, fail_download=frozenset({lost}), fail_capture=lost)

    with caplog.at_level(logging.INFO, logger=capture_module.__name__):
        report = _capture_apart(register, tmp_path / "apart", monkeypatch)

    report.require_consistent()
    assert _named(register.events, "store") == [one for one in listed if one != lost]
    assert report.failed_count == 1
    assert [row.model_dump_json() for row in report.failures] == [row.model_dump_json() for row in expected.failures]
    assert report.failures[0].expediente_id == lost
    assert [(pair.row_count, pair.reached_count, pair.captured_count) for pair in report.pair_outcomes] == [
        (pair.row_count, pair.reached_count, pair.captured_count) for pair in expected.pair_outcomes
    ]
    # Records reach their handlers from a dispatch thread.
    assert flush_logging()
    (counted,) = [record.getMessage() for record in caplog.records if "downloads deferred=" in record.getMessage()]
    assert "deferred=4 retried=1 failed=1" in counted


@pytest.mark.parametrize(
    "scope",
    [{"concurrent_downloads": 1}, {"limit": 2}, {"dry_run": True}],
    ids=["one_at_a_time", "capped", "preview"],
)
def test_returns_are_read_in_place_when_downloads_are_one_at_a_time_or_the_capture_is_capped_or_a_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: dict[str, Any]
) -> None:
    register = _DownloadingApartRegister(_apart_rows(4), concurrent_downloads=scope.get("concurrent_downloads", 4))

    report = _capture_apart(
        register, tmp_path, monkeypatch, **{key: value for key, value in scope.items() if key != "concurrent_downloads"}
    )

    report.require_consistent()
    assert _named(register.events, "take") == []
    assert _named(register.events, "download") == []
    assert len(register.captures) == (2 if "limit" in scope else 4)


def test_a_capture_told_to_stop_starts_no_further_download_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _apart_rows(10)
    # The downloads the pool started are never answered; the rest wait for a place in it.
    register = _DownloadingApartRegister(rows, release_after_taken=len(rows) * 100)

    def told_to_stop() -> bool:
        return len(_named(register.events, "take")) >= 6

    _capture_apart(register, tmp_path, monkeypatch, cancelled=told_to_stop)

    assert len(_named(register.events, "download")) <= 4
    assert _named(register.events, "store") == []
    assert _named(register.events, "in_place") == []
    assert register.downloading == 0
