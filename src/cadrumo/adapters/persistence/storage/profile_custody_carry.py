"""Concrete portable-profile custody carry over the encrypted substrate.

Core types:
:class:`~cadrumo.adapters.persistence.storage.envelope.contract.Envelope`.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ....application.calculations.observations_repository import (
    IvaWalletDecisionEnvelopePayload,
    iva_wallet_decision_event_key,
)
from ....application.filing.history_ports import FilingHistoryPorts
from ....application.filing.history_repository import ModeloHistoryRepository
from ....application.ledger.rule_repository import ledger_classification_rule_object_key
from ....application.live.borrador_100 import Borrador100Snapshot, borrador_100_snapshot_object_key
from ....application.live.expedientes import PersistedExpedientesSnapshot, expedientes_snapshot_object_key
from ....application.live.justificante import JustificanteCaptureSnapshot, justificante_capture_snapshot_object_key
from ....application.live.notifications import PersistedNotificationsSnapshot, notifications_snapshot_object_key
from ....application.live.verify import VerifyObservation, verify_observation_object_key
from ....application.modelo.m036_lifecycle import M036DeclarationResult, m036_declaration_object_key
from ....application.modelo.m145_communication_records import (
    M145CommunicationRecord,
    m145_communication_record_object_key,
)
from ....application.user_profile.custody_ports import ProfileCustodyCarryMaterial
from ....application.user_profile.repository import user_profile_snapshot_object_key
from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.storage_taxonomy import StorageCustodyProfile
from ....domain.calculations.registry.governed_fact_boundary import authority_context
from ....domain.evidence_consent.record import EvidenceConsentLedgerEntry, evidence_consent_ledger_entry_object_key
from ....domain.transactions.classification_rule import LedgerClassificationRule
from ....domain.user_profile.errors import ProfileExportError
from ....domain.user_profile.portable_export import CarriedSecureObject
from ....domain.user_profile.values import UserProfileSnapshot
from ...outbound.aeat.sede.observation_store import (
    filed_declaracion_observation_object_key,
    iva_compensation_wallet_observation_object_key,
)
from ...outbound.aeat.sede.schema import FiledDeclaracionObservation, IvaCompensationWalletObservation
from ..profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from ..profile.confirmation_records import confirmation_record_namespace_object_key
from ..profile.counterparty_establishment import CounterpartyEstablishmentRepository
from ..profile.credit_resolution_records import CreditResolutionRepositoryAdapter
from ..profile.extraction_drafts import extraction_draft_namespace_object_key
from ..profile.filing_drafts import ModeloDraftRepository
from ..profile.filing_history import FilingHistoryRepositoryAdapter
from ..profile.invoices import invoice_namespace_object_key
from ..profile.iva_compensation_history import IvaCompensationHistoryRepository
from ..profile.iva_remote_state import IvaRemoteStateAcquisitionManifestRepository
from ..profile.justificante import JustificanteRepository
from ..profile.m232_related_party_records import (
    Modelo232GuardRepositoryAdapter,
    Modelo232NoneRepositoryAdapter,
    Modelo232OperationRepositoryAdapter,
    Modelo232TurnoverRepositoryAdapter,
    m232_related_party_row_kind,
)
from ..profile.modelo_reconciliation import ModeloReconciliationRecordRepository
from ..profile.percepciones_observations import PercepcionObservationRepositoryAdapter
from ..profile.prevision_social_contribution_records import PrevisionSocialContributionRecordRepositoryAdapter
from ..profile.purchase_invoice_evidence import evidence_namespace_object_key
from ..profile.retencion_observations import RetencionObservationRepositoryAdapter
from ..profile.retencion_soportada_records import (
    RetencionSoportadaAbsenceRepositoryAdapter,
    RetencionSoportadaRecordRepositoryAdapter,
    is_retencion_soportada_absence_row,
)
from ..profile.submission import SubmissionRepository
from .attachment import unwrap_blob_payload
from .envelope.contract import Envelope
from .namespace_registry import STORAGE_NAMESPACE_REGISTRY
from .runtime_repository import secure_object_repository_for_bucket
from .secure_object_namespaces import (
    INVOICE_CATALOGUE_NAMESPACE,
    MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE,
    MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE,
    MODELO_FILING_RECORD_CATALOGUE_NAMESPACE,
    MODELO_WORK_UNIT_CATALOGUE_NAMESPACE,
    SECURE_OBJECT_CATALOGUE_KEY,
    TRANSACTION_CATALOGUE_NAMESPACE,
    USER_PROFILE_VALUE_NAMESPACE,
    SecureObjectNamespaceDefinition,
)
from .sql.secure_object_records import SecureObjectRecord

if TYPE_CHECKING:
    from ....domain.calculations.registry.authority import PinnedAuthorityOperation
    from ....domain.calculations.registry.authority_artifact import ProfileDecodeContext

_TYPED_CATEGORY_NAMESPACES: frozenset[str] = frozenset(
    {
        USER_PROFILE_VALUE_NAMESPACE.namespace,
        TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        MODELO_WORK_UNIT_CATALOGUE_NAMESPACE.namespace,
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
        # Rendering bodies travel inside the typed calculation revisions, which
        # export each rendering whole; the importing save stores them again.
        MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE.namespace,
        MODELO_FILING_RECORD_CATALOGUE_NAMESPACE.namespace,
    },
)

NaturalKeyResolver = Callable[[SecureObjectRecord, str], str]


class _BoundPayloadRepository[T: BaseModel](Protocol):
    """Structural contract for repositories used only to inspect carried keys."""

    @classmethod
    def payload_model(cls) -> type[T]:
        """Return the payload type wrapped by the repository."""
        ...

    def extract_identifier(self, payload: T) -> str:
        """Return the carried payload's natural identifier."""
        ...


def _canonical_b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


class _RetainedEvidenceBundleKey(BaseModel):
    """The natural key of an evidence bundle a profile stored before the product stopped writing them.

    Nothing reads or writes these records any more, but a stored profile can
    still hold them, and a full export must carry every populated namespace.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    bundle_id: str = Field(min_length=1)


def _envelope_payload[T: BaseModel](
    record: SecureObjectRecord,
    payload_type: type[T],
    *,
    validation_context: object | None = None,
) -> T:
    envelope_cls = Envelope[T].for_payload_type(payload_type)
    return envelope_cls.model_validate_json(
        record.payload.decode(UTF_8_ENCODING),
        context=validation_context,
    ).payload


def _bound_resolver[T: BaseModel](
    repo_factory: Callable[[], _BoundPayloadRepository[T]],
    *,
    validation_context: object | None = None,
) -> NaturalKeyResolver:
    """Parse one bound repository payload and recover its natural identifier."""

    def _resolve(record: SecureObjectRecord, _bucket_id: str) -> str:
        repository = repo_factory()
        payload = _envelope_payload(record, repository.payload_model(), validation_context=validation_context)
        return repository.extract_identifier(payload)

    return _resolve


def _snapshot_resolver[T: BaseModel](
    payload_type_factory: Callable[[], type[T]],
    object_key: Callable[[str, str], str],
    snapshot_id_attr: str = "snapshot_id",
    validation_context: object | None = None,
) -> NaturalKeyResolver:
    def _resolve(record: SecureObjectRecord, bucket_id: str) -> str:
        payload = _envelope_payload(record, payload_type_factory(), validation_context=validation_context)
        return object_key(bucket_id, getattr(payload, snapshot_id_attr))

    return _resolve


def _fixed_resolver(natural_key: str) -> NaturalKeyResolver:
    def _resolve(_record: SecureObjectRecord, _bucket_id: str) -> str:
        return natural_key

    return _resolve


def _blob_resolver(record: SecureObjectRecord, _bucket_id: str) -> str:
    return sha256_hex(unwrap_blob_payload(record.payload))


def _invoice_resolver(record: SecureObjectRecord, _bucket_id: str) -> str:
    # The namespace holds a row for each invoice, so the key is read from the object carried.
    return invoice_namespace_object_key(record.payload)


def _json_field_resolver(field: str) -> NaturalKeyResolver:
    def _resolve(record: SecureObjectRecord, _bucket_id: str) -> str:
        envelope = json.loads(record.payload.decode(UTF_8_ENCODING))
        return str(envelope["payload"][field])

    return _resolve


def _bucket_template_resolver(template: str) -> NaturalKeyResolver:
    def _resolve(_record: SecureObjectRecord, bucket_id: str) -> str:
        return template.format(bucket_id=bucket_id)

    return _resolve


def _sha256_payload_resolver(record: SecureObjectRecord, _bucket_id: str) -> str:
    return sha256_hex(record.payload)


def _natural_key_resolvers(
    *, bucket_id: str, profile_decode_context: ProfileDecodeContext, operation: PinnedAuthorityOperation
) -> dict[str, NaturalKeyResolver]:
    """Return the single natural-key resolver registry for carried namespaces."""
    resolvers: dict[str, NaturalKeyResolver] = {}

    resolvers["cadrumo.domain.attachments.blobs"] = _blob_resolver
    resolvers["cadrumo.domain.attachments.manifests"] = _json_field_resolver("sha256")
    resolvers[INVOICE_CATALOGUE_NAMESPACE.namespace] = _invoice_resolver

    def _observations_repo() -> CalculationObservationRepository:
        return CalculationObservationRepository()

    resolvers["cadrumo.calculations.observations"] = _bound_resolver(_observations_repo)

    def _iva_history_repo() -> IvaCompensationHistoryRepository:
        return IvaCompensationHistoryRepository()

    resolvers["cadrumo.calculations.iva_compensation.history"] = _bound_resolver(_iva_history_repo)

    def _iva_wallet_repo() -> IvaWalletDecisionRepository:
        return IvaWalletDecisionRepository(operation=operation)

    resolvers["cadrumo.calculations.iva_wallet.reconciliation_decisions"] = _bound_resolver(_iva_wallet_repo)

    def _iva_wallet_event_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        payload = _envelope_payload(record, IvaWalletDecisionEnvelopePayload)
        return iva_wallet_decision_event_key(payload.decision)

    resolvers["cadrumo.calculations.iva_wallet.reconciliation_decision_events"] = _iva_wallet_event_key

    def _reconciliation_records_repo() -> ModeloReconciliationRecordRepository:
        return ModeloReconciliationRecordRepository()

    resolvers["cadrumo.modelo.reconciliation.records"] = _bound_resolver(_reconciliation_records_repo)

    def _credit_resolution_repo() -> CreditResolutionRepositoryAdapter:
        return CreditResolutionRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    resolvers["cadrumo.modelo.credit_resolution.records"] = _bound_resolver(_credit_resolution_repo)

    def _event_history_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        # An appended segment names itself in its payload; the catalogue object has no such member.
        segment_id = json.loads(record.payload.decode(UTF_8_ENCODING))["payload"].get("segment_id")
        return SECURE_OBJECT_CATALOGUE_KEY if segment_id is None else f"segment:{segment_id}"

    resolvers["cadrumo.domain.buckets.event_history"] = _event_history_key

    def _justificante_metadata_repo() -> JustificanteRepository:
        return JustificanteRepository()

    resolvers["cadrumo.domain.justificante.metadata"] = _bound_resolver(_justificante_metadata_repo)

    def _retencion_repo() -> RetencionObservationRepositoryAdapter:
        return RetencionObservationRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    resolvers["cadrumo.retenciones.observations"] = _bound_resolver(_retencion_repo)

    def _percepciones_repo() -> PercepcionObservationRepositoryAdapter:
        return PercepcionObservationRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    resolvers["cadrumo.withholding.observations"] = _bound_resolver(_percepciones_repo)

    def _retencion_soportada_repo() -> RetencionSoportadaRecordRepositoryAdapter:
        return RetencionSoportadaRecordRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    def _retencion_soportada_absence_repo() -> RetencionSoportadaAbsenceRepositoryAdapter:
        return RetencionSoportadaAbsenceRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    record_resolver = _bound_resolver(_retencion_soportada_repo)
    absence_resolver = _bound_resolver(_retencion_soportada_absence_repo)

    def _retencion_soportada_row(record: SecureObjectRecord, row_bucket_id: str) -> str:
        # One namespace holds payer records and absence attestations; each row names its own kind.
        if is_retencion_soportada_absence_row(record.payload):
            return absence_resolver(record, row_bucket_id)
        return record_resolver(record, row_bucket_id)

    resolvers["cadrumo.renta.retencion_soportada.records"] = _retencion_soportada_row

    def _m232_operation_repo() -> Modelo232OperationRepositoryAdapter:
        return Modelo232OperationRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    def _m232_none_repo() -> Modelo232NoneRepositoryAdapter:
        return Modelo232NoneRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    def _m232_turnover_repo() -> Modelo232TurnoverRepositoryAdapter:
        return Modelo232TurnoverRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    def _m232_guard_repo() -> Modelo232GuardRepositoryAdapter:
        return Modelo232GuardRepositoryAdapter(objects=secure_object_repository_for_bucket(bucket_id))

    m232_by_kind = {
        Modelo232GuardRepositoryAdapter.row_kind: _bound_resolver(_m232_guard_repo),
        Modelo232NoneRepositoryAdapter.row_kind: _bound_resolver(_m232_none_repo),
        Modelo232TurnoverRepositoryAdapter.row_kind: _bound_resolver(_m232_turnover_repo),
    }
    m232_operation_resolver = _bound_resolver(_m232_operation_repo)

    def _m232_related_party_row(record: SecureObjectRecord, row_bucket_id: str) -> str:
        # One namespace holds operations, both statements and the guard rows; each row names its own kind.
        kind = m232_related_party_row_kind(record.payload)
        resolve = m232_by_kind.get(kind) if kind is not None else None
        return (resolve or m232_operation_resolver)(record, row_bucket_id)

    resolvers["cadrumo.modelo.m232.related_party"] = _m232_related_party_row

    def _prevision_social_contribution_repo() -> PrevisionSocialContributionRecordRepositoryAdapter:
        return PrevisionSocialContributionRecordRepositoryAdapter(
            objects=secure_object_repository_for_bucket(bucket_id)
        )

    resolvers["cadrumo.renta.prevision_social_contribution.records"] = _bound_resolver(
        _prevision_social_contribution_repo
    )

    def _filing_history_repo() -> ModeloHistoryRepository:
        return ModeloHistoryRepository(
            ports=FilingHistoryPorts(
                repository=FilingHistoryRepositoryAdapter(
                    objects=secure_object_repository_for_bucket(bucket_id),
                ),
                bucket_id=bucket_id,
            ),
        )

    resolvers["cadrumo.application.filing.history"] = _bound_resolver(_filing_history_repo)

    def _iva_remote_state_repo() -> IvaRemoteStateAcquisitionManifestRepository:
        return IvaRemoteStateAcquisitionManifestRepository()

    resolvers["cadrumo.application.live.iva_remote_state_acquisitions"] = _bound_resolver(_iva_remote_state_repo)

    def _retained_evidence_bundle_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        return _envelope_payload(record, _RetainedEvidenceBundleKey).bundle_id

    resolvers["cadrumo.application.evidence.bundles"] = _retained_evidence_bundle_key

    def _purchase_invoice_evidence_key(record: SecureObjectRecord, bucket_id: str) -> str:
        # The namespace holds a row per record and the head, so the key is read from the object carried.
        return evidence_namespace_object_key(record.payload, bucket_id)

    resolvers["cadrumo.application.ledger.purchase_invoice_evidence"] = _purchase_invoice_evidence_key

    def _classification_rule_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        rule = _envelope_payload(record, LedgerClassificationRule)
        return ledger_classification_rule_object_key(rule)

    resolvers["cadrumo.ledger.classification.rules"] = _classification_rule_key

    def _submission_repo() -> SubmissionRepository:
        return SubmissionRepository()

    resolvers["cadrumo.domain.submission.records"] = _bound_resolver(_submission_repo)

    def _draft_repo() -> ModeloDraftRepository:
        return ModeloDraftRepository()

    resolvers["cadrumo.domain.filing.drafts"] = _bound_resolver(_draft_repo)
    resolvers["cadrumo.domain.usage_ratios"] = _bucket_template_resolver("profile:{bucket_id}")
    resolvers["cadrumo.auth.apoderado"] = _bucket_template_resolver("{bucket_id}")

    resolvers.update(_live_snapshot_natural_key_resolvers(profile_decode_context=profile_decode_context))
    resolvers.update(_modelo_natural_key_resolvers())
    resolvers.update(_sede_natural_key_resolvers())
    resolvers.update(_ledger_extraction_natural_key_resolvers(operation=operation))
    return resolvers


def _live_snapshot_natural_key_resolvers(
    *, profile_decode_context: ProfileDecodeContext
) -> dict[str, NaturalKeyResolver]:
    def _justificante_payload() -> type[JustificanteCaptureSnapshot]:
        return JustificanteCaptureSnapshot

    def _justificante_key(bucket_id: str, snapshot_id: str) -> str:
        return justificante_capture_snapshot_object_key(bucket_id, snapshot_id)

    def _notifications_payload() -> type[PersistedNotificationsSnapshot]:
        return PersistedNotificationsSnapshot

    def _notifications_key(bucket_id: str, snapshot_id: str) -> str:
        return notifications_snapshot_object_key(bucket_id, snapshot_id)

    def _expedientes_payload() -> type[PersistedExpedientesSnapshot]:
        return PersistedExpedientesSnapshot

    def _expedientes_key(bucket_id: str, snapshot_id: str) -> str:
        return expedientes_snapshot_object_key(bucket_id, snapshot_id)

    def _borrador_payload() -> type[Borrador100Snapshot]:
        return Borrador100Snapshot

    def _borrador_key(bucket_id: str, snapshot_id: str) -> str:
        return borrador_100_snapshot_object_key(bucket_id, snapshot_id)

    def _verify_payload() -> type[VerifyObservation]:
        return VerifyObservation

    def _verify_key(bucket_id: str, observation_id: str) -> str:
        return verify_observation_object_key(bucket_id, observation_id)

    def _profile_snapshot_payload() -> type[UserProfileSnapshot]:
        return UserProfileSnapshot

    def _profile_snapshot_key(bucket_id: str, snapshot_id: str) -> str:
        return user_profile_snapshot_object_key(bucket_id, snapshot_id)

    return {
        "cadrumo.application.live.justificante_capture_snapshot": _snapshot_resolver(
            _justificante_payload,
            _justificante_key,
        ),
        "cadrumo.application.live.notifications_snapshot": _snapshot_resolver(
            _notifications_payload,
            _notifications_key,
        ),
        "cadrumo.application.live.expedientes_snapshot": _snapshot_resolver(
            _expedientes_payload,
            _expedientes_key,
        ),
        "cadrumo.application.live.borrador_100_snapshot": _snapshot_resolver(
            _borrador_payload,
            _borrador_key,
        ),
        "cadrumo.application.live.verify_observations": _snapshot_resolver(
            _verify_payload,
            _verify_key,
            snapshot_id_attr="observation_id",
        ),
        "cadrumo.application.user_profile.snapshot": _snapshot_resolver(
            _profile_snapshot_payload,
            _profile_snapshot_key,
            validation_context=profile_decode_context,
        ),
    }


def _modelo_natural_key_resolvers() -> dict[str, NaturalKeyResolver]:
    def _m036_payload() -> type[M036DeclarationResult]:
        return M036DeclarationResult

    def _m036_key(bucket_id: str, declaration_id: str) -> str:
        return m036_declaration_object_key(bucket_id, declaration_id)

    def _m145_communication_key(record: SecureObjectRecord, bucket_id: str) -> str:
        communication = _envelope_payload(record, M145CommunicationRecord)
        if communication.bucket_id != bucket_id:
            raise ValueError("Modelo 145 communication record bucket_id does not match its custody bucket")
        return m145_communication_record_object_key(
            communication.bucket_id,
            communication.communication_record_id,
        )

    return {
        "cadrumo.application.modelo.m036_declaration": _snapshot_resolver(
            _m036_payload,
            _m036_key,
            snapshot_id_attr="declaration_id",
        ),
        "cadrumo.application.modelo.m145_communication_record": _m145_communication_key,
    }


def _sede_natural_key_resolvers() -> dict[str, NaturalKeyResolver]:
    def _filed_observation_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        observation = _envelope_payload(record, FiledDeclaracionObservation)
        return filed_declaracion_observation_object_key(
            observation.modelo,
            observation.ejercicio,
            observation.period,
            observation.expediente_id,
        )

    def _iva_wallet_observation_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        observation = _envelope_payload(record, IvaCompensationWalletObservation)
        return iva_compensation_wallet_observation_object_key(
            observation.taxpayer_nif,
            observation.target_year,
            observation.target_period,
            observation.captured_at.isoformat(),
        )

    return {
        "cadrumo.outbound.aeat.sede.filed_declaration.artefacts": _sha256_payload_resolver,
        "cadrumo.outbound.aeat.sede.filed_declaration.observations": _filed_observation_key,
        "cadrumo.outbound.aeat.sede.iva_compensation_wallet.observations": _iva_wallet_observation_key,
    }


def _ledger_extraction_natural_key_resolvers(*, operation: PinnedAuthorityOperation) -> dict[str, NaturalKeyResolver]:
    resolvers: dict[str, NaturalKeyResolver] = {}

    def _extraction_draft_key(record: SecureObjectRecord, bucket_id: str) -> str:
        # The namespace holds a row per draft and the head, so the key is read from the object carried.
        return extraction_draft_namespace_object_key(record.payload, bucket_id)

    resolvers["cadrumo.application.ledger.extraction_draft"] = _extraction_draft_key

    def _confirmation_record_key(record: SecureObjectRecord, bucket_id: str) -> str:
        # The namespace holds a row per record and the head, so the key is read from the object carried.
        return confirmation_record_namespace_object_key(record.payload, bucket_id)

    resolvers["cadrumo.application.ledger.confirmation_record"] = _confirmation_record_key

    def _confirmed_counterparty_facts_repo() -> CounterpartyEstablishmentRepository:
        return CounterpartyEstablishmentRepository()

    resolvers["cadrumo.application.ledger.confirmed_counterparty_facts"] = _bound_resolver(
        _confirmed_counterparty_facts_repo,
        validation_context=authority_context(operation),
    )

    def _evidence_consent_ledger_key(record: SecureObjectRecord, _bucket_id: str) -> str:
        entry_payload = json.loads(record.payload.decode(UTF_8_ENCODING))["entry"]
        entry = EvidenceConsentLedgerEntry.model_validate_json(json.dumps(entry_payload))
        return evidence_consent_ledger_entry_object_key(entry)

    resolvers["cadrumo.adapters.outbound.llm.evidence_consent_ledger"] = _evidence_consent_ledger_key
    return resolvers


def _carried_namespace_definitions(
    profile: StorageCustodyProfile,
) -> tuple[SecureObjectNamespaceDefinition, ...]:
    return tuple(
        definition
        for definition in STORAGE_NAMESPACE_REGISTRY.namespaces_for_custody_profile(profile)
        if definition.namespace not in _TYPED_CATEGORY_NAMESPACES
    )


def _serialize_carried_objects(
    *,
    bucket_id: str,
    profile: StorageCustodyProfile,
    definitions: tuple[SecureObjectNamespaceDefinition, ...],
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
) -> tuple[CarriedSecureObject, ...]:
    repository = secure_object_repository_for_bucket(bucket_id)
    resolvers = _natural_key_resolvers(
        bucket_id=bucket_id,
        profile_decode_context=profile_decode_context,
        operation=operation,
    )
    carried: list[CarriedSecureObject] = []
    for definition in definitions:
        keys = repository.list_keys(definition.namespace)
        if not keys:
            continue
        resolver = resolvers.get(definition.namespace)
        if resolver is None and definition.default_object_key is not None:
            resolver = _fixed_resolver(definition.default_object_key)
        if resolver is None:
            raise ProfileExportError(
                translated_message="errors.fail.profile_export",
                context={
                    "namespace": definition.namespace,
                    "custody_profile": profile.value,
                    "natural_key_resolver_present": False,
                },
            )
        for record in repository.list_records(
            definition.namespace,
            expected_class=definition.sensitivity,
            max_supported_version=definition.schema_version,
        ):
            try:
                object_key = resolver(record, bucket_id)
            except Exception as exc:
                raise ProfileExportError(
                    translated_message="errors.fail.profile_export",
                    context={
                        "namespace": definition.namespace,
                        "resolver_error_type": type(exc).__name__,
                        "natural_key_resolved": False,
                    },
                ) from exc
            carried.append(
                CarriedSecureObject(
                    namespace=record.namespace,
                    object_key=object_key,
                    classification=record.classification,
                    schema_version=record.schema_version,
                    written_at=record.written_at,
                    payload_b64=_canonical_b64(record.payload),
                ),
            )
    return tuple(carried)


def collect_profile_custody_carry(
    *,
    bucket_id: str,
    profile: StorageCustodyProfile,
    profile_decode_context: ProfileDecodeContext,
    operation: PinnedAuthorityOperation,
) -> ProfileCustodyCarryMaterial:
    """Resolve persisted carry rows and coverage facts for one active bucket."""
    repository = secure_object_repository_for_bucket(bucket_id)
    populated_namespaces = tuple(repository.list_namespaces())
    row_counts_by_namespace = {namespace: len(repository.list_keys(namespace)) for namespace in populated_namespaces}
    definitions = _carried_namespace_definitions(profile)
    carried_namespace_set = frozenset(definition.namespace for definition in definitions)
    registered_namespaces = frozenset(definition.namespace for definition in STORAGE_NAMESPACE_REGISTRY.namespaces)
    carried_objects = _serialize_carried_objects(
        bucket_id=bucket_id,
        profile=profile,
        definitions=definitions,
        profile_decode_context=profile_decode_context,
        operation=operation,
    )
    return ProfileCustodyCarryMaterial(
        carried_objects=carried_objects,
        carried_namespaces=tuple(
            definition.namespace
            for definition in definitions
            if row_counts_by_namespace.get(definition.namespace, 0) > 0
        ),
        excluded_namespaces=tuple(
            namespace for namespace in populated_namespaces if namespace not in carried_namespace_set
        ),
        row_counts_by_namespace=MappingProxyType(row_counts_by_namespace),
        unclassified_namespaces=tuple(
            namespace for namespace in populated_namespaces if namespace not in registered_namespaces
        ),
    )


__all__ = ["collect_profile_custody_carry"]
