"""Canonical real-lifecycle conformance matrix for the censal operation."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.aeat.browser.factory import default_browser_session_factory
from cadrumo.adapters.outbound.aeat.sede.censal_datos import parse_censal_datos
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.application.operations.interactions import (
    OperationApplyResponse,
    OperationRejectResponse,
)
from cadrumo.application.operations.models import (
    OperationRequest,
    OperationTerminalReceipt,
)
from cadrumo.application.operations.operation_definition import OperationDefinition
from cadrumo.application.operations.persistence.leases import operation_conflict_scope_reference
from cadrumo.application.operator_actions.models import ActionReference
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.capsule_record import ProfileRecordStore
from cadrumo.application.user_profile.censal_operation import (
    CensalFieldIntent,
    CensalOperationAcquisition,
    CensalOperationExecutor,
    CensalProfileBaseline,
    CensalReviewedOperand,
    build_censal_operation_definition,
)
from cadrumo.application.user_profile.censo_sync import CENSO_SOURCE_TAG
from cadrumo.application.user_profile.cotejo_apply import (
    CensoDivergence,
    CotejoRevisionNotAdvancedError,
    apply_cotejo,
    open_censo_divergences,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.application.user_profile.tests.censal_intent_support import censal_field_intents
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.adapter_composition_ports import build_censal_fetch_port
from cadrumo.tests.inventory import FIXTURES_DIR
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...adapters.persistence.operations.tests.test_censal_operation_executor import (
    NOW,
    RESPONSE_TOKEN,
    censal_request_payload,
    censal_supervisor,
    start,
    subject,
    wait_for_phase,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...tests.aeat_literal_fixtures import (
    CENSO_CONSULTATION_URL_FIXTURE,
)

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

# The captured page names a municipio ("28079 - MADRID") and an office ("28600 - OFICINA
# EJEMPLO") but carries no actividades consultation, so the two activity-date paths
# project no fact and are not part of the adopted/divergent set.
_VALUES = {
    "contact.fiscal_address": "CALLE NOMBRE VIA EJEMPLO NUM 1 7 9, 28001 MADRID MADRID",
    "contact.postcode": "28001",
    "contact.fiscal_address_cadastral_reference": "0000001AA0000A0001AA",
    "contact.fiscal_address_province_code": "28",
    "contact.fiscal_address_municipality_code": "28079",
    "contact.fiscal_address_municipality_name": "MADRID",
    "censo.aeat_delegacion_code": "28",
    "censo.aeat_administracion_code": "600",
    "censo.aeat_administracion_name": "OFICINA EJEMPLO",
}
_PATHS = tuple(_VALUES)


def test_censal_review_contract_joins_the_tui_profile_edit_action() -> None:
    assert _test_censal_operation_definition().action_reference == ActionReference(action_id="operator.profile.edit")


def _test_censal_operation_definition() -> OperationDefinition:
    return build_censal_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=default_browser_session_factory,
        operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        censal_fetch_port=build_censal_fetch_port(),
        provider_preflight=lambda _profile_id, _operation: None,
    )


def _test_censal_operation_definition_id() -> str:
    return _test_censal_operation_definition().definition_id


class _LocalHttpResource:
    """Real local HTTP server retained until supervisor settlement."""

    def __init__(self, server: asyncio.Server) -> None:
        self.server = server
        self.closed = False

    async def close(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        self.closed = True


class _LocalHttpCensalAcquisition:
    """Fetch the captured AEAT page over a real socket and parse it canonically."""

    def __init__(self) -> None:
        self.calls = 0

        self.resources: list[_LocalHttpResource] = []

    async def __call__(self) -> CensalOperationAcquisition:
        self.calls += 1
        html = (
            (FIXTURES_DIR / "aeat-sede" / "censal-datos-mdcacceso.html")
            .read_bytes()
            .replace(b"Y0000001Z", b"12345678Z")
        )

        async def serve(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await _reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: "
                + str(len(html)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + html
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        resource = _LocalHttpResource(server)
        self.resources.append(resource)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /censo/consulta HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        await writer.drain()
        raw = await reader.read()
        writer.close()
        await writer.wait_closed()
        _headers, body = raw.split(b"\r\n\r\n", 1)
        observation = parse_censal_datos(
            body.decode("utf-8"),
            source_url=f"http://127.0.0.1:{port}/censo/consulta",
        )
        return CensalOperationAcquisition(observation=observation, resource=resource)


class _PreEntryBoundary:
    """Deterministic typed seam controlling entry to the irreversible section."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self) -> None:
        self.reached.set()
        await self.release.wait()


def _request(profile_id: str, adopted_paths: frozenset[str]):
    payload = censal_request_payload(profile_id).model_copy(
        update={"field_intents": censal_field_intents(dict.fromkeys(adopted_paths, CensalFieldIntent.ADOPT))}
    )
    return OperationRequest(
        definition_id=_test_censal_operation_definition_id(),
        subject_ref=profile_id,
        payload=payload,
    )


def _apply_response(operation_id: str, pending):
    return OperationApplyResponse(
        interaction_id=pending.request.interaction_id,
        operation_id=operation_id,
        revision=pending.request.revision,
        response_token=RESPONSE_TOKEN,
        continuation_digest=pending.request.continuation_digest,
        reviewed_proposal_digest=pending.reviewed_proposal_digest,
        actor_ref="operator:s33-conformance",
        responded_at=NOW + timedelta(minutes=2),
        baseline_digest=pending.baseline_digest,
        proposed_effect_digest=pending.proposed_effect_digest,
    )


def test_reviewed_preserve_of_equal_effective_value_does_not_record_a_divergence(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _profile_create_context_for_test, decode_context = profile_authority_contexts()
    with subject(tmp_path) as (profile_id, _objects, _session):
        apply_cotejo(
            None,
            adopted=(UserProfileFact(path="contact.postcode", value="28001"),),
            divergences=(),
            profile_decode_context=decode_context,
            authority=operation,
        )
        record = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode_context).load(
            profile_id
        )
        html = (FIXTURES_DIR / "aeat-sede" / "censal-datos-mdcacceso.html").read_text(encoding="utf-8")
        observation = parse_censal_datos(
            html.replace("Y0000001Z", "12345678Z"),
            source_url=CENSO_CONSULTATION_URL_FIXTURE,
        )
        proposal = CensalReviewedOperand(
            observation=observation,
            baseline=CensalProfileBaseline.from_record(record),
            field_intents=censal_field_intents(),
        )

        apply_cotejo(None, reviewed_proposal=proposal, profile_decode_context=decode_context, authority=operation)
        updated = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode_context).load(
            profile_id
        )
        divergences = open_censo_divergences(updated)

        assert record_to_path_values(updated)["contact.postcode"] == "28001"
        assert tuple(row.axis for row in divergences) == tuple(path for path in _PATHS if path != "contact.postcode")


def test_censal_operation_worker_preflight_refuses_before_any_remote_read(tmp_path: Path) -> None:
    """The composed provider preflight runs for the exact profile before acquisition."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    preflight_profile_ids: list[str] = []

    def provider_preflight(profile_id, _operation) -> None:
        preflight_profile_ids.append(str(profile_id))
        raise ProfileAccessRefusedError(AccessDenialCode.PROVIDER_REQUIRED)

    with subject(tmp_path) as (profile_id, objects, session):
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_before = ProfileRecordStore(session=session).history()
        owner = censal_supervisor(
            root=tmp_path / "operations",
            objects=objects,
            executor=CensalOperationExecutor(
                certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                browser_session_factory=default_browser_session_factory,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                censal_fetch_port=build_censal_fetch_port(),
                provider_preflight=provider_preflight,
                acquire=acquisition,
            ),
            owner="1" * 64,
            token="2" * 64,
        )

        async def run():
            operation_id = await owner.submit(_request(profile_id, frozenset(_PATHS)), operation_id="3" * 64)
            return await start(owner, operation_id)

        settled = asyncio.run(run())

        assert preflight_profile_ids == [profile_id]
        assert acquisition.calls == 0
        assert settled.lifecycle is OperationLifecycle.TERMINAL
        assert settled.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        assert settled.effect is OperationEffect.NONE
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )
        assert ProfileRecordStore(session=session).history() == history_before


async def _settle_when_stopped(supervisor, operation_id: str, receipt: OperationTerminalReceipt):
    """Return the terminal the resumed continuation settled, checked against the expected receipt.

    A continuation settles its own result, so the test observes that settlement
    rather than racing it with a second one.
    """
    terminal = await asyncio.wait_for(supervisor.await_terminal(operation_id), timeout=30)
    assert terminal.terminal_condition is receipt.condition
    assert terminal.effect is receipt.effect
    return terminal


@pytest.mark.parametrize(
    "adopted_paths",
    [*(frozenset({path}) for path in _PATHS), frozenset(_PATHS)],
    ids=[*(f"{path}-only" for path in _PATHS), "apply-all"],
)
def test_censal_operation_exact_apply_matrix_detaches_resumes_and_cleans_up(
    tmp_path: Path,
    adopted_paths: frozenset[str],
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    with subject(tmp_path) as (profile_id, objects, session):
        durable_root = tmp_path / "operations"
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_before = ProfileRecordStore(session=session).history()
        executor = CensalOperationExecutor(
            certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
            browser_session_factory=default_browser_session_factory,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            censal_fetch_port=build_censal_fetch_port(),
            provider_preflight=lambda _profile_id, _operation: None,
            acquire=acquisition,
        )
        owner = censal_supervisor(
            root=durable_root,
            objects=objects,
            executor=executor,
            owner="1" * 64,
            token="2" * 64,
        )
        request = _request(profile_id, adopted_paths)

        async def run():
            operation_id = await owner.submit(request, operation_id="3" * 64)
            waiting = await start(owner, operation_id)
            assert waiting.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert waiting.effect is OperationEffect.NONE
            assert (
                ProfileRecordRepository.for_current_session(
                    profile_id,
                    profile_decode_context=_profile_decode_context_for_test,
                ).load(profile_id)
                == before
            )
            assert ProfileRecordStore(session=session).history() == history_before

            pending = waiting.pending_interaction
            assert pending is not None
            assert acquisition.calls == 1
            await owner.respond(_apply_response(operation_id, pending))
            stopped = await wait_for_phase(owner, operation_id, "censo.settlement")
            terminal = await _settle_when_stopped(
                owner,
                operation_id,
                OperationTerminalReceipt(
                    identity=stopped.identity,
                    revision=stopped.revision + 1,
                    condition=OperationTerminalCondition.SUCCEEDED,
                    effect=OperationEffect.UPDATED,
                    settled_at=NOW,
                    result_ref=operation_id,
                ),
            )
            assert terminal.terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert terminal.effect is OperationEffect.UPDATED
            assert terminal.cleanup_deadline is None

            leases = OperationLeaseFilesystemRepository(storage_root=durable_root)
            observed = await leases.inspect(
                operation_conflict_scope_reference(
                    definition_id=_test_censal_operation_definition_id(),
                    subject_ref=profile_id,
                ),
                operation_id,
                observed_at=NOW,
            )
            assert observed.current is None

        asyncio.run(run())
        after = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        values = record_to_path_values(after)
        assert after.record_revision == before.record_revision + 1
        assert {path: values[path] for path in adopted_paths} == {path: _VALUES[path] for path in adopted_paths}
        for path in set(_PATHS) - adopted_paths:
            assert path not in values
        assert open_censo_divergences(after) == tuple(
            CensoDivergence(axis=path, artefact_value=_VALUES[path], source=CENSO_SOURCE_TAG)
            for path in _PATHS
            if path not in adopted_paths
        )
        history_after = ProfileRecordStore(session=session).history()
        assert len(history_after) == len(history_before) + 1
        assert history_after[-1].event_type is BucketEventType.CENSO_APPLIED
        expected_counts = {
            "adopted_count": str(len(adopted_paths)),
            "divergence_count": str(len(_PATHS) - len(adopted_paths)),
        }
        assert {key: history_after[-1].payload[key] for key in expected_counts} == expected_counts
        assert acquisition.calls == 1
        assert all(resource.closed for resource in acquisition.resources)


def test_censal_operation_reject_and_stale_paths_never_apply_reviewed_effects(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    with subject(tmp_path) as (profile_id, objects, session):
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_before = ProfileRecordStore(session=session).history()

        async def reject_run() -> None:
            supervisor = censal_supervisor(
                root=tmp_path / "reject",
                objects=objects,
                executor=CensalOperationExecutor(
                    certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    censal_fetch_port=build_censal_fetch_port(),
                    provider_preflight=lambda _profile_id, _operation: None,
                    acquire=acquisition,
                ),
                owner="6" * 64,
                token="7" * 64,
            )
            operation_id = await supervisor.submit(_request(profile_id, frozenset(_PATHS)), operation_id="8" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await supervisor.respond(
                OperationRejectResponse(
                    interaction_id=pending.request.interaction_id,
                    operation_id=operation_id,
                    revision=pending.request.revision,
                    response_token=RESPONSE_TOKEN,
                    continuation_digest=pending.request.continuation_digest,
                    reviewed_proposal_digest=pending.reviewed_proposal_digest,
                    actor_ref="operator:s33-conformance",
                    responded_at=NOW,
                )
            )
            stopped = await wait_for_phase(supervisor, operation_id, "censo.settlement")
            terminal = await _settle_when_stopped(
                supervisor,
                operation_id,
                OperationTerminalReceipt(
                    identity=stopped.identity,
                    revision=stopped.revision + 1,
                    condition=OperationTerminalCondition.SUCCEEDED,
                    effect=OperationEffect.NONE,
                    settled_at=NOW,
                    result_ref=operation_id,
                ),
            )
            assert terminal.effect is OperationEffect.NONE

        asyncio.run(reject_run())
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )
        assert ProfileRecordStore(session=session).history() == history_before

        def competing_commit(operand) -> None:
            apply_cotejo(
                None,
                adopted=(),
                divergences=(),
                profile_decode_context=_profile_decode_context_for_test,
                authority=operation,
            )
            apply_cotejo(
                None,
                reviewed_proposal=operand,
                profile_decode_context=_profile_decode_context_for_test,
                authority=operation,
            )

        async def stale_run() -> None:
            supervisor = censal_supervisor(
                root=tmp_path / "stale",
                objects=objects,
                executor=CensalOperationExecutor(
                    certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    censal_fetch_port=build_censal_fetch_port(),
                    provider_preflight=lambda _profile_id, _operation: None,
                    acquire=acquisition,
                    apply=competing_commit,
                ),
                owner="9" * 64,
                token="a" * 64,
            )
            operation_id = await supervisor.submit(_request(profile_id, frozenset(_PATHS)), operation_id="b" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await supervisor.respond(_apply_response(operation_id, pending))
            terminal = await supervisor.await_terminal(operation_id)
            # The competing commit moved the reviewed revision on: a refusal naming it, not a failure.
            assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
            assert terminal.terminal_receipt is not None
            assert terminal.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
            assert terminal.effect is OperationEffect.NONE

        asyncio.run(stale_run())
        after = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert after.record_revision == before.record_revision + 1
        assert not any(path in {fact.path for fact in after.facts} for path in _PATHS)
        assert len(ProfileRecordStore(session=session).history()) == len(history_before) + 1
        assert all(resource.closed for resource in acquisition.resources)


def test_a_profile_edited_during_review_refuses_the_apply_naming_the_current_revision(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _profile_create_context_for_test, decode_context = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    with subject(tmp_path) as (profile_id, objects, session):
        records = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode_context)
        supervisor = censal_supervisor(
            root=tmp_path / "operations",
            objects=objects,
            executor=CensalOperationExecutor(
                certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                browser_session_factory=default_browser_session_factory,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                censal_fetch_port=build_censal_fetch_port(),
                provider_preflight=lambda _profile_id, _operation: None,
                acquire=acquisition,
            ),
            owner="c" * 64,
            token="d" * 64,
        )

        async def run():
            operation_id = await supervisor.submit(_request(profile_id, frozenset(_PATHS)), operation_id="e" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            # Another edit lands while the operator is still reading the proposal.
            apply_cotejo(None, adopted=(), divergences=(), profile_decode_context=decode_context, authority=operation)
            await supervisor.respond(_apply_response(operation_id, pending))
            return await supervisor.await_terminal(operation_id)

        terminal = asyncio.run(run())
        moved = records.load(profile_id)
        moved_history = ProfileRecordStore(session=session).history()

        assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
        assert terminal.terminal_receipt is not None
        assert terminal.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
        assert terminal.effect is OperationEffect.NONE
        # The reviewed values were never applied over the edit that moved the profile on.
        assert not any(path in {fact.path for fact in moved.facts} for path in _PATHS)
        assert moved_history[-1].event_type is BucketEventType.CENSO_APPLIED
        assert moved_history[-1].payload["adopted_count"] == "0"


def test_a_landed_apply_that_breaks_the_revision_invariant_is_never_served_as_nothing_saved(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The post-commit revision invariant settles as an ambiguous failure, never the stale-revision refusal.

    The cotejo write has already landed when the invariant trips, so answering
    "nothing was saved, repeat the change" would invite applying it twice.
    """
    _profile_create_context_for_test, decode_context = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()

    def commit_then_break_invariant(operand: CensalReviewedOperand) -> None:
        apply_cotejo(None, reviewed_proposal=operand, profile_decode_context=decode_context, authority=operation)
        # The error cotejo apply raises when its committed revision did not advance by exactly one.
        raise CotejoRevisionNotAdvancedError(expected_revision=2, published_revision=3)

    with subject(tmp_path) as (profile_id, objects, _session):
        records = ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=decode_context)
        before = records.load(profile_id)
        supervisor = censal_supervisor(
            root=tmp_path / "operations",
            objects=objects,
            executor=CensalOperationExecutor(
                certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                browser_session_factory=default_browser_session_factory,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                censal_fetch_port=build_censal_fetch_port(),
                provider_preflight=lambda _profile_id, _operation: None,
                acquire=acquisition,
                apply=commit_then_break_invariant,
            ),
            owner="f" * 64,
            token="0" * 64,
        )

        async def run():
            operation_id = await supervisor.submit(_request(profile_id, frozenset(_PATHS)), operation_id="4" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await supervisor.respond(_apply_response(operation_id, pending))
            return await supervisor.await_terminal(operation_id)

        terminal = asyncio.run(run())

        assert terminal.terminal_condition is OperationTerminalCondition.FAILED
        assert terminal.terminal_receipt is not None
        assert terminal.terminal_receipt.refusal_ref is None
        assert terminal.terminal_receipt.failure_error_code == "INTEGRITY_PROFILE_COTEJO_REVISION_NOT_ADVANCED"
        assert terminal.effect is OperationEffect.UNKNOWN
        assert records.load(profile_id).record_revision == before.record_revision + 1


def test_censal_operation_detach_takeover_reuses_operand_and_releases_each_owner(tmp_path: Path) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    with subject(tmp_path) as (profile_id, objects, session):
        durable_root = tmp_path / "restart"
        history_before = ProfileRecordStore(session=session).history()
        executor = CensalOperationExecutor(
            certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
            browser_session_factory=default_browser_session_factory,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            censal_fetch_port=build_censal_fetch_port(),
            provider_preflight=lambda _profile_id, _operation: None,
            acquire=acquisition,
        )
        owner = censal_supervisor(
            root=durable_root,
            objects=objects,
            executor=executor,
            owner="a" * 64,
            token="b" * 64,
        )

        async def run() -> None:
            operation_id = await owner.submit(_request(profile_id, frozenset(_PATHS)), operation_id="c" * 64)
            waiting = await start(owner, operation_id)
            assert waiting.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert waiting.effect is OperationEffect.NONE
            assert acquisition.calls == 1
            assert all(resource.closed for resource in acquisition.resources)
            assert await owner.detach(operation_id) == waiting

            replacement = censal_supervisor(
                root=durable_root,
                objects=objects,
                executor=executor,
                owner="d" * 64,
                token="e" * 64,
                now=NOW + timedelta(minutes=2),
            )
            recovered = await replacement.reconcile(operation_id)
            pending = recovered.pending_interaction
            assert recovered.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert pending is not None
            assert pending.request.revision == recovered.revision
            assert pending.request.revision > waiting.revision
            assert acquisition.calls == 1

            await replacement.respond(_apply_response(operation_id, pending))
            stopped = await wait_for_phase(replacement, operation_id, "censo.settlement")
            terminal = await _settle_when_stopped(
                replacement,
                operation_id,
                OperationTerminalReceipt(
                    identity=stopped.identity,
                    revision=stopped.revision + 1,
                    condition=OperationTerminalCondition.SUCCEEDED,
                    effect=OperationEffect.UPDATED,
                    settled_at=NOW + timedelta(minutes=2),
                    result_ref=operation_id,
                ),
            )
            assert terminal.terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert terminal.cleanup_deadline is None
            observed = await OperationLeaseFilesystemRepository(storage_root=durable_root).inspect(
                operation_conflict_scope_reference(
                    definition_id=_test_censal_operation_definition_id(),
                    subject_ref=profile_id,
                ),
                operation_id,
                observed_at=NOW + timedelta(minutes=2),
            )
            assert observed.current is None

        asyncio.run(run())
        after = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        values = record_to_path_values(after)
        assert {path: values[path] for path in _PATHS} == _VALUES
        history_after = ProfileRecordStore(session=session).history()
        assert len(history_after) == len(history_before) + 1
        assert history_after[-1].event_type is BucketEventType.CENSO_APPLIED
        assert history_after[-1].payload["adopted_count"] == str(len(_PATHS))
        assert history_after[-1].payload["divergence_count"] == "0"
        assert acquisition.calls == 1
        assert all(resource.closed for resource in acquisition.resources)


def test_censal_operation_cancellation_before_irreversible_entry_cleans_up_without_effect(tmp_path: Path) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisition = _LocalHttpCensalAcquisition()
    boundary = _PreEntryBoundary()
    with subject(tmp_path) as (profile_id, objects, session):
        durable_root = tmp_path / "cancel"
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_before = ProfileRecordStore(session=session).history()
        supervisor = censal_supervisor(
            root=durable_root,
            objects=objects,
            executor=CensalOperationExecutor(
                certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                browser_session_factory=default_browser_session_factory,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                censal_fetch_port=build_censal_fetch_port(),
                provider_preflight=lambda _profile_id, _operation: None,
                acquire=acquisition,
                before_irreversible_section=boundary,
            ),
            owner="c" * 64,
            token="d" * 64,
        )

        async def run() -> None:
            operation_id = await supervisor.submit(_request(profile_id, frozenset(_PATHS)), operation_id="e" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await supervisor.respond(_apply_response(operation_id, pending))
            await boundary.reached.wait()
            requested = await supervisor.request_cancel(operation_id)
            assert requested.effect is OperationEffect.NONE
            boundary.release.set()
            deadline = asyncio.get_running_loop().time() + 30
            while True:
                stopped = await supervisor.inspect(operation_id)
                if stopped.cancellation_acknowledged_at is not None:
                    break
                if asyncio.get_running_loop().time() > deadline:
                    raise AssertionError("censal cancellation was not acknowledged")
                await asyncio.sleep(0.01)
            terminal = await _settle_when_stopped(
                supervisor,
                operation_id,
                OperationTerminalReceipt(
                    identity=stopped.identity,
                    revision=stopped.revision + 1,
                    condition=OperationTerminalCondition.CANCELLED,
                    effect=OperationEffect.NONE,
                    settled_at=NOW,
                ),
            )
            assert terminal.effect is OperationEffect.NONE
            leases = OperationLeaseFilesystemRepository(storage_root=durable_root)
            observed = await leases.inspect(
                operation_conflict_scope_reference(
                    definition_id=_test_censal_operation_definition_id(),
                    subject_ref=profile_id,
                ),
                operation_id,
                observed_at=NOW,
            )
            assert observed.current is None

        asyncio.run(run())
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )
        assert ProfileRecordStore(session=session).history() == history_before
        assert all(resource.closed for resource in acquisition.resources)
