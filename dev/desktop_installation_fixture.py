"""Record what the command line serves the desktop's Instalación dialog, for the browser fixtures.

``config installation catalogue`` serves every act of the runtime's table with its form and
wording; ``config installation act`` serves how one act settled. This reads both through the
served layer's own functions, in every language: the catalogue as it is served, and one
outcome of each kind the dialog draws (a settled read, a settled change, a refused preview, a
failed act whose end another act reads, and a form that made no request) and the settled
document of each read the screen offers, presented from synthetic replies. The browser
fixture holds no act, field or text of its own. Run after
changing the act table, its wording or its presentation:

    uv run --no-sync python -m dev.desktop_installation_fixture [--check | --output DIR]
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from dev.fixture_projections.location import family_directory
from dev.fixture_projections.producer_output import emit, producer_arguments
from dev.prettier_json import dump_json

if TYPE_CHECKING:
    from cadrumo.entrypoints.installation.served import InstallationActOutcomeV1

_REQUEST = UUID("11111111-1111-4111-8111-111111111111")
_BOOT = UUID("22222222-2222-4222-8222-222222222222")
_CONNECTION = UUID("33333333-3333-4333-8333-333333333333")
_PROFILE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_SECOND_PROFILE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _outcomes() -> dict[str, InstallationActOutcomeV1]:
    """Present one outcome of each kind through the served layer."""
    from cadrumo.application.operations.error_detail import OperationErrorDetailKind, OperationErrorDetailV1
    from cadrumo.entrypoints.installation.acts import ActInputError
    from cadrumo.entrypoints.installation.door import ActCompleted, ActFailed, ActOutcome, ActRefused
    from cadrumo.entrypoints.installation.presentation import present_outcome
    from cadrumo.entrypoints.installation.served import invalid_outcome, served_outcome
    from cadrumo_client.contracts.installation_requests import (
        INSTALLATION_ACT_CONTRACTS,
        InstallationAct,
        InstallationFailed,
        InstallationRefused,
        ProfileListReply,
        RecoveryEnrollReply,
    )

    def served(
        act: InstallationAct, outcome: ActOutcome, *, preview: bool = False, changed: bool = False
    ) -> InstallationActOutcomeV1:
        contract = INSTALLATION_ACT_CONTRACTS[act]
        return served_outcome(
            present_outcome(outcome, contract, preview=preview),
            act,
            preview=preview,
            may_have_changed_records=changed,
        )

    refusal = OperationErrorDetailV1(
        kind=OperationErrorDetailKind.REGISTERED_ERROR,
        error_code="REFUSED_STORAGE_RECLAIM_UNCONFIRMED",
        message_key=None,
        context=(),
        precondition_verdict_json=None,
        refusal_words=None,
        refusal_words_language=None,
    )
    return {
        "listed": served(
            InstallationAct.PROFILE_LIST,
            ActCompleted(ProfileListReply(request_id=_REQUEST, runtime_boot_id=_BOOT, connection_id=_CONNECTION)),
        ),
        "enrolled": served(
            InstallationAct.RECOVERY_ENROLL,
            ActCompleted(
                RecoveryEnrollReply(
                    request_id=_REQUEST,
                    runtime_boot_id=_BOOT,
                    connection_id=_CONNECTION,
                    profile_id=_PROFILE,
                    enrolled=True,
                    changed=True,
                )
            ),
            changed=True,
        ),
        "refused_preview": served(
            InstallationAct.STORAGE_RECLAIM,
            ActRefused(
                InstallationRefused(
                    request_id=_REQUEST,
                    runtime_boot_id=_BOOT,
                    connection_id=_CONNECTION,
                    act=InstallationAct.STORAGE_RECLAIM,
                    detail=refusal,
                )
            ),
            preview=True,
        ),
        "failed": served(
            InstallationAct.RESET_START,
            ActFailed(
                InstallationFailed(
                    request_id=_REQUEST,
                    runtime_boot_id=_BOOT,
                    connection_id=_CONNECTION,
                    act=InstallationAct.RESET_START,
                ),
                may_have_changed_records=True,
            ),
            changed=True,
        ),
        "invalid": invalid_outcome(InstallationAct.STORAGE_RECLAIM, ActInputError(("area",))),
    }


def _reads() -> dict[str, InstallationActOutcomeV1]:
    """Present the settled document of each read the screen offers, by act."""
    from cadrumo.application.diagnostic_models import diagnostic_action_verdict
    from cadrumo.application.diagnostics_repair_documents import (
        RepairCheckDocument,
    )
    from cadrumo.application.operator_actions.projection import PreconditionVerdictSnapshot
    from cadrumo.application.storage_management.documents import StorageAreaIssuePayload, StorageAreaPayload
    from cadrumo.application.storage_management.models import (
        StorageAreaDisposition,
        StorageCheckIssueKind,
        StorageOccupancy,
    )
    from cadrumo.core.i18n.render import tr
    from cadrumo.core.storage_taxonomy import StorageArea
    from cadrumo.entrypoints.installation.door import ActCompleted
    from cadrumo.entrypoints.installation.presentation import present_outcome
    from cadrumo.entrypoints.installation.served import served_outcome
    from cadrumo_client.contracts.installation_requests import (
        INSTALLATION_ACT_CONTRACTS,
        InstallationAct,
        InstallationCompleted,
        ProfileListReply,
        ProfileListRow,
        RepairLogsReply,
        RepairReportReply,
        ReportVerifyDocumentReply,
        StorageCheckReply,
        StorageInventoryReply,
    )

    root = "synthetic-root"

    def area(name: StorageArea, entries: int, size: int, *, reclaimable: bool) -> StorageAreaPayload:
        return StorageAreaPayload(
            area=name,
            occupancy=StorageOccupancy.POPULATED if entries else StorageOccupancy.EMPTY,
            disposition=StorageAreaDisposition.RECLAIMABLE if reclaimable else StorageAreaDisposition.DURABLE,
            resolved_paths=1,
            entry_count=entries,
            footprint_bytes=size,
            reclaimable=reclaimable,
        )

    replies: dict[InstallationAct, InstallationCompleted] = {
        InstallationAct.STORAGE_INVENTORY: StorageInventoryReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            storage_root=root,
            areas=[
                area(StorageArea.STATE, 1046, 215501906, reclaimable=False),
                area(StorageArea.LOGS, 12, 1048576, reclaimable=False),
                area(StorageArea.CACHE, 0, 0, reclaimable=True),
            ],
        ),
        InstallationAct.STORAGE_CHECK: StorageCheckReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            storage_root=root,
            healthy=False,
            root_mode_enforced=False,
            checked_areas=4,
            issues=[
                StorageAreaIssuePayload(kind=StorageCheckIssueKind.MISSING_PATH, path=root, area=StorageArea.EXPORTS)
            ],
        ),
        InstallationAct.PROFILE_LIST: ProfileListReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            active_profile="Synthetic profile",
            profiles=(
                ProfileListRow(name="Synthetic profile", bucket_id=_PROFILE, active=True),
                ProfileListRow(name="Second profile", bucket_id=_SECOND_PROFILE, active=False),
            ),
        ),
        InstallationAct.REPAIR_REPORT: RepairReportReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            overall="warn",
            package_name="cadrumo",
            package_version="0.0.0",
            python_version="3.0.0",
            log_file=root,
            setup=None,
            secure_objects=None,
            checks=(
                RepairCheckDocument(
                    name="secure_state.load",
                    status="ok",
                    summary=tr("cli.diagnostics.summary.state_backend_readable"),
                    audience="operator",
                    findings=(),
                ),
                RepairCheckDocument(
                    name="profile.storage",
                    status="warn",
                    summary=tr("cli.diagnostics.summary.profile_none"),
                    precondition_action=PreconditionVerdictSnapshot.from_verdict(
                        diagnostic_action_verdict(
                            condition_id="diagnostics.profile.selected",
                            evidence_id="diagnostics.profile.selection_observation",
                            values={"status": "none"},
                            action_id="operator.profile.list",
                        )
                    ),
                    audience="operator",
                    findings=(),
                ),
            ),
        ),
        InstallationAct.REPAIR_LOGS: RepairLogsReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            path=root,
            lines=("synthetic log line",),
        ),
        InstallationAct.REPORT_VERIFY_DOCUMENT: ReportVerifyDocumentReply(
            request_id=_REQUEST,
            runtime_boot_id=_BOOT,
            connection_id=_CONNECTION,
            operation="modelo.work.report_verify",
            path=root,
            outcome="refused",
            store_checked=False,
            reasons=["text_layer_mismatch"],
            checks=[],
        ),
    }
    return {
        act.value: served_outcome(
            present_outcome(ActCompleted(reply), INSTALLATION_ACT_CONTRACTS[act]),
            act,
            preview=False,
            may_have_changed_records=False,
        )
        for act, reply in replies.items()
    }


def render_fixture() -> str:
    """Serve the catalogue and the outcomes in every language."""
    from cadrumo.core.external_constants import OutputLanguage
    from cadrumo.entrypoints.installation.served import installation_catalogue
    from cadrumo.entrypoints.installation.texts import worded_in

    languages: dict[str, object] = {}
    for language in OutputLanguage:
        with worded_in(language.value):
            languages[language.value] = {
                "catalogue": installation_catalogue().model_dump(mode="json"),
                "outcomes": {name: outcome.model_dump(mode="json") for name, outcome in _outcomes().items()},
                "reads": {act: outcome.model_dump(mode="json") for act, outcome in _reads().items()},
            }
    return dump_json(languages)


def main() -> None:
    """Write, verify or redirect the browser fixture."""
    arguments = producer_arguments(__doc__)
    emit(
        {family_directory("desktop-installation") / "installation.json": render_fixture()},
        arguments,
        remedy="uv run --no-sync python -m dev.desktop_installation_fixture",
    )


if __name__ == "__main__":
    main()
