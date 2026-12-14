"""Application-owned diagnostics, version reports, and repair probes.

:func:`build_cli_version_report` and :func:`render_cli_version_text` back the
root ``aeat --version`` surface without loading the bundled registry.

:func:`build_config_repair_report` composes environment checks,
:class:`~application.workflow.state_models.WorkflowState` loading,
:class:`~application.workflow.profile_health.ActiveProfileHealth` profile storage
verdicts, :class:`~application.wizard.status.WizardStatusReport`
readiness, secure-object decryptability and the caller's setup checks into a
:class:`ConfigRepairReport` of :class:`DiagnosticCheck` rows.

Every warn/fail :class:`DiagnosticCheck` carries an application-owned
``precondition_verdict`` whose outcome is either a canonical action reference
or an explicit no-recovery classification. The validator raises
:class:`~application.errors.DiagnosticModelError` if a row is silent or
ambiguous. Renderers and CLI payloads can therefore treat the repair report as
a typed contract, not a best-effort text scan.

Secure-object repair helpers return :class:`SecureObjectIntegrityReport`
instances. Dry-run preview and quarantine use the same decryptability probe so
the committed mutation has the same namespace counts the operator saw before
confirming it.

See Also:
    :mod:`application.workflow.profile_health` supplies the redacted
    active-profile health verdict when secure workflow state is readable or
    degraded.
    :mod:`application.wizard.status` supplies semantic profile/auth
    readiness once the workflow state has loaded.
    :mod:`entrypoints.cli.config.repair_commands` wires these reports into
    ``aeat config repair`` commands.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..core.i18n.render import tr
from ..core.logging import default_log_file_path, get_logger
from ..core.operator_action_enums import NoRecoveryOutcome
from ..core.package_version import PACKAGE_VERSION
from ..core.redaction.rules import CLI_PROFILE_ID_PLACEHOLDER
from ..core.requirement import Requirement, RequirementValue
from .diagnostic_models import (
    CliVersionReport,
    ConfigRepairReport,
    DiagnosticAudience,
    DiagnosticCheck,
    DiagnosticFinding,
    DiagnosticStatus,
    DiagnosticStatusValue,
    SecureObjectIntegrityReport,
    diagnostic_action_verdict,
    diagnostic_no_recovery_verdict,
    ensure_models_rebuilt,
    missing_verdict_binding,
    resolved_verdict_binding,
    worst_status,
)
from .diagnostics_ports import DiagnosticSecureObjectNamespace, DiagnosticsPorts
from .errors import DiagnosticModelError
from .operator_actions.models import PreconditionVerdict

# The registry authority, the secure-object repository, the workflow store,
# and the wizard-status projection are heavy import subtrees (the registry
# parse alone adds substantial cold-start import time). The ``aeat --version``
# fast path imports this module only for ``build_cli_version_report`` /
# ``render_cli_version_text``, neither of which needs any of them.
# Importing them lazily inside the functions that actually run keeps the
# version surface off the heavy import graph.
if TYPE_CHECKING:
    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..domain.calculations.registry.authority_artifact import ProfileDecodeContext
    from .wizard.status import WizardStatusReport
    from .workflow.profile_health import ActiveProfileHealth
    from .workflow.state_models import WorkflowState

_log = get_logger(__name__)

#: The sentence of a row whose check could not open the profile's stored data.
_PROFILE_CLOSED_TO_CHECK_LOCALE_KEY = "cli.diagnostics.summary.profile_closed_to_check"


def _profile_closed_check(name: str, *, detail: str | None = None) -> DiagnosticCheck:
    """Build the row of a check that could not look because the profile store is closed to it.

    The store was never read, so the row asserts nothing about it and offers
    no recovery: signing in, which the sentence names, is not a repair.
    """
    return DiagnosticCheck(
        name=name,
        status=DiagnosticStatus.NOT_CHECKED,
        summary=tr(_PROFILE_CLOSED_TO_CHECK_LOCALE_KEY),
        detail=detail,
    )


def build_cli_version_report() -> CliVersionReport:
    """Return package identity for the CLI version surfaces."""
    return CliVersionReport(
        package_name="cadrumo",
        package_version=PACKAGE_VERSION,
    )


def _logging_repair_check(log_parent_exists: bool) -> DiagnosticCheck:
    """Build the read-only log-path diagnostic row."""
    return DiagnosticCheck(
        name="logging.file",
        status=DiagnosticStatus.OK if log_parent_exists else DiagnosticStatus.WARN,
        summary=str(default_log_file_path()),
        precondition_verdict=(
            None
            if log_parent_exists
            else diagnostic_no_recovery_verdict(
                condition_id="diagnostics.logging.file_parent.available",
                evidence_id="diagnostics.logging.file_parent.observation",
                values={
                    "log_file": str(default_log_file_path()),
                    "parent_exists": False,
                },
                outcome=NoRecoveryOutcome.OPERATOR_DECISION,
            )
        ),
    )


def _initial_config_repair_checks() -> list[DiagnosticCheck]:
    """Build the environment, package, and logging check rows."""
    log_parent_exists = default_log_file_path().parent.exists()
    return [
        DiagnosticCheck(
            name="environment.python",
            status=DiagnosticStatus.OK,
            summary=sys.version.split()[0],
        ),
        DiagnosticCheck(
            name="package.version",
            status=DiagnosticStatus.OK,
            summary=PACKAGE_VERSION,
        ),
        _logging_repair_check(log_parent_exists),
    ]


def _readable_secure_state_repair_checks(
    *,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext | None = None,
) -> tuple[list[DiagnosticCheck], WizardStatusReport]:
    """Read secure workflow state and build its healthy diagnostic rows."""
    from .wizard.status import build_wizard_status
    from .workflow.persistence import workflow_state_repository
    from .workflow.profile_health import assess_active_profile_health

    # Read the secure state through whatever session the operator already
    # holds. This probe deliberately opens none of its own: it used to enter
    # the shared-master provider whenever no per-profile session served the
    # active bucket, which unlocked a taxpayer's bucket with no password so
    # a health report could be printed. The locked case is a diagnostic
    # verdict, not an obstacle -- the handler below already renders it as a
    # warn with the profile-health verdict that tells the operator to log in.
    state = workflow_state_repository().load()
    checks = [
        DiagnosticCheck(
            name="secure_state.load",
            status=DiagnosticStatus.OK,
            summary=tr("cli.diagnostics.summary.state_backend_readable"),
        ),
    ]
    profile_health = assess_active_profile_health(state, operation=operation)
    setup_report = _repair_safe_wizard_status(
        build_wizard_status(state, operation=operation),
        active_profile_label=profile_health.active_profile_label,
    )
    # Missing fields are named the way the profile editor names them,
    # which needs the schema of the generation this report was built on.
    if profile_decode_context is None:
        profile_decode_context = operation.profile_decode_context()
    checks.append(_active_profile_storage_check(profile_health))
    checks.append(
        build_profile_check(
            setup_report,
            operation=operation,
            profile_health=profile_health,
            state=state,
            profile_decode_context=profile_decode_context,
        ),
    )
    checks.append(auth_check(setup_report))
    return checks, setup_report


def _secure_state_failure_check(exc: Exception, *, ports: DiagnosticsPorts) -> DiagnosticCheck:
    """Build the secure-state row of a failed load without exposing internal errors.

    Three causes get three rows. A store closed to this process was never
    read: the row is not checked and offers nothing, since the raw session
    refusal is plumbing, not a finding. A record that was read and does not
    decode fails, and only then is discarding the saved progress offered. Any
    other failure fails with its detail and no recovery, because discarding
    progress repairs nothing it is known to have caused.
    """
    if is_missing_active_bucket_session_failure(exc, ports=ports):
        return _profile_closed_check("secure_state.load")
    if ports.stored_state_corruption_classifier(exc):
        return DiagnosticCheck(
            name="secure_state.load",
            status=DiagnosticStatus.FAIL,
            summary=tr("cli.diagnostics.summary.state_backend_unreadable"),
            detail=_compact_exception(exc),
            precondition_verdict=diagnostic_action_verdict(
                condition_id="diagnostics.secure_state.load.readable",
                evidence_id="diagnostics.secure_state.load.observation",
                values={"readable": False},
                action_id="operator.diagnostics.workflow.reset_progress",
                argument_bindings=(resolved_verdict_binding("yes", True),),
            ),
        )
    return DiagnosticCheck(
        name="secure_state.load",
        status=DiagnosticStatus.FAIL,
        summary=tr("cli.diagnostics.summary.state_backend_unreadable"),
        detail=_compact_exception(exc),
        precondition_verdict=diagnostic_no_recovery_verdict(
            condition_id="diagnostics.secure_state.load.readable",
            evidence_id="diagnostics.secure_state.load.observation",
            values={"readable": False, "record_corrupt": False},
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        ),
    )


def _unreadable_secure_state_repair_checks(
    exc: Exception,
    *,
    ports: DiagnosticsPorts,
    operation: PinnedAuthorityOperation,
) -> list[DiagnosticCheck]:
    """Build the redacted secure-state, profile, and auth fallback rows."""
    from .workflow.profile_health import assess_active_profile_health

    _log.debug("config repair secure state probe failed", exc_info=True)
    profile_health = assess_active_profile_health(operation=operation)
    store_closed = is_missing_active_bucket_session_failure(exc, ports=ports)
    return [
        _secure_state_failure_check(exc, ports=ports),
        _active_profile_storage_check(profile_health),
        _profile_unavailable_check(profile_health),
        _profile_closed_check("auth.readiness") if store_closed else _auth_unavailable_check(profile_health),
    ]


def _secure_state_repair_checks(
    *,
    ports: DiagnosticsPorts,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext | None = None,
) -> tuple[list[DiagnosticCheck], WizardStatusReport | None]:
    """Read secure workflow state, falling back to redacted health rows."""
    try:
        checks, setup_report = _readable_secure_state_repair_checks(
            operation=operation,
            profile_decode_context=profile_decode_context,
        )
    except Exception as exc:  # pragma: no cover - concrete failure mode depends on local secure backend.
        return _unreadable_secure_state_repair_checks(exc, ports=ports, operation=operation), None
    return checks, setup_report


def build_config_repair_report(
    *,
    ports: DiagnosticsPorts,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext | None = None,
    setup_checks: Iterable[DiagnosticCheck] = (),
) -> ConfigRepairReport:
    """Return local diagnostics for the ``aeat config repair`` surface.

    Returns a :class:`ConfigRepairReport` enumerating every diagnostic
    check and any suggested repairs. It is restricted to actionable local
    configuration and secure-state health.

    The secure-state branch reads
    :class:`~application.workflow.state_models.WorkflowState`, derives
    :class:`~application.workflow.profile_health.ActiveProfileHealth`, and builds a
    :class:`~application.wizard.status.WizardStatusReport`. If that load
    fails, the report still emits profile and auth rows from the redacted health
    verdict so repair remains usable on a cold or degraded storage root.
    Each emitted warning/failure row is validated by :class:`DiagnosticCheck` so
    the caller never receives a silent repair finding. ``setup_checks`` are the
    ``setup.<item>`` rows the caller graded from the native component engine's
    quick check, which needs no profile session; they follow the local checks.
    """
    ensure_models_rebuilt()
    checks = _initial_config_repair_checks()
    secure_state_checks, setup_report = _secure_state_repair_checks(
        ports=ports,
        operation=operation,
        profile_decode_context=profile_decode_context,
    )
    checks.extend(secure_state_checks)

    secure_objects_probe = _probe_secure_objects(ports)
    secure_objects = secure_objects_probe.report if secure_objects_probe.complete else None
    checks.append(_secure_objects_integrity_check(secure_objects_probe))
    checks.extend(setup_checks)

    return ConfigRepairReport(
        overall=overall_status(tuple(checks)),
        package_name="cadrumo",
        package_version=PACKAGE_VERSION,
        python_version=sys.version.split()[0],
        log_file=str(default_log_file_path()),
        setup=setup_report,
        secure_objects=secure_objects,
        checks=tuple(checks),
    )


def render_config_repair_text(report: ConfigRepairReport) -> str:
    """Render a compact human-readable repair report.

    Preserves :attr:`DiagnosticCheck.audience` and never reconstructs command
    prose from an application-owned :attr:`DiagnosticCheck.precondition_verdict`.
    Typed actions are resolved by the entrypoint projection; this application
    renderer remains a diagnosis-only view.
    """
    lines = [
        f"{tr('cli.diagnostics.repair.overall_label')}\t{report.overall}",
        (f"{tr('cli.diagnostics.repair.version_label')}\t{report.package_name} {report.package_version}"),
        f"{tr('cli.diagnostics.repair.python_label')}\t{report.python_version}",
        f"{tr('cli.diagnostics.repair.logs_label')}\t{report.log_file}",
    ]
    if report.setup is not None:
        lines.append(
            f"{tr('cli.diagnostics.repair.profile_label')}\t{report.setup.active_profile or '-'} "
            f"({report.setup.profile_present_keys}/{report.setup.profile_total_keys})",
        )
        lines.append(f"{tr('cli.diagnostics.repair.auth_label')}\t{report.setup.auth_provider or '-'}")
    lines.append(
        tr(
            "cli.diagnostics.repair.checks_heading",
        )
    )
    for check in report.checks:
        scope = (
            ""
            if check.status == DiagnosticStatus.OK or check.audience == DiagnosticAudience.OPERATOR
            else f" [{tr('cli.diagnostics.repair.audience_internal')}]"
        )
        lines.append(f"{check.status}\t{check.name}\t{check.summary}{scope}")
        if check.detail is not None and check.detail:
            lines.append(f"{tr('cli.diagnostics.repair.detail_label')}\t{check.detail}")
        lines.extend(_repair_finding_lines(check))
    return "\n".join(lines) + "\n"


def _repair_finding_lines(check: DiagnosticCheck) -> list[str]:
    lines: list[str] = []
    for finding in check.findings:
        tag = _finding_tag(finding)
        lines.append(f"{tr('cli.diagnostics.repair.finding_label')}\t{tag}{finding.summary}")
        if finding.detail is not None and finding.detail:
            lines.append(f"  {tr('cli.diagnostics.repair.detail_label')}\t{finding.detail}")
    return lines


def _repair_safe_wizard_status(
    report: WizardStatusReport,
    *,
    active_profile_label: str | None,
) -> WizardStatusReport:
    """Return a repair status with a label, never an internal bucket UUID."""
    if report.active_profile is None:
        return report
    return report.model_copy(
        update={"active_profile": active_profile_label or CLI_PROFILE_ID_PLACEHOLDER},
    )


def _finding_tag(finding: DiagnosticFinding) -> str:
    """Return the requirement prefix rendered ahead of a finding summary."""
    if finding.requirement == "required":
        return f"{tr('cli.diagnostics.repair.finding_required')}: "
    if finding.requirement == "optional":
        return f"{tr('cli.diagnostics.repair.finding_optional')}: "
    return ""


@dataclass(frozen=True, slots=True)
class _SecureObjectsProbe:
    """One integrity probe outcome: counts plus what the probe could not look at.

    ``reachable`` is false when the store could not be listed at all;
    ``failed_namespaces`` names namespaces whose probe raised for a reason
    other than a closed store. ``closed`` is true when the store, or any
    namespace, could not be read because no open session serves it. None of
    these is an unreadable object, so none enters ``report`` counts.
    """

    report: SecureObjectIntegrityReport
    reachable: bool = True
    failed_namespaces: tuple[str, ...] = ()
    closed: bool = False

    @property
    def complete(self) -> bool:
        """Whether every namespace was read, so the counts are the store's own totals."""
        return self.reachable and not self.closed and not self.failed_namespaces


def _probe_secure_objects(ports: DiagnosticsPorts) -> _SecureObjectsProbe:
    """Iterate every populated secure-objects namespace and aggregate counts.

    An unreachable store and a namespace whose probe raised are reported as
    probe failures, never as an empty store or as unreadable rows. Non-empty
    results expose per-namespace counts so the operator can locate which
    application surface holds rows from a rotated master-key generation.
    The per-namespace rows come from the injected secure-object diagnostic
    repository capability.
    """
    ensure_models_rebuilt()

    try:
        repo = ports.secure_object_repository
        namespaces = repo.list_namespaces()
    except Exception as exc:  # pragma: no cover - engine resolution depends on local backend.
        _log.debug(
            "secure objects engine unreachable for repair probe: %s",
            type(exc).__name__,
            exc_info=True,
        )
        return _SecureObjectsProbe(
            report=SecureObjectIntegrityReport(),
            reachable=False,
            closed=is_missing_active_bucket_session_failure(exc, ports=ports),
        )
    integrity_items: list[DiagnosticSecureObjectNamespace] = []
    failed: list[str] = []
    closed = False
    for ns in namespaces:
        try:
            integrity_items.append(repo.probe_namespace_integrity(ns))
        # BROAD-EXCEPT-RATIONALE-DIAGNOSTICS-INTEGRITY-PROBE:
        # storage probes raise heterogeneous backend errors; continue per namespace.
        except Exception as exc:
            _log.debug("secure objects integrity probe failed for namespace=%s", ns, exc_info=True)
            if is_missing_active_bucket_session_failure(exc, ports=ports):
                closed = True
            else:
                failed.append(ns)
    integrity = tuple(integrity_items)
    return _SecureObjectsProbe(
        report=SecureObjectIntegrityReport(
            namespaces=integrity,
            readable_total=sum(item.readable for item in integrity),
            unreadable_total=sum(item.unreadable for item in integrity),
        ),
        failed_namespaces=tuple(failed),
        closed=closed,
    )


def _probe_secure_objects_integrity(ports: DiagnosticsPorts) -> SecureObjectIntegrityReport:
    """Return only the counted integrity report of :func:`_probe_secure_objects`."""
    return _probe_secure_objects(ports).report


def _secure_objects_not_checked_check(*, summary: str, detail: str | None) -> DiagnosticCheck:
    """Render the warn row for an integrity probe that could not look."""
    return DiagnosticCheck(
        name="secure_objects.integrity",
        status=DiagnosticStatus.WARN,
        summary=summary,
        detail=detail,
        precondition_verdict=diagnostic_action_verdict(
            condition_id="diagnostics.secure_objects.integrity.checked",
            evidence_id="diagnostics.secure_objects.integrity.probe_observation",
            values={"checked": False},
            action_id="operator.diagnostics.repair",
        ),
    )


def _secure_objects_integrity_check(probe: _SecureObjectsProbe) -> DiagnosticCheck:
    """Render the ``secure_objects.integrity`` repair row.

    A non-zero unreadable total becomes a warn :class:`DiagnosticCheck` whose
    typed verdict resolves to the guarded quarantine path; namespaces whose
    probe failed are listed in its detail. With no unreadable rows, an
    unreachable store or a failed probe becomes a warn row that points back at
    repair, so "could not look" never reads as healthy or empty. A store closed
    to this process is a not-checked row with no recovery.
    """
    report = probe.report
    failed = ", ".join(probe.failed_namespaces)
    if not probe.reachable and probe.closed:
        return _profile_closed_check("secure_objects.integrity")
    if not probe.reachable:
        return _secure_objects_not_checked_check(
            summary=tr("cli.diagnostics.summary.secure_objects_unavailable"),
            detail=None,
        )
    if report.unreadable_total == 0:
        if probe.failed_namespaces:
            return _secure_objects_not_checked_check(
                summary=tr("cli.diagnostics.summary.secure_objects_probe_failed"),
                detail=failed,
            )
        if probe.closed:
            return _profile_closed_check("secure_objects.integrity")
        if report.readable_total == 0:
            return DiagnosticCheck(
                name="secure_objects.integrity",
                status=DiagnosticStatus.OK,
                summary=tr("cli.diagnostics.summary.secure_objects_empty"),
            )
        return DiagnosticCheck(
            name="secure_objects.integrity",
            status=DiagnosticStatus.OK,
            summary=tr("cli.diagnostics.summary.secure_objects_readable"),
        )
    affected = ", ".join(
        f"{item.namespace} ({item.unreadable}/{item.readable + item.unreadable})"
        for item in report.namespaces
        if item.unreadable > 0
    )
    if probe.failed_namespaces:
        affected = f"{affected}; {tr('cli.diagnostics.summary.secure_objects_probe_failed_detail', namespaces=failed)}"
    return DiagnosticCheck(
        name="secure_objects.integrity",
        status=DiagnosticStatus.WARN,
        summary=tr(
            "cli.diagnostics.summary.secure_objects_unreadable.one"
            if report.unreadable_total == 1
            else "cli.diagnostics.summary.secure_objects_unreadable.other",
            unreadable=report.unreadable_total,
        ),
        detail=affected,
        precondition_verdict=diagnostic_action_verdict(
            condition_id="diagnostics.secure_objects.integrity.readable",
            evidence_id="diagnostics.secure_objects.integrity.observation",
            values={
                "readable_total": report.readable_total,
                "unreadable_total": report.unreadable_total,
            },
            action_id="operator.diagnostics.secure_objects.quarantine",
            argument_bindings=(resolved_verdict_binding("yes", True),),
        ),
    )


def _active_profile_storage_check(health: ActiveProfileHealth) -> DiagnosticCheck:
    """Render :class:`ActiveProfileHealth` storage status before semantic readiness."""
    active_profile = health.active_profile_label or (
        CLI_PROFILE_ID_PLACEHOLDER if health.active_profile is not None else "-"
    )
    summary = tr(
        "cli.diagnostics.summary.profile_storage",
        active_profile=active_profile,
        source=health.source,
        status=health.status,
    )
    if health.status in {"none", "incomplete", "ready"}:
        return DiagnosticCheck(
            name="profile.storage",
            status=DiagnosticStatus.OK,
            summary=summary,
        )
    if health.status == "profile_locked":
        # Locked is an access state: the capsule and record are intact and
        # simply not open to this check, so it is neither healthy nor a fault.
        return _profile_closed_check("profile.storage", detail=summary)
    detail = health.profile_record_error or None
    return DiagnosticCheck(
        name="profile.storage",
        status=DiagnosticStatus.WARN,
        summary=summary,
        detail=detail,
        precondition_verdict=_required_profile_health_verdict(health),
    )


def _profile_unavailable_check(health: ActiveProfileHealth) -> DiagnosticCheck:
    """Render a profile-readiness row when only :class:`ActiveProfileHealth` is available."""
    if health.status == "profile_locked":
        # A locked profile is neither absent nor broken: the capsule is
        # committed and the record is intact, merely not knowable until
        # someone logs in. Falling through to either sibling branch below
        # would tell the operator something untrue -- "unreadable" implies
        # damage, "no profile configured" implies nothing was ever set up.
        return _profile_closed_check("profile.readiness")
    if health.status in {"dangling_pointer", "missing_profile_record", "profile_record_unreadable"}:
        return DiagnosticCheck(
            name="profile.readiness",
            status=DiagnosticStatus.WARN,
            summary=tr("cli.diagnostics.summary.profile_unreadable"),
            detail=health.profile_record_error or None,
            precondition_verdict=_required_profile_health_verdict(health),
        )
    return DiagnosticCheck(
        name="profile.readiness",
        status=DiagnosticStatus.WARN,
        summary=tr(
            "cli.diagnostics.summary.profile_none",
        ),
        precondition_verdict=_required_profile_health_verdict(health),
    )


@dataclass(frozen=True, slots=True)
class _UnsetProfileKey:
    """One profile key the active profile leaves unset, with the finding that names it.

    The key stays beside the finding so findings can be compared by key, while
    the finding itself names the field only in the person's words.
    """

    key: str
    finding: DiagnosticFinding


def _unset_profile_key_findings(
    state: WorkflowState | None,
    *,
    operation: PinnedAuthorityOperation,
    profile_decode_context: ProfileDecodeContext | None,
) -> tuple[_UnsetProfileKey, ...]:
    """Return one finding per profile key the active profile leaves unset.

    Each finding names the field as the profile editor does and says whether
    it is required or optional. The parent readiness row owns the single typed
    profile-editor action, avoiding per-finding transport prose.
    """
    from .user_profile.profile_keys import profile_keys

    if state is None:
        return ()
    try:
        record = state.active_profile_record(operation=operation)
    except Exception:  # pragma: no cover
        # BROAD-EXCEPT-RATIONALE-DIAGNOSTICS-RECORD-READ:
        # record unreadability is handled by upstream storage checks.
        _log.debug("config repair profile-key finding probe could not read record", exc_info=True)
        return ()
    if record is None:
        return ()

    from .user_profile.projections import record_to_path_values

    values = record_to_path_values(record)
    unset: list[_UnsetProfileKey] = []
    entries = profile_keys(operation)
    for entry in entries:
        raw = values.get(entry.key)
        if raw is not None and raw.strip() != "":
            continue
        requirement: RequirementValue = (
            Requirement.REQUIRED if entry.requirement is Requirement.REQUIRED else Requirement.OPTIONAL
        )
        unset.append(
            _UnsetProfileKey(
                key=entry.key,
                finding=DiagnosticFinding(
                    summary=profile_field_words(entry.key, profile_decode_context=profile_decode_context),
                    requirement=requirement,
                ),
            ),
        )
    return tuple(unset)


def build_profile_check(
    report: WizardStatusReport,
    *,
    operation: PinnedAuthorityOperation,
    profile_health: ActiveProfileHealth | None = None,
    state: WorkflowState | None = None,
    profile_decode_context: ProfileDecodeContext | None = None,
) -> DiagnosticCheck:
    """Render semantic profile readiness from wizard status plus workflow state.

    ``report`` supplies the
    :class:`~application.wizard.status.WizardStatusReport` counters and
    next action. ``profile_health`` can override the row when
    :class:`~application.workflow.profile_health.ActiveProfileHealth` says the active
    profile bucket is unavailable. ``state`` lets the check expand missing
    profile keys from :class:`~application.workflow.state_models.WorkflowState` into
    per-key :class:`DiagnosticFinding` rows.
    """
    from .workflow.profile_health import UNREADABLE_PROFILE_STATUSES

    if profile_health is not None and profile_health.status == "profile_locked":
        # Same distinction as `_profile_unavailable_check`: a locked profile
        # is benign, so it gets its own sentence rather than falling through
        # to `report.active_profile is None` below, which reports the
        # "no profile configured" summary that is untrue of a locked one.
        return _profile_closed_check("profile.readiness")
    if profile_health is not None and profile_health.status in UNREADABLE_PROFILE_STATUSES:
        return DiagnosticCheck(
            name="profile.readiness",
            status=DiagnosticStatus.WARN,
            summary=tr("cli.diagnostics.summary.profile_unreadable"),
            detail=profile_health.profile_record_error or None,
            precondition_verdict=_required_profile_health_verdict(profile_health),
        )
    if report.active_profile is None:
        return DiagnosticCheck(
            name="profile.readiness",
            status=DiagnosticStatus.WARN,
            summary=tr("cli.diagnostics.summary.profile_none"),
            precondition_verdict=(
                _required_profile_health_verdict(profile_health)
                if profile_health is not None
                else diagnostic_action_verdict(
                    condition_id="diagnostics.profile.active.available",
                    evidence_id="diagnostics.profile.active.observation",
                    values={"active_profile_present": False},
                    action_id="operator.profile.create",
                    argument_bindings=(missing_verdict_binding("profile_name"),),
                    missing_argument_names=("profile_name",),
                )
            ),
        )
    unset = _unset_profile_key_findings(state, operation=operation, profile_decode_context=profile_decode_context)
    if not report.profile_ready:
        return _profile_not_ready_check(
            report,
            unset=unset,
            profile_decode_context=profile_decode_context,
        )
    return DiagnosticCheck(
        name="profile.readiness",
        status=DiagnosticStatus.OK,
        summary=tr(
            "cli.diagnostics.summary.profile_keys_set",
            present=report.profile_present_keys,
            total=report.profile_total_keys,
        ),
        findings=tuple(item.finding for item in unset),
    )


def _profile_not_ready_check(
    report: WizardStatusReport,
    *,
    unset: tuple[_UnsetProfileKey, ...],
    profile_decode_context: ProfileDecodeContext | None,
) -> DiagnosticCheck:
    """Render the readiness row for a profile still missing required keys.

    Prefers the record probe's own findings; when it is unavailable the row
    falls back to the wizard report's missing-required tuple so it still
    names what is wrong rather than reporting an empty warning. Enrolment
    keys already named by a required finding are not repeated.
    """
    findings = _profile_not_ready_findings(
        report,
        unset,
        profile_decode_context=profile_decode_context,
    )
    return DiagnosticCheck(
        name="profile.readiness",
        status=DiagnosticStatus.WARN,
        summary=tr(
            "cli.diagnostics.summary.profile_missing_fields.one"
            if len(findings) == 1
            else "cli.diagnostics.summary.profile_missing_fields.other",
            count=len(findings),
            fields=", ".join(finding.summary for finding in findings),
        ),
        precondition_verdict=_profile_not_ready_verdict(report, finding_count=len(findings)),
        findings=findings,
    )


def _profile_not_ready_findings(
    report: WizardStatusReport,
    unset: tuple[_UnsetProfileKey, ...],
    *,
    profile_decode_context: ProfileDecodeContext | None,
) -> tuple[DiagnosticFinding, ...]:
    missing_required = tuple(item for item in unset if item.finding.requirement == "required")
    if not missing_required:
        missing_required = tuple(
            _required_unset_key(key, profile_decode_context=profile_decode_context) for key in report.missing_required
        )
    already_named = {item.key for item in missing_required}
    enrolment = tuple(
        _required_unset_key(key, profile_decode_context=profile_decode_context)
        for key in report.missing_enrolment
        if key not in already_named
    )
    return tuple(item.finding for item in (*missing_required, *enrolment))


def _required_unset_key(key: str, *, profile_decode_context: ProfileDecodeContext | None) -> _UnsetProfileKey:
    return _UnsetProfileKey(
        key=key,
        finding=DiagnosticFinding(
            summary=profile_field_words(key, profile_decode_context=profile_decode_context),
            requirement=Requirement.REQUIRED,
        ),
    )


def _profile_not_ready_verdict(
    report: WizardStatusReport,
    *,
    finding_count: int,
) -> PreconditionVerdict:
    return diagnostic_action_verdict(
        condition_id="diagnostics.profile.required_fields.complete",
        evidence_id="diagnostics.profile.required_fields.observation",
        values={
            "missing_required_count": finding_count,
            "profile_name": report.active_profile or CLI_PROFILE_ID_PLACEHOLDER,
        },
        action_id="operator.profile.edit",
        argument_bindings=(
            resolved_verdict_binding(
                "profile_name",
                report.active_profile or CLI_PROFILE_ID_PLACEHOLDER,
            ),
        ),
    )


def profile_field_words(
    key: str,
    *,
    profile_decode_context: ProfileDecodeContext | None = None,
) -> str:
    """Name one profile field the way the profile editor names it.

    The label comes from the profile schema's locale catalogue, the same words
    the editor shows, so a diagnosis never shows a person a storage path. A key
    the schema does not resolve, or a call with no schema to resolve it
    against, is returned unchanged rather than guessed at.
    """
    from .user_profile.preflight import build_profile_preflight_requirement

    if profile_decode_context is None:
        return key
    return build_profile_preflight_requirement(key, schema=profile_decode_context.schema).label


def _auth_unavailable_check(health: ActiveProfileHealth) -> DiagnosticCheck:
    """Render auth readiness when workflow state cannot expose wizard status."""
    return DiagnosticCheck(
        name="auth.readiness",
        status=DiagnosticStatus.WARN,
        summary=tr("cli.diagnostics.summary.auth_state_unreadable"),
        precondition_verdict=_required_profile_health_verdict(health),
    )


def _required_profile_health_verdict(health: ActiveProfileHealth) -> PreconditionVerdict:
    """Return the health assessment's required typed refusal outcome.

    ``ActiveProfileHealth`` owns the applicability decision. A diagnostics
    consumer may preserve that verdict, but cannot infer a second recovery from
    the health status or from an error message.
    """
    verdict = health.precondition_verdict
    if verdict is None:
        raise DiagnosticModelError(
            f"non-ready active-profile health {health.status!r} has no precondition verdict",
        )
    return verdict


def auth_check(report: WizardStatusReport) -> DiagnosticCheck:
    """Render auth readiness from :class:`WizardStatusReport`."""
    if not report.auth_provider:
        return DiagnosticCheck(
            name="auth.readiness",
            status=DiagnosticStatus.WARN,
            summary=tr("cli.diagnostics.summary.auth_none"),
            precondition_verdict=diagnostic_action_verdict(
                condition_id="diagnostics.auth.provider.configured",
                evidence_id="diagnostics.auth.provider.observation",
                values={"configured": False},
                action_id="operator.auth.configure",
                argument_bindings=(
                    missing_verdict_binding("file"),
                    resolved_verdict_binding("provider", "certificate"),
                ),
                missing_argument_names=("file",),
            ),
        )
    if not report.login_ready:
        return DiagnosticCheck(
            name="auth.readiness",
            status=DiagnosticStatus.WARN,
            summary=tr(
                "cli.diagnostics.summary.auth_no_session",
                provider=_auth_provider_words(report.auth_provider),
            ),
            precondition_verdict=diagnostic_action_verdict(
                condition_id="diagnostics.auth.session.ready",
                evidence_id="diagnostics.auth.session.observation",
                values={"login_ready": False, "provider": report.auth_provider},
                action_id="operator.auth.login",
                argument_bindings=(resolved_verdict_binding("provider", report.auth_provider),),
            ),
        )
    return DiagnosticCheck(
        name="auth.readiness",
        status=DiagnosticStatus.OK,
        summary=tr(
            "cli.diagnostics.summary.auth_session_ready",
            provider=_auth_provider_words(report.auth_provider),
        ),
    )


def _auth_provider_words(provider: str) -> str:
    """Name a sign-in method by its catalogue label, or by its id when the catalogue has none."""
    from .auth.catalogue import get_auth_provider

    try:
        listing = get_auth_provider(provider)
    except KeyError:
        return provider
    return tr(str(listing.label))


def is_missing_active_bucket_session_failure(
    exc: BaseException,
    *,
    ports: DiagnosticsPorts,
) -> bool:
    """Classify a secure-state probe failure as a missing active bucket session.

    This verdict decides whether ``secure_state.load`` is not checked (the
    profile store is closed to this process) or fails (a real fault), and
    whether the raw exception text reaches the operator, so it reads the typed
    exception chain rather than rendered text.

    Scanning the rendered text for the class name could not survive this
    module's own contract: a producer that stops passing an authored sentence
    positionally leaves ``str(exc)`` degraded to a locale key which no longer
    contains the class name, so the scan would quietly stop matching and every
    cold start would report as a hard fault. It also matched in the wrong
    direction, classifying any unrelated failure whose message merely mentioned
    the class as an expected cold start, which downgrades a genuine fault to a
    warning and suppresses its detail.

    Both the ``__cause__`` and ``__context__`` edges are followed. An explicit
    ``raise ... from`` sets only the former and an incidental re-raise inside an
    ``except`` block sets only the latter, so a chain can fork across the two;
    the previous single-edge walk silently abandoned the ``__context__`` branch
    whenever a ``__cause__`` was present. Identity marking keeps a self- or
    mutually-referential chain from looping.
    """
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if ports.session_failure_classifier(current):
            return True
        pending.extend(link for link in (current.__cause__, current.__context__) if link is not None)
    return False


def _compact_exception(exc: BaseException) -> str:
    root = getattr(exc, "orig", None)
    if isinstance(root, BaseException):
        exc = root
    message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    return f"{type(exc).__name__}: {message}"


def overall_status(checks: tuple[DiagnosticCheck, ...]) -> DiagnosticStatusValue:
    """Return the worst status among diagnostic checks, ranked as :func:`worst_status` ranks."""
    return worst_status(check.status for check in checks)


def render_cli_version_text(report: CliVersionReport) -> str:
    """Render a compact text line for human-facing version output."""
    return f"{report.package_name} {report.package_version}"


def secure_object_unreadable_total(*, ports: DiagnosticsPorts) -> int | None:
    """Return the count of rows the current master key cannot decrypt, or ``None`` when unknown.

    ``None`` means the probe could not read every namespace and found no
    unreadable row in what it did read: the store is not known to be sound,
    so the answer is not zero. A positive count is returned even from a
    partial read, because those rows are known to be unreadable.

    Lightweight wrapper over :func:`_probe_secure_objects_integrity` for
    consumers (notably ``aeat app overview status``) that want to surface
    a concise "N rows unreadable" pointer towards
    ``aeat config repair`` without rendering the per-namespace breakdown
    themselves. The full breakdown remains the authority of
    :class:`ConfigRepairReport`.
    """
    probe = _probe_secure_objects(ports)
    if probe.report.unreadable_total == 0 and not probe.complete:
        return None
    return probe.report.unreadable_total


def preview_quarantine_unreadable_secure_objects(*, ports: DiagnosticsPorts) -> SecureObjectIntegrityReport:
    """Report the rows ``repair quarantine`` would move, mutating nothing.

    Backs the ``aeat config repair quarantine --dry-run`` preview. Runs
    the same per-namespace decryptability probe that
    :func:`quarantine_unreadable_secure_objects` uses to decide which
    rows to archive, but performs no copy and no delete: the
    ``secure_objects`` table is left exactly as found. The returned
    :class:`SecureObjectIntegrityReport` carries, per namespace, the
    ``unreadable`` count (= rows the non-dry-run verb would quarantine)
    and the ``readable`` count (= rows it would retain), so the
    operator can confirm the blast radius before committing - the same
    preview shape ``reset-progress --dry-run`` already offers.
    """
    return _probe_secure_objects_integrity(ports)


def quarantine_unreadable_secure_objects(*, ports: DiagnosticsPorts) -> SecureObjectIntegrityReport:
    """Move every undecryptable secure-object row into the quarantine table.

    Delegates to the injected secure-object diagnostic repository, whose
    storage implementation creates the quarantine archive table on first use,
    copies each undecryptable row's metadata and (still encrypted) payload into
    the archive, then deletes the row from the active ``secure_objects`` table.
    Decryptable rows are not touched.

    The user's ciphertext is preserved in the archive; nothing is
    auto-deleted. If a missing master key is later recovered (e.g.
    restored from a recovery-key backup), the operator can manually
    re-import rows from the quarantine table.

    Returns:
        A :class:`SecureObjectIntegrityReport` whose ``namespaces``
        report carries per-namespace ``unreadable`` counts (= rows
        moved to quarantine) and ``readable`` counts (= rows retained
        in ``secure_objects``).
    """
    ensure_models_rebuilt()

    namespaces = ports.secure_object_repository.quarantine_unreadable_rows()
    quarantined_total = sum(item.unreadable for item in namespaces)
    retained_total = sum(item.readable for item in namespaces)
    return SecureObjectIntegrityReport(
        namespaces=namespaces,
        readable_total=retained_total,
        unreadable_total=quarantined_total,
    )


__all__ = [
    "build_cli_version_report",
    "build_config_repair_report",
    "build_profile_check",
    "is_missing_active_bucket_session_failure",
    "preview_quarantine_unreadable_secure_objects",
    "profile_field_words",
    "quarantine_unreadable_secure_objects",
    "render_cli_version_text",
    "render_config_repair_text",
    "secure_object_unreadable_total",
]
