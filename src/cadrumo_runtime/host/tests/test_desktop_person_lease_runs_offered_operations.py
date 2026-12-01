"""The desktop window offers only operations its person's lease can run through to their result.

The window names operations from the host's closed relay families, which are
read from the registered contracts. A person's sign-in holds the profile's
whole ceiling, so an offered operation is refused only when it is missing from
the shipped contracts or when its executor asks for a door its own access
resolution withholds. The runtime asks the second question at every START,
RESUME and COMMIT with the scope the person was admitted under; the cases
below ask it the same way, over the real resolvers and the real executor.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.outbound.llm import column_role_mapping
from cadrumo.application.export.google_review_operation_contracts import (
    GOOGLE_REVIEW_OPERATION_DEFINITION_ID,
    GoogleReviewRequest,
)
from cadrumo.application.invoices.catalogue_intake_contracts import (
    INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    InvoiceImportProjection,
    InvoiceImportRequest,
    InvoiceIntakeExecutionResult,
)
from cadrumo.application.invoices.catalogue_intake_executor import InvoiceIntakeExecutor
from cadrumo.application.operations import profile_guard
from cadrumo.application.operations.access_resolution import (
    OperationAccessContext,
    ResolvedOperationAccess,
    resolve_operation_access,
)
from cadrumo.application.operations.models import OperationIdentity, OperationRequest
from cadrumo.application.operations.owner import OperationExecutorContext
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.operation_access_policy import operation_scope_refusal
from cadrumo.core.field_role import FieldRole
from cadrumo.core.operations import OperationEffect, OperationFrontendProjection, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.iva.schema import InvoiceKind
from cadrumo.entrypoints import invoice_intake_operation_composition
from cadrumo.entrypoints.invoice_intake_operation_composition import build_invoice_intake_ports
from cadrumo.entrypoints.operation_composition import build_manifest_operation_registry
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, Availability, OperationAccessRequest

from ..profile_scope import person_profile_scope

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("08908908-0890-4089-8089-089089089089")
_CLIENT = UUID("08908908-0890-4089-8089-0890890890dd")
_RELAY_FAMILIES = ("ledger", "modelo")
_SHELL = Path(__file__).parents[4] / "native" / "desktop" / "src-tauri" / "src" / "shell"


def _offered_definitions() -> tuple[str, ...]:
    """The definitions the window may name, read from the host's closed relay families."""
    offered: list[str] = []
    for family in _RELAY_FAMILIES:
        document = json.loads((_SHELL / family / "relay_contracts.json").read_text(encoding="utf-8"))
        offered.extend(document["operations"])
    return tuple(offered)


def test_every_offered_operation_is_registered_and_within_the_persons_ceiling() -> None:
    registry = build_manifest_operation_registry()
    scope = person_profile_scope(registry.public_contract_set, _CLIENT)
    offered = _offered_definitions()

    assert offered, "the relay families name no operation"
    missing = [item for item in offered if item not in scope.operations]
    assert missing == [], missing
    assert {AccessAction.SUBMIT, AccessAction.START, AccessAction.RESUME, AccessAction.COMMIT} <= scope.actions


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def phase(self, value: str) -> None:
        del value

    async def effect(self, value: OperationEffect) -> None:
        self.effects.append(value)


class _Operands:
    def __init__(self) -> None:
        self.value: BaseModel | None = None

    async def put(self, value: BaseModel, *, written_at: datetime) -> str:
        del written_at
        self.value = value
        return "d" * 64


class _PersonLeaseFence:
    """Open an irreversible section only under a COMMIT the person's admitted scope runs.

    This is the question the runtime asks before the section opens: the
    request's own access resolution for COMMIT, replaying its admitted
    submission, against the scope recorded when the person submitted it.
    """

    def __init__(self, registry: OperationRegistry, request: OperationRequest[BaseModel], scope: AccessScope) -> None:
        self._registry, self._request, self._scope = registry, request, scope
        self.opened = 0

    def _resolve(self, action: AccessAction, admitted: OperationAccessRequest | None) -> ResolvedOperationAccess:
        contract = self._registry.lookup_public_contract(self._request.definition_id)
        context = OperationAccessContext(
            profile_id=_PROFILE,
            destination_id=_CLIENT,
            action=action,
            frontend=OperationFrontendProjection.DESKTOP,
            contract=contract,
            published_authority=Availability.AVAILABLE,
            admitted_request=admitted,
        )
        return resolve_operation_access(registry=self._registry, request=self._request, context=context)

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        submitted = self._resolve(AccessAction.SUBMIT, None)
        commit = self._resolve(AccessAction.COMMIT, submitted.request)
        refusal = operation_scope_refusal(request=commit.request, policy=commit.policy, scope=self._scope)
        if refusal is not None:
            raise ProfileAccessRefusedError(refusal.code)
        self.opened += 1
        yield


def _book(tmp_path: Path) -> Path:
    """A synthetic book of issued invoices whose headers are not the product's own names."""
    path = tmp_path / "facturas-emitidas.csv"
    path.write_text(
        "Fecha,Numero,Cliente,NIF cliente,Base imponible,Tipo IVA\n"
        # A preview reads no row's values, so the row's date is any day.
        f"{date.today():%d/%m/%Y},F-1,Cliente Sintetico SL,B00010017,100.00,21\n",
        encoding="utf-8",
    )
    return path


def test_the_desktop_person_previews_an_invoice_book_its_column_reader_is_asked_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An invoice book preview is admitted as a read and runs as one, the mapping lane included."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(invoice_intake_operation_composition, "require_active_bucket_id", lambda: str(_PROFILE))
    asked: list[Sequence[str]] = []

    def declined(headers: Sequence[str]) -> None:
        asked.append(tuple(headers))

    # The model stands in for the local reader only; it declines, as an unready reader's caller sees.
    monkeypatch.setattr(column_role_mapping, "resolve_header_roles", declined)
    registry = build_manifest_operation_registry()
    request = OperationRequest[BaseModel](
        definition_id=INVOICE_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=InvoiceImportRequest(
            profile_id=_PROFILE, kind=InvoiceKind.ISSUED, source_path=str(_book(tmp_path)), preview=True
        ),
    )
    fence = _PersonLeaseFence(registry, request, person_profile_scope(registry.public_contract_set, _CLIENT))
    events, operands = _Events(), _Operands()

    with bundled_indexed_authority().operation() as operation:
        context = cast(
            OperationExecutorContext,
            cast(
                object,
                SimpleNamespace(
                    identity=OperationIdentity(
                        operation_id="b" * 64, definition_id=request.definition_id, subject_ref=request.subject_ref
                    ),
                    authority_operation=operation,
                    events=events,
                    operands=operands,
                    cancellation=fence,
                ),
            ),
        )
        asyncio.run(InvoiceIntakeExecutor(build_invoice_intake_ports).execute(request, context))

    assert asked, "the book's headers never reached the column reader"
    assert isinstance(operands.value, InvoiceIntakeExecutionResult)
    projection = operands.value.projection
    assert isinstance(projection, InvoiceImportProjection) and projection.preview
    assert projection.created == 0 and fence.opened == 0
    assert all(effect is OperationEffect.NONE for effect in events.effects)
    assert any(column.role is FieldRole.UNMAPPED for column in projection.columns)


def test_the_desktop_person_reviews_answers_and_commits_a_google_publication() -> None:
    """The Google publication asks a human to review and answer it; the person's scope admits every door it asks."""
    registry = build_manifest_operation_registry()
    request = OperationRequest[BaseModel](
        definition_id=GOOGLE_REVIEW_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=GoogleReviewRequest(profile_id=_PROFILE, calculation_revision_id="c" * 64, publication_id=UUID(int=7)),
    )
    scope = person_profile_scope(registry.public_contract_set, _CLIENT)
    fence = _PersonLeaseFence(registry, request, scope)
    submitted = fence._resolve(AccessAction.SUBMIT, None)
    assert submitted.policy.requires_human
    assert {AccessAction.REVIEW, AccessAction.RESPOND, AccessAction.COMMIT} <= submitted.policy.actions
    for action in (
        AccessAction.START,
        AccessAction.REVIEW,
        AccessAction.RESPOND,
        AccessAction.RESUME,
        AccessAction.COMMIT,
    ):
        resolved = fence._resolve(action, submitted.request)
        refusal = operation_scope_refusal(request=resolved.request, policy=resolved.policy, scope=scope)
        assert refusal is None, (action, refusal)
