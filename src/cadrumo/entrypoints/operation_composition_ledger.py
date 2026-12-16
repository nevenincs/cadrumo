"""Sole production composition seam for the supervised operation platform.

Every registered operation is built by one named composition group, one per
owning operation module. A group imports its builders inside its own function,
so composing one group costs only that operation family's imports. The eager
production registry composes every group; the manifest-backed registry answers
contracts from the generated manifest and composes a group only when one of
its operations is used.

Core types: :class:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..application.operations.contract_manifest import (
    OperationGroupBuild,
)
from ..domain.transactions.ledger_walk import every_transaction

if TYPE_CHECKING:
    from cadrumo_client.contracts.model_runs import ModelRunLane, ModelRunTaskKind

    from ..application.ledger.classification_job_ports import ClassificationJobReader, ClassificationJobReaderFactory
    from ..application.ledger.classification_job_repository import ClassificationJobRepository
    from ..application.ledger.import_operation import LedgerImportOperationPorts
    from ..application.ledger.llm_review_execution import LedgerLlmOperationPorts
    from ..application.ledger.read_ports import LedgerReadPortsFactory
    from ..core.config import Settings
    from ..core.model_roles import ModelRole
    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..domain.transactions.classification_job import ClassificationJobConsent, ClassificationJobLane
    from .ledger_classification_consent_composition import LedgerClassificationConsentGrants


from .operation_composition_inputs import (
    OperationCompositionInputs,
    built,
    supplied,
)


def compose_workflow_run_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose workflow run read operation."""
    from ..application.workflow.run_read_operation import (
        build_workflow_run_list_definition,
        build_workflow_run_list_registration,
        build_workflow_run_read_definition,
        build_workflow_run_read_registration,
    )

    runs = inputs.workflow_runs()
    read = build_workflow_run_read_definition(runs)
    listing = build_workflow_run_list_definition(runs)
    return built(
        (read, listing),
        (build_workflow_run_read_registration(read, runs), build_workflow_run_list_registration(listing, runs)),
    )


def compose_workflow_resume_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose workflow resume operation."""
    from ..application.workflow.resume_operation import (
        build_workflow_resume_definition,
        build_workflow_resume_registration,
    )

    definition = build_workflow_resume_definition(inputs.workflow_runs(), inputs.calculation_actions())
    return built((definition,), (build_workflow_resume_registration(definition),))


def compose_overview_pipeline_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose overview pipeline operation."""
    from ..application.overview.pipeline_operation import (
        build_overview_pipeline_definition,
        build_overview_pipeline_registration,
    )
    from .overview_pipeline_composition import build_pipeline_read_ports

    definition = build_overview_pipeline_definition(
        supplied(inputs.pipeline_read_ports_factory, build_pipeline_read_ports)
    )
    return built((definition,), (build_overview_pipeline_registration(definition),))


def compose_overview_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose overview read operation."""
    from ..application.overview.read_operation import build_overview_read_definition, build_overview_read_registration
    from ..application.overview.read_request import OverviewReadKind
    from .overview_read_composition import build_overview_read_ports

    ports = supplied(inputs.overview_read_ports_factory, build_overview_read_ports)
    definitions = tuple(build_overview_read_definition(kind, ports) for kind in OverviewReadKind)
    return built(definitions, (build_overview_read_registration(definition) for definition in definitions))


# -- invoices ----------------------------------------------------------------------------------------------------------


def compose_invoices_catalogue_add_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose invoices catalogue add operation."""
    from ..adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
    from ..application.invoices.catalogue_add_operation import (
        build_invoice_add_definition,
        build_invoice_add_registration,
    )

    definition = build_invoice_add_definition(
        supplied(inputs.invoice_creation_ports_factory, build_catalogue_creation_ports),
        execution_caller_reader=inputs.execution_caller_reader,
    )
    return built((definition,), (build_invoice_add_registration(definition),))


def compose_invoices_catalogue_intake_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose invoices catalogue intake operation."""
    from ..application.invoices.catalogue_intake_operation import (
        build_invoice_import_definition,
        build_invoice_import_stream_definition,
        build_invoice_intake_registration,
        build_invoice_wizard_definition,
    )
    from .invoice_intake_operation_composition import build_invoice_intake_ports

    imported = build_invoice_import_definition(build_invoice_intake_ports)
    streamed = build_invoice_import_stream_definition(build_invoice_intake_ports)
    wizard = build_invoice_wizard_definition(
        build_invoice_intake_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    definitions = (imported, streamed, wizard)
    return built(definitions, tuple(build_invoice_intake_registration(definition) for definition in definitions))


def compose_ledger_invoice_duplicate_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read of the stored invoice a document may already be."""
    from ..application.invoices.duplicate_check_operation import (
        build_ledger_invoice_duplicate_definition,
        build_ledger_invoice_duplicate_registration,
    )

    definition = build_ledger_invoice_duplicate_definition(inputs.invoice_inspection())
    return built((definition,), (build_ledger_invoice_duplicate_registration(definition),))


def compose_ledger_invoice_match_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read of which movement settles which invoice."""
    from ..application.invoices.payment_match_operation import (
        build_ledger_invoice_match_definition,
        build_ledger_invoice_match_registration,
    )

    definition = build_ledger_invoice_match_definition(inputs.invoice_inspection())
    return built((definition,), (build_ledger_invoice_match_registration(definition),))


def compose_invoices_catalogue_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose invoices catalogue read operation."""
    from ..application.invoices.catalogue_read_operation import (
        build_invoice_list_definition,
        build_invoice_list_registration,
        build_invoice_view_definition,
        build_invoice_view_registration,
    )

    inspection = inputs.invoice_inspection()
    listing = build_invoice_list_definition(inspection)
    view = build_invoice_view_definition(inspection)
    return built((listing, view), (build_invoice_list_registration(listing), build_invoice_view_registration(view)))


def compose_invoices_catalogue_remove_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose invoices catalogue remove operation."""
    from ..application.invoices.catalogue_remove_operation import (
        build_invoice_remove_definition,
        build_invoice_remove_registration,
    )

    definition = build_invoice_remove_definition(inputs.invoice_lifecycle())
    return built((definition,), (build_invoice_remove_registration(definition),))


def compose_invoices_catalogue_update_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose invoices catalogue update operation."""
    from ..application.invoices.catalogue_update_operation import (
        build_invoice_update_definition,
        build_invoice_update_registration,
    )

    definition = build_invoice_update_definition(
        inputs.invoice_lifecycle(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_invoice_update_registration(definition),))


def compose_invoices_document_attach_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the custody write that keeps a document as an invoice's source."""
    from ..adapters.persistence.profile.catalogue_creation import build_catalogue_document_association
    from ..application.invoices.document_attach_operation import (
        InvoiceDocumentAttachPorts,
        build_invoice_document_attach_definition,
        build_invoice_document_attach_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    lifecycle = inputs.invoice_lifecycle()
    attachments = inputs.attachments()

    def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceDocumentAttachPorts:
        return InvoiceDocumentAttachPorts(
            evidence=build_ledger_evidence_ports(bucket_id=bucket_id),
            invoice_reader=lifecycle(bucket_id=bucket_id, operation=operation).read_ports.invoice_reader,
            attachment_store=attachments(bucket_id),
            associate=build_catalogue_document_association(bucket_id=bucket_id),
        )

    definition = build_invoice_document_attach_definition(ports, execution_caller_reader=inputs.execution_caller_reader)
    return built((definition,), (build_invoice_document_attach_registration(definition),))


def compose_invoice_figures_preview_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read that answers an invoice draft with the backend's own figures."""
    from ..adapters.persistence.profile.catalogue_creation import CatalogueCreationRateProviderAdapter
    from ..application.exchange_rate_provider import exchange_rate_provider
    from ..application.invoices.figures_preview_operation import (
        build_invoice_figures_preview_definition,
        build_invoice_figures_preview_registration,
    )

    del inputs
    definition = build_invoice_figures_preview_definition(
        lambda: CatalogueCreationRateProviderAdapter(provider=exchange_rate_provider())
    )
    return built((definition,), (build_invoice_figures_preview_registration(definition),))


def compose_invoice_presented_declarations_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read that names the presented declarations an invoice's dates fall in."""
    from cadrumo_client.contracts.access_refusals import AccessDenialCode

    from ..application.invoices.presented_declarations_operation import (
        PresentedFilingRecords,
        build_invoice_presented_declarations_definition,
        build_invoice_presented_declarations_registration,
    )
    from ..application.user_profile.access_errors import ProfileAccessRefusedError

    bundle = inputs.verification_bundle()

    def read(bucket_id: str, operation: PinnedAuthorityOperation) -> PresentedFilingRecords:
        repositories = bundle(bucket_id, operation=operation)
        if repositories.work_unit.bucket_id != bucket_id or repositories.calculation.bucket_id != bucket_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return PresentedFilingRecords(
            work_units=repositories.work_unit.load().work_units,
            revisions=repositories.calculation.load(operation=operation).revisions,
        )

    definition = build_invoice_presented_declarations_definition(read)
    return built((definition,), (build_invoice_presented_declarations_registration(definition),))


# -- ledger ------------------------------------------------------------------------------------------------------------


def compose_ledger_evidence_followup_registration(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence followup registration."""
    from ..application.ledger.evidence_followup_registration import (
        build_ledger_evidence_followup_definitions,
        build_ledger_evidence_followup_registrations,
        build_ledger_evidence_review_summary_definition,
        build_ledger_evidence_review_summary_registration,
    )
    from .evidence_followup_operation_composition import build_ledger_evidence_followup_operation_ports

    ports = inputs.evidence_followup_ports or build_ledger_evidence_followup_operation_ports(
        settings=inputs.resolved_settings
    )
    followups = build_ledger_evidence_followup_definitions(ports)
    summary = build_ledger_evidence_review_summary_definition(ports)
    return built(
        (*followups, summary),
        (
            *build_ledger_evidence_followup_registrations(followups),
            build_ledger_evidence_review_summary_registration(summary),
        ),
    )


def compose_ledger_evidence_ingestion_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence ingestion operation."""
    from ..application.ledger.evidence_ingestion_operation import (
        build_ledger_evidence_ingestion_definitions,
        build_ledger_evidence_ingestion_registrations,
    )
    from .ledger_evidence_ingestion_operation_composition import build_ledger_evidence_ingestion_operation_ports

    del inputs
    definitions = build_ledger_evidence_ingestion_definitions(build_ledger_evidence_ingestion_operation_ports)
    return built(definitions, build_ledger_evidence_ingestion_registrations(definitions))


def compose_ledger_rule_trial_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read that tries an unsaved rule pattern with the rule engine."""
    from ..application.ledger.rule_trial_operation import (
        build_ledger_rule_trial_definition,
        build_ledger_rule_trial_registration,
    )

    del inputs
    definition = build_ledger_rule_trial_definition()
    return built((definition,), (build_ledger_rule_trial_registration(definition),))


def compose_ledger_split_check_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read that answers an unsaved split the way the split writer would take it."""
    from ..application.ledger.split_check_operation import (
        build_ledger_split_check_definition,
        build_ledger_split_check_registration,
    )

    del inputs
    definition = build_ledger_split_check_definition()
    return built((definition,), (build_ledger_split_check_registration(definition),))


def compose_ledger_staged_check_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read that answers staged ledger work the way the writers would take it."""
    from ..application.ledger.staged_check_operation import (
        build_ledger_staged_check_definition,
        build_ledger_staged_check_registration,
    )

    definition = build_ledger_staged_check_definition(inputs.ledger_reads())
    return built((definition,), (build_ledger_staged_check_registration(definition),))


def compose_ledger_entry_options_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the read of the ledger entry vocabularies."""
    from ..application.ledger.entry_options_operation import (
        build_ledger_entry_options_definition,
        build_ledger_entry_options_registration,
    )
    from .ledger_action_composition import load_entry_option_profile_facts

    del inputs
    definition = build_ledger_entry_options_definition(load_entry_option_profile_facts)
    return built((definition,), (build_ledger_entry_options_registration(definition),))


def compose_ledger_ratios_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger ratios operation."""
    from ..application.ledger.ratios_operation import (
        build_ledger_ratios_eligible_definition,
        build_ledger_ratios_eligible_registration,
        build_ledger_ratios_list_definition,
        build_ledger_ratios_list_registration,
        build_ledger_ratios_set_definition,
        build_ledger_ratios_set_registration,
        build_ledger_ratios_unset_definition,
        build_ledger_ratios_unset_registration,
        build_ledger_ratios_validate_definition,
        build_ledger_ratios_validate_registration,
    )

    caller = inputs.execution_caller_reader
    listing = build_ledger_ratios_list_definition()
    ratios_set = build_ledger_ratios_set_definition(execution_caller_reader=caller)
    unset = build_ledger_ratios_unset_definition(execution_caller_reader=caller)
    eligible = build_ledger_ratios_eligible_definition()
    validate = build_ledger_ratios_validate_definition()
    return built(
        (listing, ratios_set, unset, eligible, validate),
        (
            build_ledger_ratios_list_registration(listing),
            build_ledger_ratios_set_registration(ratios_set),
            build_ledger_ratios_unset_registration(unset),
            build_ledger_ratios_eligible_registration(eligible),
            build_ledger_ratios_validate_registration(validate),
        ),
    )


def compose_ledger_llm_diagnostics_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger llm diagnostics operation."""
    from ..application.ledger.llm_diagnostics_operation import (
        build_ledger_llm_diagnostics_definition,
        build_ledger_llm_diagnostics_registration,
    )
    from .ledger_llm_diagnostics_composition import build_ledger_llm_diagnostics_operation_ports

    del inputs
    definition = build_ledger_llm_diagnostics_definition(build_ledger_llm_diagnostics_operation_ports)
    return built((definition,), (build_ledger_llm_diagnostics_registration(definition),))


def compose_ledger_status_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger status operation."""
    from ..application.ledger.status_operation import build_ledger_status_definition, build_ledger_status_registration

    definition = build_ledger_status_definition(inputs.ledger_actions(), inputs.verification_bundle())
    return built((definition,), (build_ledger_status_registration(definition),))


def compose_ledger_history_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger history operation."""
    from ..application.ledger.history_operation import (
        build_ledger_history_definition,
        build_ledger_history_registration,
        build_ledger_history_typed_definition,
        build_ledger_history_typed_registration,
    )

    reads = inputs.ledger_reads()
    history = build_ledger_history_definition(reads)
    typed = build_ledger_history_typed_definition(reads)
    return built(
        (history, typed), (build_ledger_history_registration(history), build_ledger_history_typed_registration(typed))
    )


def compose_ledger_export_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger export operation."""
    from ..application.ledger.export_operation import build_ledger_export_definition, build_ledger_export_registration
    from .ledger_export_link_operation_composition import build_ledger_export_link_operation_ports

    definition = build_ledger_export_definition(
        build_ledger_export_link_operation_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_export_registration(definition),))


def compose_ledger_link_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger link operation."""
    from ..application.ledger.link_operation import build_ledger_link_definition, build_ledger_link_registration
    from .ledger_export_link_operation_composition import build_ledger_export_link_operation_ports

    definition = build_ledger_link_definition(
        build_ledger_export_link_operation_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_link_registration(definition),))


def compose_ledger_unlink_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger unlink operation."""
    from ..application.ledger.unlink_operation import build_ledger_unlink_definition, build_ledger_unlink_registration
    from .ledger_export_link_operation_composition import build_ledger_export_link_operation_ports

    definition = build_ledger_unlink_definition(
        build_ledger_export_link_operation_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_unlink_registration(definition),))


def compose_ledger_import_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger import operation."""
    from ..application.exchange_rate_provider import exchange_rate_provider
    from ..application.ledger.import_operation import (
        LedgerImportOperationPorts,
        build_ledger_import_definition,
        build_ledger_import_registration,
    )
    from ..application.ledger.import_stream_operation import (
        build_ledger_import_stream_definition,
        build_ledger_import_stream_registration,
    )
    from ..domain.currency.service import CurrencyNormalizationService
    from .ledger_action_composition import compose_ledger_import_ports

    ledger_actions, own_accounts = inputs.ledger_actions(), inputs.own_accounts

    def import_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerImportOperationPorts:
        ledger_ports = ledger_actions(bucket_id=bucket_id, operation=operation)
        return LedgerImportOperationPorts(
            import_ports=compose_ledger_import_ports(),
            transaction_repository=ledger_ports.transaction_repository,
            bucket_event_repository=ledger_ports.bucket_event_repository,
            currency_normalizer=CurrencyNormalizationService(rate_provider=exchange_rate_provider()),
            operation=operation,
            own_accounts=own_accounts(bucket_id=bucket_id),
        )

    definition = build_ledger_import_definition(import_ports, execution_caller_reader=inputs.execution_caller_reader)
    streamed = build_ledger_import_stream_definition(
        import_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    return built(
        (definition, streamed),
        (build_ledger_import_registration(definition), build_ledger_import_stream_registration(streamed)),
    )


def compose_ledger_add_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger add operation."""
    from ..application.ledger.add_operation import build_ledger_add_definition, build_ledger_add_registration
    from .adapter_composition_ports import build_prorrata_register_repository

    definition = build_ledger_add_definition(
        inputs.ledger_actions(),
        build_prorrata_register_repository,
        inputs.own_accounts,
        execution_caller_reader=inputs.execution_caller_reader,
    )
    return built((definition,), (build_ledger_add_registration(definition),))


def compose_ledger_allocate_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger allocate operation."""
    from ..application.ledger.allocate_operation import (
        build_ledger_allocate_definition,
        build_ledger_allocate_registration,
    )

    definition = build_ledger_allocate_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_allocate_registration(definition),))


def compose_ledger_classify_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger classify operation."""
    from ..application.ledger.classify_operation import (
        build_ledger_classify_definition,
        build_ledger_classify_registration,
    )

    definition = build_ledger_classify_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_classify_registration(definition),))


def compose_ledger_operator_iva_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger operator iva operation."""
    from ..application.ledger.operator_iva_operation import (
        build_ledger_operator_iva_definition,
        build_ledger_operator_iva_registration,
    )

    definition = build_ledger_operator_iva_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_operator_iva_registration(definition),))


def compose_ledger_llm_review_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger llm review operation."""
    from ..application.ledger.llm_review_contracts import (
        LEDGER_CLASSIFY_REVIEW_DEFINITION_ID,
        LEDGER_SPLIT_REVIEW_DEFINITION_ID,
    )
    from ..application.ledger.llm_review_execution import LedgerLlmOperationPorts
    from ..application.ledger.llm_review_operation import (
        build_ledger_llm_review_definition,
        build_ledger_llm_review_registration,
    )

    ledger_actions, settings = inputs.ledger_actions(), inputs.resolved_settings

    def llm_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerLlmOperationPorts:
        from .ledger_llm_composition import compose_ledger_llm

        return LedgerLlmOperationPorts(
            ledger=ledger_actions(bucket_id=bucket_id, operation=operation),
            llm=compose_ledger_llm(bucket_id=bucket_id, settings=settings, operation=operation).ports,
            settings=settings,
        )

    caller = inputs.execution_caller_reader
    classify = build_ledger_llm_review_definition(
        LEDGER_CLASSIFY_REVIEW_DEFINITION_ID, llm_ports, execution_caller_reader=caller
    )
    split = build_ledger_llm_review_definition(
        LEDGER_SPLIT_REVIEW_DEFINITION_ID, llm_ports, execution_caller_reader=caller
    )
    return built(
        (classify, split), (build_ledger_llm_review_registration(classify), build_ledger_llm_review_registration(split))
    )


def compose_ledger_classification_job_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the enqueue, cancel, retry and dismiss of ledger classification jobs."""
    from ..application.ledger.classification_job_contracts import (
        LEDGER_CLASSIFY_JOB_CANCEL_DEFINITION_ID,
        LEDGER_CLASSIFY_JOB_DISMISS_DEFINITION_ID,
        LEDGER_CLASSIFY_JOB_RETRY_DEFINITION_ID,
    )
    from ..application.ledger.classification_job_operation import (
        build_ledger_classify_job_change_definition,
        build_ledger_classify_job_change_registration,
        build_ledger_classify_job_enqueue_definition,
        build_ledger_classify_job_enqueue_registration,
    )
    from ..application.ledger.classification_job_ports import ClassificationJobEnqueuePorts
    from ..domain.transactions.models import TransactionCatalogue
    from .ledger_classification_consent_composition import LedgerClassificationConsentGrants

    jobs, reads = _classification_job_repository, inputs.ledger_reads()

    def movements(*, bucket_id: str, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return every_transaction(
            reads(bucket_id=bucket_id, operation=operation).transaction_repository, operation=operation
        )

    enqueue = build_ledger_classify_job_enqueue_definition(
        ClassificationJobEnqueuePorts(
            jobs=jobs,
            movements=movements,
            resolve_lane=_resolve_reading_lane,
            consent=LedgerClassificationConsentGrants(),
        )
    )
    changes = tuple(
        build_ledger_classify_job_change_definition(definition_id, jobs)
        for definition_id in (
            LEDGER_CLASSIFY_JOB_CANCEL_DEFINITION_ID,
            LEDGER_CLASSIFY_JOB_RETRY_DEFINITION_ID,
            LEDGER_CLASSIFY_JOB_DISMISS_DEFINITION_ID,
        )
    )
    return built(
        (enqueue, *changes),
        (
            build_ledger_classify_job_enqueue_registration(enqueue),
            *(build_ledger_classify_job_change_registration(definition) for definition in changes),
        ),
    )


def compose_ledger_classification_job_run_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the cooperative run of one ledger classification job."""
    from ..application.ledger.classification_job_ports import ClassificationJobRunPorts
    from ..application.ledger.classification_job_run import (
        build_ledger_classify_job_run_definition,
        build_ledger_classify_job_run_registration,
    )
    from .ledger_classification_consent_composition import LedgerClassificationConsentGrants

    grants = LedgerClassificationConsentGrants()
    readers = _classification_job_readers(settings=inputs.resolved_settings, reads=inputs.ledger_reads(), grants=grants)
    definition = build_ledger_classify_job_run_definition(
        ClassificationJobRunPorts(
            jobs=_classification_job_repository, readers=readers, resolve_lane=_resolve_reading_lane, consent=grants
        )
    )
    return built((definition,), (build_ledger_classify_job_run_registration(definition),))


def compose_ledger_classification_job_consent_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the grant and the withdrawal of a ledger classification job's off-host reads."""
    from ..application.ledger.classification_job_consent_operation import (
        build_ledger_classify_job_authorise_definition,
        build_ledger_classify_job_consent_registration,
        build_ledger_classify_job_revoke_consent_definition,
    )
    from ..application.ledger.classification_job_ports import ClassificationJobConsentPorts
    from .ledger_classification_consent_composition import LedgerClassificationConsentGrants

    del inputs
    ports = ClassificationJobConsentPorts(
        jobs=_classification_job_repository,
        resolve_lane=_resolve_reading_lane,
        consent=LedgerClassificationConsentGrants(),
    )
    authorise = build_ledger_classify_job_authorise_definition(ports)
    revoke = build_ledger_classify_job_revoke_consent_definition(ports)
    return built(
        (authorise, revoke),
        (
            build_ledger_classify_job_consent_registration(authorise),
            build_ledger_classify_job_consent_registration(revoke),
        ),
    )


def compose_ledger_classification_job_apply_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the apply of the classification proposals a person accepted from a job."""
    from ..application.ledger.classification_job_apply_operation import (
        build_ledger_classify_job_apply_definition,
        build_ledger_classify_job_apply_registration,
    )
    from ..application.ledger.classification_job_ports import ClassificationJobApplyPorts

    definition = build_ledger_classify_job_apply_definition(
        ClassificationJobApplyPorts(jobs=_classification_job_repository, ledger=inputs.ledger_actions()),
        execution_caller_reader=inputs.execution_caller_reader,
    )
    return built((definition,), (build_ledger_classify_job_apply_registration(definition),))


def compose_ledger_classification_job_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the reads of one ledger classification job and of the profile's newest jobs."""
    from ..application.ledger.classification_job_read_operation import (
        build_ledger_classify_job_list_definition,
        build_ledger_classify_job_list_registration,
        build_ledger_classify_job_read_definition,
        build_ledger_classify_job_read_registration,
    )

    del inputs
    jobs = _classification_job_repository
    read = build_ledger_classify_job_read_definition(jobs)
    listing = build_ledger_classify_job_list_definition(jobs)
    return built(
        (read, listing),
        (build_ledger_classify_job_read_registration(read), build_ledger_classify_job_list_registration(listing)),
    )


def _classification_job_repository(*, bucket_id: str) -> ClassificationJobRepository:
    """Bind one profile's classification jobs to that profile's own encrypted store."""
    from ..adapters.persistence.profile.classification_jobs import ClassificationJobRepositoryAdapter
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket

    return ClassificationJobRepositoryAdapter(
        objects=secure_object_repository_for_bucket(bucket_id), bucket_id=bucket_id
    )


async def _resolve_reading_lane(role: ModelRole, *, task_kind: ModelRunTaskKind) -> ModelRunLane:
    """Look up a job's reading lane, loading the model-reading composition only when a job asks."""
    from .ledger_llm_composition import resolve_reading_lane

    return await resolve_reading_lane(role, task_kind=task_kind)


def _classification_job_readers(
    *, settings: Settings, reads: LedgerReadPortsFactory, grants: LedgerClassificationConsentGrants
) -> ClassificationJobReaderFactory:
    """Bind a run's reader, loading the model-reading composition only when a run composes one."""

    def compose(
        *,
        bucket_id: str,
        operation: PinnedAuthorityOperation,
        lane: ClassificationJobLane,
        consent: ClassificationJobConsent | None,
        job_id: str,
    ) -> ClassificationJobReader:
        from .ledger_llm_composition import classification_job_reader_factory

        readers = classification_job_reader_factory(settings=settings, reads=reads, grants=grants)
        return readers(bucket_id=bucket_id, operation=operation, lane=lane, consent=consent, job_id=job_id)

    return compose


def compose_ledger_bulk_classify_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger bulk classify operation."""
    from ..application.ledger.bulk_classify_operation import (
        build_ledger_bulk_classify_definition,
        build_ledger_bulk_classify_registration,
    )

    definition = build_ledger_bulk_classify_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_bulk_classify_registration(definition),))


def compose_ledger_batch_update_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the ledger batch edit preview and its reviewed write."""
    from ..application.ledger.batch_update_operation import (
        build_ledger_batch_update_definition,
        build_ledger_batch_update_preview_definition,
        build_ledger_batch_update_preview_registration,
        build_ledger_batch_update_registration,
    )

    ports = inputs.ledger_actions()
    preview = build_ledger_batch_update_preview_definition(
        ports, execution_caller_reader=inputs.execution_caller_reader
    )
    write = build_ledger_batch_update_definition(ports, execution_caller_reader=inputs.execution_caller_reader)
    return built(
        (preview, write),
        (build_ledger_batch_update_preview_registration(preview), build_ledger_batch_update_registration(write)),
    )


def compose_ledger_row_batch_operations(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the batch forms of ledger exclude, link and attach."""
    from ..application.ledger.row_batch_contracts import (
        LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
        LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
        LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
    )
    from ..application.ledger.row_batch_operation import (
        build_ledger_row_batch_definition,
        build_ledger_row_batch_registration,
    )

    ports = inputs.ledger_actions()
    definitions = tuple(
        build_ledger_row_batch_definition(operation_id, ports, execution_caller_reader=inputs.execution_caller_reader)
        for operation_id in (
            LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
            LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
            LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
        )
    )
    return built(definitions, tuple(build_ledger_row_batch_registration(definition) for definition in definitions))


def compose_ledger_sealed_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the one-load read of which movements a finalized declaration seals."""
    from ..application.ledger.sealed_read_operation import (
        build_ledger_sealed_read_definition,
        build_ledger_sealed_read_registration,
    )

    definition = build_ledger_sealed_read_definition(inputs.ledger_actions())
    return built((definition,), (build_ledger_sealed_read_registration(definition),))


def compose_ledger_rule_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger rule operation."""
    from ..application.ledger.rule_operation import (
        build_ledger_rule_add_definition,
        build_ledger_rule_add_registration,
        build_ledger_rule_apply_definition,
        build_ledger_rule_apply_registration,
        build_ledger_rule_list_definition,
        build_ledger_rule_list_registration,
    )
    from ..application.ledger.rule_remove_operation import (
        build_ledger_rule_remove_definition,
        build_ledger_rule_remove_registration,
    )

    rules, caller = inputs.ledger_rules(), inputs.execution_caller_reader
    add = build_ledger_rule_add_definition(rules, execution_caller_reader=caller)
    listing = build_ledger_rule_list_definition(rules)
    apply = build_ledger_rule_apply_definition(inputs.ledger_actions(), rules, execution_caller_reader=caller)
    remove = build_ledger_rule_remove_definition(rules)
    return built(
        (add, listing, apply, remove),
        (
            build_ledger_rule_add_registration(add),
            build_ledger_rule_list_registration(listing),
            build_ledger_rule_apply_registration(apply),
            build_ledger_rule_remove_registration(remove),
        ),
    )


def compose_ledger_evidence_add_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence add operation."""
    from ..application.ledger.evidence_add_operation import (
        build_ledger_evidence_add_definition,
        build_ledger_evidence_add_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    definition = build_ledger_evidence_add_definition(
        build_ledger_evidence_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    streamed = build_ledger_evidence_add_definition(
        build_ledger_evidence_ports, execution_caller_reader=inputs.execution_caller_reader, streamed=True
    )
    return built(
        (definition, streamed),
        (build_ledger_evidence_add_registration(definition), build_ledger_evidence_add_registration(streamed)),
    )


def compose_ledger_evidence_page_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence page operation."""
    from ..application.ledger.evidence_page_operation import (
        build_ledger_evidence_page_definition,
        build_ledger_evidence_page_registration,
    )
    from .evidence_page_operation_composition import build_ledger_evidence_page_operation_ports

    del inputs
    definition = build_ledger_evidence_page_definition(build_ledger_evidence_page_operation_ports())
    return built((definition,), (build_ledger_evidence_page_registration(definition),))


def compose_ledger_evidence_probe_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence probe operation."""
    del inputs
    from ..application.ledger.evidence_probe_operation import (
        build_ledger_evidence_probe_definition,
        build_ledger_evidence_probe_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    definition = build_ledger_evidence_probe_definition(build_ledger_evidence_ports)
    return built((definition,), (build_ledger_evidence_probe_registration(definition),))


def compose_ledger_evidence_read_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence read operation."""
    from ..application.ledger.evidence_read_operation import (
        build_ledger_evidence_list_definition,
        build_ledger_evidence_list_registration,
        build_ledger_evidence_query_definition,
        build_ledger_evidence_query_registration,
        build_ledger_evidence_view_definition,
        build_ledger_evidence_view_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    del inputs
    listing = build_ledger_evidence_list_definition(build_ledger_evidence_ports)
    view = build_ledger_evidence_view_definition(build_ledger_evidence_ports)
    query = build_ledger_evidence_query_definition(build_ledger_evidence_ports)
    return built(
        (listing, view, query),
        (
            build_ledger_evidence_list_registration(listing),
            build_ledger_evidence_view_registration(view),
            build_ledger_evidence_query_registration(query),
        ),
    )


def compose_ledger_evidence_verify_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence verify operation."""
    from ..application.ledger.evidence_verify_operation import (
        build_ledger_evidence_verify_definition,
        build_ledger_evidence_verify_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_verify_ports

    definition = build_ledger_evidence_verify_definition(
        build_ledger_evidence_verify_ports, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_evidence_verify_registration(definition),))


def compose_ledger_evidence_mutation_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger evidence mutation operation."""
    from ..application.ledger.evidence_mutation_operation import (
        build_ledger_evidence_remove_definition,
        build_ledger_evidence_remove_registration,
        build_ledger_evidence_update_definition,
        build_ledger_evidence_update_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    caller = inputs.execution_caller_reader
    update = build_ledger_evidence_update_definition(build_ledger_evidence_ports, execution_caller_reader=caller)
    remove = build_ledger_evidence_remove_definition(build_ledger_evidence_ports, execution_caller_reader=caller)
    return built(
        (update, remove),
        (build_ledger_evidence_update_registration(update), build_ledger_evidence_remove_registration(remove)),
    )


def compose_ledger_invoice_evidence_extract_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger invoice evidence extract operation."""
    from ..application.ledger.invoice_evidence_extract_operation import (
        build_ledger_evidence_extract_definition,
        build_ledger_evidence_extract_registration,
    )
    from .invoice_evidence_operation_composition import build_invoice_evidence_operation_ports

    del inputs
    definition = build_ledger_evidence_extract_definition(build_invoice_evidence_operation_ports)
    return built((definition,), (build_ledger_evidence_extract_registration(definition),))


def compose_ledger_invoice_evidence_confirm_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger invoice evidence confirm operation."""
    from ..application.ledger.invoice_evidence_confirm_operation import (
        build_ledger_evidence_confirm_definition,
        build_ledger_evidence_confirm_registration,
    )
    from .invoice_evidence_operation_composition import build_invoice_evidence_operation_ports

    del inputs
    definition = build_ledger_evidence_confirm_definition(build_invoice_evidence_operation_ports)
    return built((definition,), (build_ledger_evidence_confirm_registration(definition),))


def compose_ledger_split_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger split operation."""
    from ..application.ledger.split_operation import build_ledger_split_definition, build_ledger_split_registration

    definition = build_ledger_split_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_split_registration(definition),))


def compose_ledger_merge_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger merge operation."""
    from ..application.ledger.merge_operation import build_ledger_merge_definition, build_ledger_merge_registration

    definition = build_ledger_merge_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_merge_registration(definition),))


def compose_ledger_update_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger update operation."""
    from ..application.ledger.update_operation import build_ledger_update_definition, build_ledger_update_registration

    definition = build_ledger_update_definition(
        inputs.ledger_actions(), inputs.own_accounts, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_update_registration(definition),))


def compose_ledger_attachment_mutation_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger attachment mutation operation."""
    from ..application.ledger.attachment_mutation_operation import (
        build_ledger_attach_definition,
        build_ledger_attach_registration,
        build_ledger_detach_definition,
        build_ledger_detach_registration,
    )

    actions, caller = inputs.ledger_actions(), inputs.execution_caller_reader
    attach = build_ledger_attach_definition(actions, execution_caller_reader=caller)
    detach = build_ledger_detach_definition(actions, execution_caller_reader=caller)
    return built((attach, detach), (build_ledger_attach_registration(attach), build_ledger_detach_registration(detach)))


def compose_ledger_purchase_evidence_release_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger purchase evidence release operation."""
    from ..application.ledger.purchase_evidence_release_operation import (
        build_ledger_purchase_evidence_release_definition,
        build_ledger_purchase_evidence_release_registration,
    )

    definition = build_ledger_purchase_evidence_release_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_purchase_evidence_release_registration(definition),))


def compose_ledger_lifecycle_mutation_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger lifecycle mutation operation."""
    from ..application.ledger.lifecycle_mutation_operation import (
        build_ledger_archive_definition,
        build_ledger_archive_registration,
        build_ledger_exclude_definition,
        build_ledger_exclude_registration,
        build_ledger_restore_definition,
        build_ledger_restore_registration,
        build_ledger_stash_definition,
        build_ledger_stash_registration,
    )

    actions, caller = inputs.ledger_actions(), inputs.execution_caller_reader
    archive = build_ledger_archive_definition(actions, execution_caller_reader=caller)
    stash = build_ledger_stash_definition(actions, execution_caller_reader=caller)
    restore = build_ledger_restore_definition(actions, execution_caller_reader=caller)
    exclude = build_ledger_exclude_definition(actions, execution_caller_reader=caller)
    return built(
        (archive, stash, restore, exclude),
        (
            build_ledger_archive_registration(archive),
            build_ledger_stash_registration(stash),
            build_ledger_restore_registration(restore),
            build_ledger_exclude_registration(exclude),
        ),
    )


def compose_ledger_remove_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger remove operation."""
    from ..application.ledger.remove_operation import build_ledger_remove_definition, build_ledger_remove_registration

    definition = build_ledger_remove_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_remove_registration(definition),))


def compose_ledger_reset_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger reset operation."""
    from ..application.ledger.reset_operation import build_ledger_reset_definition, build_ledger_reset_registration

    definition = build_ledger_reset_definition(
        inputs.ledger_actions(), execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_reset_registration(definition),))


def compose_ledger_counterparty_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger counterparty operation."""
    from ..application.ledger.counterparty_operation import (
        build_ledger_counterparty_definition,
        build_ledger_counterparty_registration,
    )

    repository = inputs.counterparty_repository_factory
    if repository is None:
        from ..adapters.persistence.profile.counterparty_establishment import (
            build_counterparty_establishment_repository,
        )

        repository = build_counterparty_establishment_repository
    definition = build_ledger_counterparty_definition(
        repository, execution_caller_reader=inputs.execution_caller_reader
    )
    return built((definition,), (build_ledger_counterparty_registration(definition),))


def compose_ledger_own_account_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger own account operation."""
    from ..application.ledger.own_account_operation import (
        build_ledger_own_account_definition,
        build_ledger_own_account_registration,
    )

    definition = build_ledger_own_account_definition(inputs.own_accounts)
    return built((definition,), (build_ledger_own_account_registration(definition),))


def compose_ledger_check_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger check operation."""
    from ..application.ledger.check_operation import build_ledger_check_definition, build_ledger_check_registration

    definition = build_ledger_check_definition(inputs.ledger_actions())
    return built((definition,), (build_ledger_check_registration(definition),))


def compose_ledger_preflight_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger preflight operation."""
    from ..application.ledger.preflight_operation import (
        build_ledger_preflight_definition,
        build_ledger_preflight_registration,
    )

    definition = build_ledger_preflight_definition(inputs.ledger_actions())
    return built((definition,), (build_ledger_preflight_registration(definition),))


def compose_ledger_review_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger review operation."""
    from ..application.ledger.review_operation import build_ledger_review_definition, build_ledger_review_registration

    definition = build_ledger_review_definition(inputs.ledger_actions())
    return built((definition,), (build_ledger_review_registration(definition),))


def compose_ledger_list_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger list operation."""
    from ..application.ledger.list_operation import build_ledger_list_definition, build_ledger_list_registration

    definition = build_ledger_list_definition(inputs.ledger_reads())
    return built((definition,), (build_ledger_list_registration(definition),))


def compose_ledger_search_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the ledger records search the desktop palette submits."""
    from ..application.search.ledger_search_operation import (
        build_ledger_search_definition,
        build_ledger_search_registration,
    )
    from .adapter_composition_work_ports import build_ledger_evidence_ports

    definition = build_ledger_search_definition(inputs.ledger_reads(), build_ledger_evidence_ports)
    return built((definition,), (build_ledger_search_registration(definition),))


def compose_ledger_known_values_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose the ledger known-values read."""
    from ..adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
    from ..application.ledger.known_values_operation import (
        LedgerKnownValuesPorts,
        build_ledger_known_values_definition,
        build_ledger_known_values_registration,
    )

    definition = build_ledger_known_values_definition(
        LedgerKnownValuesPorts(
            ledger=inputs.ledger_reads(),
            invoices=inputs.invoice_inspection(),
            asset_history=lambda bucket_id: ActividadAssetHistoryRepository(bucket_id=bucket_id),
        )
    )
    return built((definition,), (build_ledger_known_values_registration(definition),))


def compose_ledger_view_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger view operation."""
    from ..application.ledger.view_operation import build_ledger_view_definition, build_ledger_view_registration

    definition = build_ledger_view_definition(inputs.ledger_actions())
    return built((definition,), (build_ledger_view_registration(definition),))


def compose_ledger_track_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger track operation."""
    from ..application.ledger.track_operation import build_ledger_track_definition, build_ledger_track_registration

    definition = build_ledger_track_definition(inputs.ledger_actions(), inputs.ledger_participation())
    return built((definition,), (build_ledger_track_registration(definition),))


def compose_ledger_participation_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger participation operation."""
    from ..application.ledger.participation_operation import (
        build_ledger_participation_definition,
        build_ledger_participation_registration,
    )

    definition = build_ledger_participation_definition(inputs.ledger_actions(), inputs.ledger_participation())
    return built((definition,), (build_ledger_participation_registration(definition),))


def compose_ledger_participation_rebuild_operation(inputs: OperationCompositionInputs) -> OperationGroupBuild:
    """Compose ledger participation rebuild operation."""
    from ..application.ledger.participation_rebuild_operation import (
        build_ledger_participation_rebuild_definition,
        build_ledger_participation_rebuild_registration,
    )
    from .adapter_composition_ports import build_participation_index_rebuild_ports

    definition = build_ledger_participation_rebuild_definition(
        supplied(inputs.participation_rebuild_ports_factory, build_participation_index_rebuild_ports)
    )
    return built((definition,), (build_ledger_participation_rebuild_registration(definition),))
