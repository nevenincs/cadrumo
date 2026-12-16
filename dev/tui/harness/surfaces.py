"""Development full-screen surfaces, each built the way production builds it.

Every builder here composes the app from the same doors the CLI hands it —
the real registration door, the real login door, and the real overview and
status projections. A builder that hand-made a
view-model would produce a surface that renders, and tell you nothing
about the one the operator meets.

Surfaces that need a profile say so through ``needs_profile``; the runner
enters the harness storage root and creates it before building.

The interactive setup experience is ``registration`` (create credentials)
followed by ``manager`` (fill and edit profile fields). The harness exposes
only operator-reachable interactive surfaces.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from typing import Any

from textual.app import App

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.entrypoints.tui.tests.fixture import registration_attempt


@dataclass(frozen=True)
class Surface:
    """One drivable surface."""

    name: str
    summary: str
    build: Callable[[PinnedAuthorityOperation], App[Any]]
    """Builds the app under the one authority lease the harness holds for the whole run."""
    needs_profile: bool = False
    needs_session: bool = False
    """Whether the surface reads through the ACTIVE-profile pointer.

    A profile that merely exists is not enough for these: they resolve the
    active bucket, so the harness must unlock one first."""
    interfaces: tuple[str, ...] = ()
    """The interface classes this surface paints at its OPENING frame.

    Declared here so the review tooling reads coverage from the surface
    registry rather than keeping a second, hand-maintained opinion of which
    classes a surface covers. Empty means the surface has not declared it and
    the reviewer's static table remains the only claim.
    """
    provision: Callable[[], AbstractContextManager[str]] | None = None
    """Dedicated fixture provisioning, for a surface ``needs_profile`` alone
    can't express -- a distinct storage root, extra profile facts, or a
    persisted record beyond a bare profile. Entered instead of the shared
    ``needs_profile``/``needs_session`` path; a surface sets one or the
    other, never both."""


def _unleased(build: Callable[[], App[Any]]) -> Callable[[PinnedAuthorityOperation], App[Any]]:
    """Adapt a builder that reads no governed fact to the harness's leased build signature."""
    return lambda _operation: build()


def _registration() -> App[Any]:
    from cadrumo.core.credentials import assess_profile_password
    from cadrumo.entrypoints.tui.components.host import ScreenHostApp
    from cadrumo.entrypoints.tui.secret.registration import RegistrationScreen

    return ScreenHostApp(RegistrationScreen(assess=assess_profile_password, register=registration_attempt))


def _login() -> App[Any]:
    import asyncio
    from uuid import UUID

    from cadrumo.application.user_profile.login_interaction import preselected_profile_login_id, profile_login_choices
    from cadrumo.core.async_cleanup import close_async_resources
    from cadrumo.core.operations import OperationFrontendProjection
    from cadrumo.entrypoints.tui.components.host import ScreenHostApp
    from cadrumo_client.transport.frontend_client import FrontendClient
    from cadrumo_client.transport.installed_client import open_installed_client
    from cadrumo_runtime.host.frontend.tui.secret.runtime_login import RuntimeLoginScreen
    from cadrumo_runtime.host.frontend.tui.secret.runtime_login_contracts import RuntimeLoginHandoff

    async def open_client(profile_id: UUID) -> FrontendClient:
        return await open_installed_client(profile_id=profile_id, frontend=OperationFrontendProjection.TUI)

    class LoginSurface(ScreenHostApp[RuntimeLoginHandoff]):
        """Keep an accepted runtime connection owned until the surface exits."""

        def __init__(self) -> None:
            self.handoff: RuntimeLoginHandoff | None = None
            self.accepting = True
            super().__init__(
                RuntimeLoginScreen(
                    choices=profile_login_choices(),
                    open_client=open_client,
                    accept_handoff=self.accept,
                    preselected=preselected_profile_login_id(None),
                )
            )

        def accept(self, handoff: RuntimeLoginHandoff) -> bool:
            if not self.accepting or not self.is_running or self.handoff is not None:
                return False
            self.handoff = handoff
            return True

        async def close(self) -> None:
            if self.handoff is not None:
                await asyncio.to_thread(self.handoff.client.close)
                self.handoff = None

        async def on_unmount(self) -> None:
            self.accepting = False
            await close_async_resources(self, task_name="tui-harness-login-close")

    return LoginSurface()


def _manager() -> App[Any]:
    from cadrumo.application.user_profile.fact_write import apply_manager_profile_field_mutation
    from cadrumo.application.user_profile.overview import build_profile_overview
    from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
    from cadrumo.application.user_profile.profile_summary import summary_inventory
    from cadrumo.application.wizard.catalogue import build_setup_flow
    from cadrumo.core.bucket_pointer import require_active_bucket_id
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
    from cadrumo.entrypoints.tui.components.host import ScreenHostApp
    from cadrumo.entrypoints.tui.profile.overview import ProfileManagerScreen

    profile_id = require_active_bucket_id()
    # The label comes from the summary projection, not the authenticated
    # aggregate: `load` takes a per-profile custody lock and reads password
    # material, the transaction journal and the label head to hand back a
    # string this surface already has an unlocked session for.
    label = next(
        (item.label for item in summary_inventory().summaries if item.profile_id == profile_id),
        "",
    )
    # The overview is projected inside the lease and against the schema it
    # pins, exactly as the installed session projects it; the lease ends with
    # this block.
    with bundled_indexed_authority().operation() as operation:
        profile_decode_context = operation.profile_decode_context()
        profiles = ProfileRecordRepository.for_current_session(
            profile_id,
            profile_decode_context=profile_decode_context,
        )
        overview = build_profile_overview(
            profiles.load(profile_id),
            label=label,
            schema=profile_decode_context.schema,
            flow=build_setup_flow(operation),
            authority=operation,
        )

    def _persist(path: str, value: str, expected_revision: int, expected_content_digest: str):
        with bundled_indexed_authority().operation() as operation:
            record = apply_manager_profile_field_mutation(
                profile_id=profile_id,
                path=path,
                value=value,
                expected_revision=expected_revision,
                expected_content_digest=expected_content_digest,
                profile_decode_context=operation.profile_decode_context(),
                authority=operation,
            )
            return build_profile_overview(
                record,
                label=label,
                schema=operation.profile_decode_context().schema,
                flow=build_setup_flow(operation),
                authority=operation,
            )

    return ScreenHostApp(
        ProfileManagerScreen(
            overview,
            persist=_persist,
        )
    )


def _workbench_surfaces() -> tuple[Surface, ...]:
    """Expose every declared workbench fixture as a drivable review surface.

    The fixture registry is the authority on which workbench states exist and
    what each one builds; this only gives each of them the harness shape the
    renderer drives. A fixture added there appears here with no edit on this
    side, which is what keeps the review inventory from disagreeing with the
    fixtures it claims to cover.

    None of them needs a profile: a workbench fixture is an immutable,
    non-sensitive projection built in memory, which is the property that lets
    the whole matrix render without provisioning encrypted storage per state.
    """
    from cadrumo.entrypoints.tui.tests.workbench_fixtures import WORKBENCH_FIXTURES

    return tuple(
        Surface(
            spec.fixture_id,
            f"{spec.surface_id} in its {spec.scenario.value} state",
            spec.build,
            needs_profile=False,
            interfaces=spec.interfaces,
        )
        for spec in WORKBENCH_FIXTURES
    )


def _declarations_surfaces() -> tuple[Surface, ...]:
    """Clearly synthetic safe portfolio facts rendered by the production screens."""
    from .declarations_fixtures import build_external_details, build_grouped, build_picker_modelo, build_picker_period

    return (
        Surface(
            "declarations-portfolio",
            "Synthetic grouped filing portfolio",
            _unleased(build_grouped),
            interfaces=("cadrumo.entrypoints.tui.declarations.grouped.GroupedDeclarationsScreen",),
        ),
        Surface(
            "declarations-new-modelo",
            "Registry choices in the new-declaration picker",
            _unleased(build_picker_modelo),
            interfaces=("cadrumo.entrypoints.tui.declarations.picker.NewDeclarationPicker",),
        ),
        Surface(
            "declarations-new-period",
            "Worded supported periods in the new-declaration picker",
            _unleased(build_picker_period),
            interfaces=("cadrumo.entrypoints.tui.declarations.picker.NewDeclarationPicker",),
        ),
        Surface(
            "declarations-external-details",
            "Synthetic independent AEAT filing observation",
            _unleased(build_external_details),
            interfaces=("cadrumo.entrypoints.tui.declarations.external_details.ExternalFilingDetailsScreen",),
        ),
    )


def _profile_surfaces() -> tuple[Surface, ...]:
    """Reach the setup stages and editors on fresh, encrypted synthetic profiles."""
    from .profile_fixtures import (
        ProfileFixtureState,
        build_profile_fixture,
        profile_fixture_interfaces,
        profile_fixture_storage,
    )

    return tuple(
        Surface(
            f"profile-{state.value}",
            f"Profile setup or editing: {state.value}",
            _unleased(partial(build_profile_fixture, state)),
            interfaces=profile_fixture_interfaces(state),
            provision=partial(profile_fixture_storage, state),
        )
        for state in ProfileFixtureState
    )


def _ledger_own_account_surfaces() -> tuple[Surface, ...]:
    """Every state of the own bank account setup screen over a synthetic register."""
    from .ledger_fixtures import OwnAccountFixtureState, build_own_account_fixture, own_account_fixture_interfaces

    return tuple(
        Surface(
            f"ledger-own-accounts-{state.value}",
            f"Own bank account setup: {state.value}",
            lambda operation, state=state: build_own_account_fixture(state, operation=operation),
            interfaces=own_account_fixture_interfaces(state),
        )
        for state in OwnAccountFixtureState
    )


def _ledger_import_account_surfaces() -> tuple[Surface, ...]:
    """The import screen's own-account binding over a synthetic register."""
    from .ledger_fixtures import ImportAccountFixtureState, build_import_account_fixture

    return tuple(
        Surface(
            f"ledger-import-account-{state.value}",
            f"Statement import bound to an own account: {state.value}",
            lambda operation, state=state: build_import_account_fixture(state, operation=operation),
            interfaces=("cadrumo.entrypoints.tui.ledger.import_flow.LedgerImportScreen",),
        )
        for state in ImportAccountFixtureState
    )


def _ledger_entries_surfaces() -> tuple[Surface, ...]:
    """Every state of the ledger entries and export tools over synthetic doors."""
    from .ledger_entries_fixtures import EntriesFixtureState, build_entries_fixture, entries_fixture_interfaces

    return tuple(
        Surface(
            f"ledger-entries-{state.value}",
            f"Ledger entries and export: {state.value}",
            _unleased(partial(build_entries_fixture, state)),
            interfaces=entries_fixture_interfaces(state),
        )
        for state in EntriesFixtureState
    )


def _ledger_categorisation_surfaces() -> tuple[Surface, ...]:
    """Every state of the ledger categorisation tools over synthetic doors."""
    from .ledger_categorisation_fixtures import (
        CategorisationFixtureState,
        build_categorisation_fixture,
        categorisation_fixture_interfaces,
    )

    return tuple(
        Surface(
            f"ledger-categorisation-{state.value}",
            f"Ledger categorisation: {state.value}",
            _unleased(partial(build_categorisation_fixture, state)),
            interfaces=categorisation_fixture_interfaces(state),
        )
        for state in CategorisationFixtureState
    )


def _ledger_evidence_files_surfaces() -> tuple[Surface, ...]:
    """Every state of the ledger evidence and attachments tools over synthetic doors."""
    from .ledger_evidence_files_fixtures import (
        EvidenceFilesFixtureState,
        build_evidence_files_fixture,
        evidence_files_fixture_interfaces,
    )

    return tuple(
        Surface(
            f"ledger-evidence-files-{state.value}",
            f"Ledger evidence and attachments: {state.value}",
            _unleased(partial(build_evidence_files_fixture, state)),
            interfaces=evidence_files_fixture_interfaces(state),
        )
        for state in EvidenceFilesFixtureState
    )


def _ledger_invoices_surfaces() -> tuple[Surface, ...]:
    """Every state of the ledger records, invoices and reconciliation tools over synthetic doors."""
    from .ledger_invoices_fixtures import InvoicesFixtureState, build_invoices_fixture, invoices_fixture_interfaces

    return tuple(
        Surface(
            f"ledger-invoices-{state.value}",
            f"Ledger records, invoices and reconciliation: {state.value}",
            _unleased(partial(build_invoices_fixture, state)),
            interfaces=invoices_fixture_interfaces(state),
        )
        for state in InvoicesFixtureState
    )


def _ledger_registers_surfaces() -> tuple[Surface, ...]:
    """Every state of the ledger registers tools over synthetic doors."""
    from .ledger_registers_fixtures import RegisterFixtureState, build_register_fixture, register_fixture_interfaces

    return tuple(
        Surface(
            f"ledger-registers-{state.value}",
            f"Ledger registers: {state.value}",
            _unleased(partial(build_register_fixture, state)),
            interfaces=register_fixture_interfaces(state),
        )
        for state in RegisterFixtureState
    )


def _modelo_export_surfaces() -> tuple[Surface, ...]:
    """The export dialog's own-account choice and the result that names it."""
    from .modelo_export_fixtures import (
        ModeloExportFixtureState,
        build_modelo_export_fixture,
        modelo_export_fixture_interfaces,
    )

    return tuple(
        Surface(
            f"modelo-export-{state.value}",
            f"Modelo export with an own-account choice: {state.value}",
            lambda operation, state=state: build_modelo_export_fixture(state, operation=operation),
            interfaces=modelo_export_fixture_interfaces(state),
        )
        for state in ModeloExportFixtureState
    )


SURFACES: dict[str, Surface] = {
    s.name: s
    for s in (
        *_workbench_surfaces(),
        *_declarations_surfaces(),
        *_profile_surfaces(),
        *_ledger_own_account_surfaces(),
        *_ledger_import_account_surfaces(),
        *_ledger_entries_surfaces(),
        *_ledger_categorisation_surfaces(),
        *_ledger_evidence_files_surfaces(),
        *_ledger_invoices_surfaces(),
        *_ledger_registers_surfaces(),
        *_modelo_export_surfaces(),
        Surface(
            "registration",
            "THE REAL setup wizard, step 1: credential-first profile creation",
            _unleased(_registration),
            needs_profile=False,
            interfaces=(
                "cadrumo.entrypoints.tui.secret.registration.RegistrationScreen",
                "cadrumo.entrypoints.tui.secret.credentials.CredentialScreen",
            ),
        ),
        Surface(
            "login",
            "The way back into a locked profile",
            _unleased(_login),
            needs_profile=True,
            interfaces=("cadrumo_runtime.host.frontend.tui.secret.runtime_login.RuntimeLoginScreen",),
        ),
        Surface(
            "manager",
            "Profile manager over the active profile",
            _unleased(_manager),
            needs_profile=True,
            needs_session=True,
            interfaces=("cadrumo.entrypoints.tui.profile.overview.ProfileManagerScreen",),
        ),
    )
}


def resolve(name: str) -> Surface:
    """Return the named surface, or refuse listing the accepted set."""
    try:
        return SURFACES[name]
    except KeyError:
        accepted = ", ".join(sorted(SURFACES))
        message = f"unknown surface {name!r}; accepted: {accepted}"
        raise KeyError(message) from None


__all__ = ["SURFACES", "Surface", "resolve"]
