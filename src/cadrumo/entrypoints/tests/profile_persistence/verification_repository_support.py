"""Outer test composition for the modelo verification repository capability.

Application tests exercise the use case through its application-owned bundle
port.  The concrete encrypted repositories are assembled here, alongside the
other storage-runtime test composition helpers, so application test modules do
not add adapter imports merely to satisfy verification's required dependency.
"""

from __future__ import annotations

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.credit_resolution_records import CreditResolutionRepositoryAdapter
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.participation_index import TransactionParticipationIndexRepository
from cadrumo.adapters.persistence.profile.percepciones_observations import PercepcionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
from cadrumo.adapters.persistence.profile.retencion_observations import RetencionObservationRepositoryAdapter
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.profile.workflow_gate import build_workflow_gate_ports
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.runtime_repository import (
    secure_object_repository_for_active_bucket,
)
from cadrumo.application.aggregation.percepciones_observations_repository import PercepcionObservationPorts
from cadrumo.application.aggregation.retencion_observations_repository import RetencionObservationPorts
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.application.modelo.verification_repository_ports import VerificationRepositoryBundle
from cadrumo.application.workflow.persistence import WorkflowRunRepository
from cadrumo.core.bucket_pointer import resolve_active_bucket_id
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.entrypoints.adapter_composition_ports import build_draft_review_ports
from cadrumo.entrypoints.adapter_composition_work_ports import (
    build_ledger_membership_ports,
    build_verification_publication,
)


def build_test_verification_repository_bundle() -> VerificationRepositoryBundle:
    """Compose the real adapter bundle over the active isolated test bucket."""
    bucket_id = resolve_active_bucket_id()
    if bucket_id is None:
        raise AssertionError("verification tests require an active profile bucket")
    objects = secure_object_repository_for_active_bucket()
    transaction_repository = TransactionCatalogueRepository(bucket_id=bucket_id, objects=objects)
    publication_source_epoch, commit_publication = build_verification_publication(objects)
    with bundled_indexed_authority().operation() as operation:
        return VerificationRepositoryBundle(
            calculation=CalculationRevisionCatalogueRepository(bucket_id=bucket_id, objects=objects),
            work_unit=WorkUnitCatalogueRepository(bucket_id=bucket_id, objects=objects),
            filing=ModeloRecordCatalogueRepository(bucket_id=bucket_id, objects=objects),
            transaction=transaction_repository,
            verification=VerificationReportCatalogueRepository(bucket_id=bucket_id, objects=objects),
            bucket_event=BucketEventHistoryRepository(objects=objects),
            observation=CalculationObservationRepository(objects=objects),
            iva_compensation_history=IvaCompensationHistoryRepository(objects=objects),
            iva_compensation_decision=IvaWalletDecisionRepository(objects=objects, operation=operation),
            participation_index=TransactionParticipationIndexRepository(bucket_id=bucket_id, objects=objects),
            workflow_run=WorkflowRunRepository(objects=objects),
            justificante=JustificanteRepository(objects=objects),
            draft_review_ports=build_draft_review_ports(bucket_id=bucket_id, operation=operation),
            workflow_gate_ports=build_workflow_gate_ports(bucket_id=bucket_id),
            retencion_observation_ports=RetencionObservationPorts(
                repository=RetencionObservationRepositoryAdapter(objects=objects),
            ),
            percepcion_observation_ports=PercepcionObservationPorts(
                repository=PercepcionObservationRepositoryAdapter(objects=objects),
            ),
            ledger_membership_ports=build_ledger_membership_ports(
                bucket_id=bucket_id, transaction_repository=transaction_repository
            ),
            credit_resolution=CreditResolutionRepositoryAdapter(objects=objects),
            prorrata_register=ProrrataRegisterRepository(bucket_id=bucket_id, objects=objects),
            attachment=AttachmentStore(objects=objects),
            publication_source_epoch=publication_source_epoch,
            commit_publication=commit_publication,
        )


def build_test_certificate_secret_backend_factory() -> InMemoryCertificateSecretBackendFactory:
    """Compose the application certificate-secret fake for one test call."""
    return InMemoryCertificateSecretBackendFactory()


__all__ = [
    "build_test_certificate_secret_backend_factory",
    "build_test_verification_repository_bundle",
]
