"""Two facts about every registered operation: whether it changes records and whether it reaches the network.

Access to an operation is refused when the admitted scope rules out what it can
do, and a narrower MCP surface is derived from the same two facts. A definition
declares its permitted effects and nothing about the network, so the first
fact follows the declaration except where a definition permits more than its
executor does, and the second is recorded from reading the executors. Where
reading did not settle a fact, the operation is recorded under the wider
answer.

Operations are named by definition id text: importing each feature package's
constants here would invert the dependency.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final


@dataclass(frozen=True, slots=True)
class OperationAccessFacts:
    """What one operation can do that a narrower surface may declare it does not."""

    definition_id: str
    changes_records: bool
    """The operation can commit a change: to the profile's stored records, or a file it writes."""
    reaches_network: bool
    """The operation can contact a host other than this machine."""


_LOCAL_READS: Final = (
    "app.review.queue",
    "app.review.view",
    # The apoderado check contacts nothing: its remote step is not built.
    "auth.apoderado.check",
    "auth.apoderado.status",
    "auth.certificate.source.check",
    "auth.certificate.source.list",
    # Reads stored authentication state, although its definition permits an update.
    "auth.local-read",
    "config.google.folder.view",
    "config.google.status",
    "diagnostics.read",
    "diagnostics.repair.report",
    "diagnostics.secure-objects.check",
    "ledger.actividad-asset.acquisition-candidates",
    "ledger.actividad-asset.disposal-calculate",
    "ledger.actividad-asset.filing-handoff",
    "ledger.actividad-asset.forecast",
    "ledger.actividad-asset.form-options",
    "ledger.actividad-asset.inspect",
    "ledger.actividad-asset.list",
    "ledger.actividad-asset.plan",
    "ledger.actividad-asset.timeline",
    "ledger.bienes_inversion.list",
    "ledger.check",
    "ledger.classify.job.list",
    "ledger.classify.job.read",
    "ledger.evidence.attachment_queue",
    "ledger.evidence.attachment_view",
    "ledger.evidence.list",
    "ledger.evidence.page",
    # Reads the picked file and probes its bytes in process; it stores nothing and sends nothing.
    "ledger.evidence.probe",
    "ledger.evidence.query",
    "ledger.evidence.review.list",
    "ledger.evidence.review.summary",
    "ledger.duplicate",
    "ledger.entry-options",
    "ledger.rule.trial",
    "ledger.split.check",
    "ledger.staged.check",
    "ledger.evidence.review.view",
    "ledger.evidence.view",
    "ledger.history",
    "ledger.history.typed",
    "ledger.inventory.inspect",
    "ledger.inventory.list",
    "ledger.inventory.movement.claim-candidates",
    "ledger.inventory.options",
    "ledger.invoice.duplicate",
    "ledger.invoice.match",
    "ledger.invoice.list",
    "ledger.invoice.preview",
    "ledger.invoice.totals",
    "ledger.invoice.view",
    "ledger.list",
    "ledger.known-values",
    "ledger.llm-diagnostics",
    "ledger.operaciones_vinculadas.list",
    "ledger.participation",
    "ledger.preflight",
    "ledger.prevision_social.list",
    "ledger.prorrata.list",
    "ledger.ratios.eligible",
    "ledger.ratios.list",
    "ledger.ratios.validate",
    "ledger.retencion_soportada.list",
    "ledger.retencion_soportada.list_absences",
    "ledger.review",
    "ledger.rule.list",
    "ledger.status",
    "ledger.track",
    # A preview runs the batch plan against the stored rows and commits nothing.
    "ledger.update.batch.preview",
    # Ranks the profile's movements, invoices and documents for one query; keeps no index.
    "ledger.search",
    "ledger.view",
    # A capture reads the tax agency through a browser and stores what it saw.
    # The live operations listed here read what earlier captures stored.
    "live.borrador.100.compare",
    "live.borrador.100.query",
    "live.borrador.100.read",
    "live.expedientes.latest",
    "live.expedientes.list",
    "live.expedientes.show",
    "live.iva-wallet.history",
    "live.justificante.list",
    "live.justificante.show",
    "live.notifications.document.history",
    "live.notifications.document.view",
    "live.notifications.latest",
    "live.notifications.list",
    "live.notifications.message.read",
    "live.notifications.messages",
    "live.notifications.show",
    "live.sync.status",
    "live.verify.latest",
    "live.verify.list",
    "live.verify.view",
    "modelo.036.query",
    "modelo.036.read",
    "modelo.bindings.list",
    "modelo.bindings.resolve",
    "modelo.bindings.resolve.typed",
    "modelo.declarations.list",
    "modelo.declarations.search",
    # The edit checks judge staged entries and store none; the prerequisite is handed out of session memory.
    "modelo.edit.apply_prerequisite",
    "modelo.edit.preflight",
    "modelo.edit.renew",
    "modelo.filing_record.list",
    "modelo.filing_record.view",
    "modelo.history",
    "modelo.history.timeline",
    "modelo.iva-wallet.balance",
    "modelo.m145.validate",
    "modelo.readiness",
    "modelo.readiness.summary",
    "modelo.reconcile.list",
    "modelo.requires",
    "modelo.verification_report.list",
    "modelo.verification_report.view",
    "modelo.work.amendment_context",
    "modelo.work.casilla_help",
    "modelo.work.compare_taxation",
    "modelo.work.dependencies",
    "modelo.work.disagreements",
    "modelo.work.filing_record",
    "modelo.work.filing_state",
    # The form admits an edit baseline, computed for the answer and stored nowhere;
    # what it keeps between reads is session memory.
    "modelo.work.form",
    "modelo.work.history",
    "modelo.work.list",
    "modelo.work.metadata",
    "modelo.work.preview_maritime_exemption",
    # Verifying a report reads the named file and the profile's own key.
    "modelo.work.report_verify",
    "modelo.work.review",
    "modelo.work.revision",
    "modelo.work.revision_snapshot",
    "modelo.work.revisions",
    "modelo.work.wizard_context",
    "operations.history.list",
    "overview.agenda",
    "overview.backlog",
    "overview.calendar",
    "overview.explain",
    "overview.pipeline",
    "overview.prepare",
    "overview.status",
    "profile.history",
    "profile.history.timeline",
    # Builds its derived lexical index in the application cache on first use; no profile record changes.
    "reference.corpus.search",
    "user-profile.api-key.display",
    "user-profile.api-key.list",
    "user-profile.censo-prepare",
    "user-profile.door-switch.read",
    "user-profile.imputation-election.read",
    "user-profile.record-groups",
    "user-profile.recovery.status",
    "user-profile.view",
    "workbench.generation",
    "workbench.home",
    "workflow.resume.context",
    "workflow.run.list",
    "workflow.run.read",
)

_NETWORK_READS: Final = (
    # The probe browses once to the tax agency's public landing page and reads its answer.
    "diagnostics.connectivity.probe",
    # The extraction call reads a stored document through the reader at its
    # endpoint setting, which can name another host, and keeps nothing.
    "ledger.evidence.extract",
)

_LOCAL_WRITES: Final = (
    "auth.apoderado.clear",
    "auth.apoderado.configure",
    "auth.certificate.secret.remove",
    "auth.certificate.secret.set",
    "auth.credential.save",
    "auth.certificate.source.register",
    "auth.certificate.source.remove",
    "auth.certificate.source.select",
    "auth.diagnostics.phone-state-report",
    "auth.profile.passphrase-rotate",
    "auth.provider.configure",
    "auth.session.logout",
    "auth.session.reset",
    # Sign-out deletes the stored session and contacts nothing.
    "config.google.logout",
    # Quarantine moves unreadable objects aside within the profile's own store.
    "diagnostics.secure-objects.quarantine",
    "diagnostics.workflow-progress.reset",
    "export.calculation-review-xlsx",
    "ledger.actividad-asset.claim",
    "ledger.actividad-asset.correct",
    "ledger.actividad-asset.create",
    "ledger.actividad-asset.describe",
    "ledger.actividad-asset.dispose",
    "ledger.actividad-asset.split-acquisition",
    "ledger.allocate",
    "ledger.archive",
    "ledger.attach",
    "ledger.attach.batch",
    "ledger.bienes_inversion.declare",
    "ledger.classify.bulk",
    "ledger.classify.iva-derive",
    "ledger.classify.job.apply",
    # The enqueue asks the local agent service which lane it would read with; it sends nothing to a model.
    "ledger.classify.job.cancel",
    "ledger.classify.job.dismiss",
    "ledger.classify.job.enqueue",
    "ledger.classify.job.retry",
    "ledger.classify.single",
    "ledger.counterparty",
    "ledger.detach",
    "ledger.evidence.add",
    "ledger.evidence.add-stream",
    "ledger.evidence.remove",
    "ledger.evidence.update",
    # The check decrypts the stored bytes and probes them in process; it reads no file and sends nothing.
    "ledger.evidence.verify",
    "ledger.exclude",
    "ledger.exclude.batch",
    "ledger.export",
    "ledger.inventory.closing-authority.record",
    "ledger.inventory.closing-value.record",
    "ledger.inventory.correct",
    "ledger.inventory.create",
    "ledger.inventory.describe",
    "ledger.inventory.evidence.add",
    "ledger.inventory.movement.add",
    "ledger.inventory.movement.claim",
    "ledger.inventory.movement.correct",
    "ledger.inventory.movement.reverse",
    "ledger.inventory.restore",
    "ledger.inventory.retire",
    # The preview records valuation events despite its name.
    "ledger.inventory.valuation.preview",
    "ledger.invoice.attach_document",
    "ledger.invoice.detach_document",
    "ledger.invoice.remove",
    "ledger.invoice.update",
    "ledger.link",
    "ledger.link.batch",
    "ledger.merge",
    "ledger.operaciones_vinculadas.state_none",
    "ledger.operaciones_vinculadas.state_operation",
    "ledger.operaciones_vinculadas.state_turnover",
    "ledger.operaciones_vinculadas.withdraw_none",
    "ledger.operaciones_vinculadas.withdraw_operation",
    "ledger.operaciones_vinculadas.withdraw_turnover",
    "ledger.own_account",
    # The index is derived from stored revisions and filing records; a rebuild regenerates it.
    "ledger.participation.rebuild",
    "ledger.prevision_social.record",
    "ledger.prevision_social.remove",
    "ledger.prorrata.declare_gross",
    "ledger.prorrata.declare_sector",
    "ledger.prorrata.elect_especial",
    "ledger.prorrata.elect_general",
    "ledger.prorrata.remove_gross",
    "ledger.prorrata.revoke_especial",
    "ledger.prorrata.seed",
    "ledger.prorrata.seed_sector",
    "ledger.prorrata.settle_sector",
    "ledger.purchase_evidence.release",
    "ledger.ratios.set",
    "ledger.ratios.unset",
    "ledger.remove",
    "ledger.reset",
    "ledger.retencion_soportada.attest_absence",
    "ledger.retencion_soportada.record",
    "ledger.retencion_soportada.remove",
    "ledger.retencion_soportada.withdraw_absence",
    "ledger.restore",
    "ledger.rule.add",
    "ledger.rule.apply",
    "ledger.rule.remove",
    "ledger.split.manual",
    "ledger.stash",
    "ledger.unlink",
    "ledger.update",
    "ledger.update.batch",
    "live.borrador.100.import",
    "live.justificante.import",
    "live.notifications.document.export",
    "modelo.036.record",
    "modelo.aggregate.capture_received_invoice_retencion",
    "modelo.export",
    "modelo.export_archive.build",
    "modelo.filing_record.import",
    "modelo.iva-wallet.correct",
    "modelo.iva-wallet.override",
    "modelo.iva-wallet.seed",
    "modelo.m145.create",
    "modelo.m145.export",
    "modelo.m145.mark_delivered_to_payer",
    "modelo.m145.mark_locally_completed",
    "modelo.m360_solicitud",
    "modelo.observation.local",
    "modelo.reconcile.export-xlsx",
    "modelo.reconcile.import",
    "modelo.reconcile.pull",
    "modelo.spreadsheet.export",
    "modelo.work.accept_disagreement",
    "modelo.work.amend",
    "modelo.work.create",
    "modelo.work.discard",
    "modelo.work.file",
    "modelo.work.m303_attestation",
    "modelo.work.rename",
    "modelo.work.revoke_disagreement",
    # Verification reads and writes the profile's own store; its provider step
    # builds local objects only and opens no browser or session.
    "modelo.work.verify",
    "profile.archive.export",
    "user-profile.api-key.add",
    "user-profile.api-key.remove",
    "user-profile.ascendants",
    "user-profile.automation-approve",
    "user-profile.automation-decline",
    "user-profile.automation-inventory",
    "user-profile.automation-renew",
    "user-profile.automation-request",
    "user-profile.automation-rotate",
    "user-profile.automation-scope",
    "user-profile.bundle-export",
    # The certificate is read from a file on this machine and parsed here.
    "user-profile.censo-certificate-import",
    "user-profile.censo-file-import",
    "user-profile.complete-setup",
    "user-profile.creation.finish",
    "user-profile.descendants",
    "user-profile.door-switch.set",
    "user-profile.field-mutation",
    "user-profile.imputation-election.set",
    "user-profile.patch",
    "user-profile.plantilla-media",
    "user-profile.recovery.revoke",
    "user-profile.repeatable-row-mutation",
    "user-profile.repeatable-row-remove",
    "user-profile.repeatable-row-update",
)

_NETWORK_WRITES: Final = (
    "auth.session.acquire",
    "config.google.folder.organize",
    "config.google.login",
    "config.google.probe",
    "export.google-review",
    "export.google-sheets",
    # A ledger or invoice write that converts a foreign-currency amount looks
    # its rate up at the central bank.
    "ledger.add",
    # The model-backed reviews, the classification job run and the extraction
    # call the local reader at its endpoint setting, which can name another host.
    "ledger.classify.job.run",
    "ledger.classify.review",
    "ledger.evidence.batch",
    # Confirmation creates the invoice, which may need an exchange rate.
    "ledger.evidence.confirm",
    "ledger.import",
    "ledger.import-stream",
    "ledger.invoice.add",
    "ledger.invoice.import",
    "ledger.invoice.import-stream",
    "ledger.invoice.wizard",
    "ledger.split.review",
    "live.expedientes.capture.bulk",
    "live.expedientes.capture.single",
    "live.filed-capture.bulk",
    "live.filed-capture.single",
    "live.filed-capture.source",
    "live.filed-discover",
    "live.filed-history.pull",
    "live.filed-list",
    "live.iva-wallet.capture",
    "live.iva-wallet.evidence-capture",
    "live.iva-wallet.history-capture",
    "live.justificante.capture",
    "live.notifications.capture",
    "live.notifications.document.capture",
    "live.notifications.open-message",
    # The person browses the Sede and the view publishes the session it ends with.
    "live.sede.view",
    "live.verify.nif-iva",
    "live.verify.tgvi",
    # A calculation that values foreign assets looks exchange rates up at the
    # central bank, so the operations that calculate reach the network.
    "modelo.aggregate",
    "modelo.compare",
    # An apply calculates; reading did not settle that it never reaches the rate lookup.
    "modelo.edit.apply",
    "modelo.project",
    # The chain calculates and verifies before it exports.
    "modelo.quickfile",
    "modelo.work.calculate",
    "modelo.work.wizard_attempt",
    "profile.archive.push",
    # Reconciling export journals goes through the mirror port; reading did not
    # settle that it never asks the remote provider.
    "profile.archive.reconcile",
    "user-profile.censo-preview",
    "user-profile.censo-review",
)


def _index() -> Mapping[str, OperationAccessFacts]:
    groups = (
        (_LOCAL_READS, False, False),
        (_NETWORK_READS, False, True),
        (_LOCAL_WRITES, True, False),
        (_NETWORK_WRITES, True, True),
    )
    indexed: dict[str, OperationAccessFacts] = {}
    for definition_ids, changes_records, reaches_network in groups:
        for definition_id in definition_ids:
            if definition_id in indexed:
                raise ValueError(f"{definition_id}: an operation has exactly one record of its access facts")
            indexed[definition_id] = OperationAccessFacts(
                definition_id=definition_id, changes_records=changes_records, reaches_network=reaches_network
            )
    return MappingProxyType(dict(sorted(indexed.items())))


_BY_DEFINITION_ID: Final = _index()

OPERATION_ACCESS_FACTS: Final[tuple[OperationAccessFacts, ...]] = tuple(_BY_DEFINITION_ID.values())
"""The recorded facts of every operation, sorted by definition id."""


def operation_access_facts(definition_id: str) -> OperationAccessFacts:
    """Return the recorded facts of one operation, or fail closed."""
    try:
        return _BY_DEFINITION_ID[definition_id]
    except KeyError:
        raise KeyError(f"operation has no recorded access facts: {definition_id!r}") from None


__all__ = ["OPERATION_ACCESS_FACTS", "OperationAccessFacts", "operation_access_facts"]
