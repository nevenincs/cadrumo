"""Concrete encrypted persistence adapter for application workflow state and runs.

Core types:
:class:`~cadrumo.adapters.persistence.storage.envelope.contract.Envelope`,
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Final, TypeGuard

from pydantic import BaseModel, ConfigDict, ValidationError

from ...application.workflow.errors import WorkflowError
from ...application.workflow.persistence import (
    WorkflowPersistencePort,
    WorkflowSecureObjectStorePort,
    WorkflowStateStorageProbe,
)
from ...application.workflow.state_models import WorkflowState
from ...core.classification.policies import SensitivityClass
from ...core.external_constants import UTF_8_ENCODING
from ...core.hashing import sha256_hex
from ...core.logging import get_logger
from ...core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectRoute, SecureObjectWrite
from ...core.time.clock import now as utc_now
from ...domain.buckets.event import BucketEvent
from .profile.store_upgrade import ProfileStoreNeedsUpgradeError
from .storage.envelope.contract import Envelope
from .storage.errors import (
    ClassificationError,
    EnvelopeVersionError,
    SecretStoreError,
    SecureObjectRevisionConflictError,
    StorageError,
)
from .storage.schema_lineage import inner_envelope_classification_is_expected, inner_envelope_version_is_current
from .storage.secure_object_namespaces import WORKFLOW_RUN_NAMESPACE, WORKFLOW_STATE_NAMESPACE

if TYPE_CHECKING:
    from ...application.workflow.run_models import WorkflowResult
    from .storage.sql.secure_objects import SecureObjectRepository

_logger = get_logger(__name__)

_STATE_VERSION = WORKFLOW_STATE_NAMESPACE.schema_version
_STATE_NAMESPACE = WORKFLOW_STATE_NAMESPACE.namespace
_STATE_OBJECT_KEY = WORKFLOW_STATE_NAMESPACE.require_default_object_key()
_STATE_SENSITIVITY = WORKFLOW_STATE_NAMESPACE.sensitivity
_RUN_VERSION = WORKFLOW_RUN_NAMESPACE.schema_version
_RUN_NAMESPACE = WORKFLOW_RUN_NAMESPACE.namespace
_RUN_SENSITIVITY = WORKFLOW_RUN_NAMESPACE.sensitivity
# Every run of the profile is found by this one lookup, newest recorded first.
_RUN_LOOKUP: Final = "workflow-run"
_ADOPTION_PAGE: Final = 500


def _secure_objects(store: WorkflowSecureObjectStorePort) -> SecureObjectRepository:
    """Narrow the structural application handle to this adapter's concrete store."""
    from .storage.sql.secure_objects import SecureObjectRepository

    if not isinstance(store, SecureObjectRepository):
        raise TypeError("workflow secure-object store is not owned by the persistence adapter")
    return store


def _clear_output_language_cache() -> None:
    try:
        from ...core.i18n.render import clear_output_language_cache
    except Exception:  # pragma: no cover - cache invalidation must never block persistence
        _logger.debug("workflow persistence could not import i18n cache invalidator", exc_info=True)
        return
    clear_output_language_cache()


class _WorkflowRunEnvelopeHeader(BaseModel):
    """The inner-envelope fields that decide whether the payload may be read at all."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_version: int
    classification: SensitivityClass


def _validate_workflow_run_envelope(payload: bytes) -> Envelope[WorkflowResult]:
    """Validate one workflow-run envelope against the exact current contract.

    Classification and version are checked on the header alone, so a row from
    another contract is refused before its payload is interpreted under this one.
    """
    text = payload.decode("utf-8")
    header = _WorkflowRunEnvelopeHeader.model_validate_json(text)
    if not inner_envelope_classification_is_expected(header.classification, _RUN_SENSITIVITY):
        raise ClassificationError(
            f"workflow run has classification {header.classification}; consumer expected {_RUN_SENSITIVITY}",
        )
    if not inner_envelope_version_is_current(header.schema_version, _RUN_VERSION):
        raise EnvelopeVersionError(
            f"workflow run is at version {header.schema_version}; consumer requires {_RUN_VERSION}",
        )
    from ...application.workflow.run_models import WorkflowResult

    return Envelope[WorkflowResult].model_validate_json(text)


class _PersistenceWorkflow:
    """Implement workflow persistence through the canonical encrypted object store."""

    def __init__(
        self,
        *,
        active_store_factory: Callable[[], WorkflowSecureObjectStorePort],
        cold_bootstrap_store_factory: Callable[[], WorkflowSecureObjectStorePort],
    ) -> None:
        self._active_store_factory = active_store_factory
        self._cold_bootstrap_store_factory = cold_bootstrap_store_factory

    def active_store(self) -> WorkflowSecureObjectStorePort:
        return self._active_store_factory()

    def cold_bootstrap_store(self) -> WorkflowSecureObjectStorePort:
        return self._cold_bootstrap_store_factory()

    def load_state(self, store: WorkflowSecureObjectStorePort) -> tuple[WorkflowState, str]:
        record = store.load(
            _STATE_NAMESPACE,
            _STATE_OBJECT_KEY,
            expected_class=_STATE_SENSITIVITY,
            max_supported_version=_STATE_VERSION,
        )
        if record is None:
            return WorkflowState(), ABSENT_SECURE_OBJECT_REVISION_ID
        raw_payload = record.payload.decode("utf-8")
        try:
            envelope = Envelope[WorkflowState].model_validate_json(raw_payload)
        except ValidationError as exc:
            raise WorkflowError(
                translated_message="application.workflow.errors.state_unreadable",
                context={"detail": str(exc)},
            ) from exc
        if not inner_envelope_classification_is_expected(envelope.classification, _STATE_SENSITIVITY):
            raise ClassificationError(
                f"workflow state has classification {envelope.classification}; consumer expected {_STATE_SENSITIVITY}",
            )
        if not inner_envelope_version_is_current(envelope.schema_version, _STATE_VERSION):
            raise EnvelopeVersionError(
                f"workflow state is at version {envelope.schema_version}; consumer supports up to {_STATE_VERSION}",
            )
        return envelope.payload, record.revision_id

    def prepare_state_write(
        self,
        state: WorkflowState,
        *,
        expected_revision_id: str | None,
    ) -> SecureObjectWrite:
        try:
            payload = WorkflowState.model_validate({**state.__dict__, "updated_at": utc_now()})
        except ValueError as exc:
            raise WorkflowError(
                translated_message="application.workflow.errors.state_write_invalid_payload",
                context={"detail": str(exc)},
            ) from exc
        envelope = Envelope[WorkflowState](
            schema_version=_STATE_VERSION,
            written_at=utc_now(),
            classification=_STATE_SENSITIVITY,
            payload=payload,
        )
        return SecureObjectWrite(
            namespace=_STATE_NAMESPACE,
            object_key=_STATE_OBJECT_KEY,
            classification=_STATE_SENSITIVITY,
            schema_version=_STATE_VERSION,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
            expected_revision_id=expected_revision_id,
        )

    def save_writes(self, store: WorkflowSecureObjectStorePort, writes: tuple[SecureObjectWrite, ...]) -> None:
        store.save_many(writes)
        _clear_output_language_cache()

    def probe_state(self, store: WorkflowSecureObjectStorePort) -> WorkflowStateStorageProbe:
        try:
            metadata = store.peek_metadata(_STATE_NAMESPACE, _STATE_OBJECT_KEY)
        except StorageError:
            return WorkflowStateStorageProbe(metadata=None, state=None, envelope_readable=True)
        try:
            state, _revision_id = self.load_state(store)
        except (
            WorkflowError,
            ClassificationError,
            EnvelopeVersionError,
            ValidationError,
            SecretStoreError,
        ):
            state = None
            envelope_readable = False
        else:
            envelope_readable = True
        return WorkflowStateStorageProbe(
            metadata=metadata,
            state=state,
            envelope_readable=envelope_readable,
        )

    def delete_state(self, store: WorkflowSecureObjectStorePort) -> None:
        store.delete(_STATE_NAMESPACE, _STATE_OBJECT_KEY)
        _clear_output_language_cache()

    def is_revision_conflict(self, error: BaseException) -> TypeGuard[SecureObjectRevisionConflictError]:
        return isinstance(error, SecureObjectRevisionConflictError)

    def prepare_bucket_event_write(
        self,
        store: WorkflowSecureObjectStorePort,
        events: tuple[BucketEvent, ...],
    ) -> SecureObjectWrite:
        from .profile.buckets import BucketEventHistoryRepository

        # The events are stored as an object of their own: nothing recorded is read or rewritten.
        return BucketEventHistoryRepository(objects=_secure_objects(store)).append_write(events)

    def save_run(self, store: WorkflowSecureObjectStorePort, result: WorkflowResult) -> None:
        store.save_many((_run_write(result),))

    def load_run(self, store: WorkflowSecureObjectStorePort, run_id: str) -> WorkflowResult:
        record = store.load(
            _RUN_NAMESPACE,
            run_id,
            expected_class=_RUN_SENSITIVITY,
            max_supported_version=_RUN_VERSION,
        )
        if record is None:
            raise WorkflowError(
                translated_message="application.workflow.errors.run_not_found",
                context={"run_id": run_id},
            )
        envelope = _validate_workflow_run_envelope(record.payload)
        if envelope.payload.run_id != run_id:
            raise WorkflowError(
                translated_message="application.workflow.errors.run_identity_mismatch",
                context={"run_id": run_id},
            )
        return envelope.payload

    def list_runs(self, store: WorkflowSecureObjectStorePort) -> tuple[WorkflowResult, ...]:
        return tuple(
            _verified_run(record.payload, record.object_key)
            for record in store.list_records(
                _RUN_NAMESPACE,
                expected_class=_RUN_SENSITIVITY,
                max_supported_version=_RUN_VERSION,
            )
        )

    def page_runs(
        self, store: WorkflowSecureObjectStorePort, *, before_route_id: int | None, limit: int
    ) -> tuple[tuple[int, WorkflowResult], ...]:
        objects = _secure_objects(store)
        _require_run_routes(objects)
        return _run_page(objects, before_route_id=before_route_id, limit=limit)

    def run_count(self, store: WorkflowSecureObjectStorePort) -> int:
        objects = _secure_objects(store)
        _require_run_routes(objects)
        counted = objects.routed_row_count(_RUN_NAMESPACE, _RUN_LOOKUP)
        if counted is None:
            raise ProfileStoreNeedsUpgradeError(store="workflow-run")
        return counted


def _run_write(result: WorkflowResult) -> SecureObjectWrite:
    from ...application.workflow.run_models import WorkflowResult
    from .storage.crypto.encrypted_columns import secure_object_key_digest

    envelope = Envelope[WorkflowResult](
        schema_version=_RUN_VERSION,
        written_at=utc_now(),
        classification=_RUN_SENSITIVITY,
        payload=result,
    )
    return SecureObjectWrite(
        namespace=_RUN_NAMESPACE,
        object_key=result.run_id,
        classification=_RUN_SENSITIVITY,
        schema_version=_RUN_VERSION,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode("utf-8"),
        # The route value is stored as given, so it carries the run's keyed digest, never its id.
        routes=(SecureObjectRoute(lookup_key=_RUN_LOOKUP, value=secure_object_key_digest(result.run_id).hex()),),
    )


def _run_page(
    objects: SecureObjectRepository, *, before_route_id: int | None, limit: int
) -> tuple[tuple[int, WorkflowResult], ...]:
    return tuple(
        (route_id, _verified_run(record.payload, record.object_key))
        for route_id, record in objects.page_routed_records(
            _RUN_NAMESPACE,
            _RUN_LOOKUP,
            before_route_id=before_route_id,
            limit=limit,
            expected_class=_RUN_SENSITIVITY,
            max_supported_version=_RUN_VERSION,
        )
    )


def _verified_run(payload: bytes, object_key: bytes) -> WorkflowResult:
    from .storage.crypto.encrypted_columns import secure_object_key_digest

    result = _validate_workflow_run_envelope(payload).payload
    if secure_object_key_digest(result.run_id) != object_key:
        raise WorkflowError(
            translated_message="application.workflow.errors.run_identity_mismatch",
            context={"run_id": result.run_id},
        )
    return result


def _require_run_routes(objects: SecureObjectRepository) -> None:
    rows = objects.namespace_row_count(_RUN_NAMESPACE)
    routed = objects.routed_row_count(_RUN_NAMESPACE, _RUN_LOOKUP)
    if rows is None or routed is None or rows != routed:
        raise ProfileStoreNeedsUpgradeError(store="workflow-run")


def _run_ids_digest(run_ids: list[str]) -> str:
    return sha256_hex("\n".join(sorted(run_ids)).encode(UTF_8_ENCODING))


def adopt_workflow_run_routes(store: WorkflowSecureObjectStorePort) -> None:
    """Give every stored workflow run its lookup, once; a store holding them costs two keyed counts.

    The runs are rewritten unchanged with their lookup in one unit of work,
    then the store must agree: every run found by the lookup, by count and by
    digest of their run ids.

    Raises:
        ProfileStoreNeedsUpgradeError: The rewritten store does not agree.
    """
    objects = _secure_objects(store)
    rows = objects.namespace_row_count(_RUN_NAMESPACE)
    routed = objects.routed_row_count(_RUN_NAMESPACE, _RUN_LOOKUP)
    if rows is None or routed is None:
        raise ProfileStoreNeedsUpgradeError(store="workflow-run")
    if rows == routed:
        return
    runs = tuple(
        _verified_run(record.payload, record.object_key)
        for record in objects.list_records(
            _RUN_NAMESPACE, expected_class=_RUN_SENSITIVITY, max_supported_version=_RUN_VERSION
        )
    )
    if runs:
        objects.save_many(tuple(_run_write(run) for run in runs))
    served: list[str] = []
    before: int | None = None
    while page := _run_page(objects, before_route_id=before, limit=_ADOPTION_PAGE):
        served.extend(run.run_id for _route_id, run in page)
        before = page[-1][0]
    stored = [run.run_id for run in runs]
    if len(served) != len(stored) or _run_ids_digest(served) != _run_ids_digest(stored):
        raise ProfileStoreNeedsUpgradeError(store="workflow-run")


# The SQL store stack loads when a store is first opened, so composing this
# adapter costs nothing for a run that never reaches profile persistence.
def _active_bucket_store() -> WorkflowSecureObjectStorePort:
    from .storage.runtime_repository import secure_object_repository_for_active_bucket

    return secure_object_repository_for_active_bucket()


def _cold_bootstrap_store() -> WorkflowSecureObjectStorePort:
    from .storage.runtime_repository import secure_object_repository_for_cold_bootstrap_state

    return secure_object_repository_for_cold_bootstrap_state()


def build_workflow_persistence_port() -> WorkflowPersistencePort:
    """Build the stateless concrete workflow persistence adapter."""
    return _PersistenceWorkflow(
        active_store_factory=_active_bucket_store,
        cold_bootstrap_store_factory=_cold_bootstrap_store,
    )


__all__ = ["adopt_workflow_run_routes", "build_workflow_persistence_port"]
