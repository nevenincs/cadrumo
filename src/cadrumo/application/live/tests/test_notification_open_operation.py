"""Opening a message: the acceptance is stored first, the control is pressed once, and doubt stays doubt."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from ....core.external_constants import OutputLanguage
from ....core.hashing import sha256_hex
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.person_act_declaration import OperationPersonAct
from .. import notification_open_operation as module
from ..errors import LiveApplicationInputError
from ..notification_open_operation import (
    NOTIFICATION_OPEN_DEFINITION_ID,
    NotificationOpenOperationReport,
    NotificationOpenRequest,
    build_notification_open_definition,
    build_notification_open_registration,
)
from ..notification_openings import (
    ACCESS_NOTICE_VERSION,
    NotificationNotice,
    NotificationOpeningNotFoundError,
    NotificationOpeningOutcome,
    NotificationOpeningPorts,
    NotificationOpeningRecord,
    access_notice_text,
)
from ..notification_ports import RemoteNotification

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("11111111-1111-4111-8111-111111111111")
_MESSAGE = "2699000000001"
_LISTED_AT = datetime.combine(date(filing_year_envelope().horizon, 4, 20), time(12), tzinfo=UTC)
_NOW = _LISTED_AT + timedelta(hours=1)
_PDF = b"%PDF-1.4 synthetic message"
_UNKNOWN, _OPENED, _DIFFERENT = (
    NotificationOpeningOutcome.UNKNOWN,
    NotificationOpeningOutcome.OPENED,
    NotificationOpeningOutcome.PAGE_NOT_RECOGNISED,
)


class _Openings:
    """An in-memory store of acceptances that notes each write among the other events."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.records: dict[str, NotificationOpeningRecord] = {}

    def load(self, certificado_id: str) -> NotificationOpeningRecord:
        try:
            return self.records[certificado_id]
        except KeyError:
            raise NotificationOpeningNotFoundError(
                translated_message="application.live.notifications.errors.opening_not_found"
            ) from None

    def save(self, record: NotificationOpeningRecord) -> None:
        self.records[record.certificado_id] = record
        self.events.append(f"accepted:{record.last.outcome.value}")


class _Desk:
    """Everything the act touches, with one list of what happened in which order."""

    def __init__(self, *, press: Callable[[], object] | None, stores: bool = True) -> None:
        self.events: list[str] = []
        self.openings = _Openings(self.events)
        self.available = True
        self.held: tuple[object, ...] = ()
        self.row = RemoteNotification(
            certificado_id=_MESSAGE,
            tipo="Notificación",
            concepto="",
            titular_nif="X0000000Z",
            titular_nombre="TITULAR PRUEBA",
            destinatario_nif="X0000000Z",
            destinatario_nombre="TITULAR PRUEBA",
            fecha_emision=_LISTED_AT.date(),
            source_url="https://sede.example/notifications",
        )
        self._press = press
        self._stores = stores
        self.report: NotificationOpenOperationReport | None = None

    @asynccontextmanager
    async def open_page(self, session: object, row: RemoteNotification, *, settings: object) -> AsyncGenerator[object]:
        del session, settings
        self.events.append(f"page:{row.certificado_id}")
        yield None if self._press is None else self

    async def press(self) -> object:
        self.events.append("press")
        assert self._press is not None
        return self._press()

    def persist_served_document(self, *, bucket_id: str, row: RemoteNotification, document: object) -> object:
        assert (bucket_id, row.certificado_id) == (str(_PROFILE), _MESSAGE)
        if not self._stores:
            raise OSError("no space")
        self.events.append("pdf-stored")
        pdf = cast(Any, document).pdf_bytes
        return SimpleNamespace(record=SimpleNamespace(attachment_id=sha256_hex(pdf), byte_size=len(pdf)))

    def run(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        notice: NotificationNotice = NotificationNotice.ACCESS,
        notice_version: str = ACCESS_NOTICE_VERSION,
    ) -> Any:
        """Run the registered act and return its public result with the effect it settled on."""
        effects: list[OperationEffect] = []

        async def signed_in(**_kwargs: object) -> tuple[object, object]:
            self.events.append("signed-in")
            return object(), object()

        async def own_browser(*_args: object, **_kwargs: object) -> object:
            return SimpleNamespace(activate=nullcontext)

        listing = ((1, SimpleNamespace(rows=(self.row,), captured_at=_LISTED_AT)),)
        service = SimpleNamespace(page_snapshots=lambda **_kwargs: listing)

        monkeypatch.setattr(module, "require_active_bucket_id", lambda: str(_PROFILE))
        monkeypatch.setattr(module, "now", lambda: _NOW)
        monkeypatch.setattr(module, "active_verified_session", signed_in)
        monkeypatch.setattr(module, "own_provider_browser", own_browser)
        monkeypatch.setattr(module, "NotificationsService", lambda **_kwargs: service)

        async def phase(_code: str) -> None: ...

        async def effect(value: OperationEffect) -> None:
            effects.append(value)

        async def put(report: NotificationOpenOperationReport, *, written_at: datetime) -> str:
            del written_at
            self.report = report
            return "result-ref"

        identity = OperationIdentity(
            operation_id="b" * 64,
            definition_id=NOTIFICATION_OPEN_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        )
        context = SimpleNamespace(
            identity=identity,
            authority_operation=object(),
            events=SimpleNamespace(phase=phase, effect=effect),
            cancellation=SimpleNamespace(irreversible_section=lambda: _section()),
            operands=SimpleNamespace(put=put),
        )
        composition = SimpleNamespace(
            notifications_ports=SimpleNamespace(documents=SimpleNamespace(list_documents=lambda **_kwargs: self.held)),
            certificate_secret_backend_factory=object(),
            browser_session_factory=object(),
            operator_scope_ports=object(),
        )
        definition = build_notification_open_definition(
            lambda *, operation: cast(Any, composition),
            lambda: cast(Any, self),
            lambda: NotificationOpeningPorts(
                repository_factory=lambda _bucket: cast(Any, self.openings), pages=cast(Any, self)
            ),
            lambda: cast(Any, object()),
            lambda _profile, _operation: None,
        )
        request = OperationRequest[BaseModel](
            definition_id=NOTIFICATION_OPEN_DEFINITION_ID,
            subject_ref=identity.subject_ref,
            payload=NotificationOpenRequest(
                profile_id=_PROFILE,
                certificado_id=_MESSAGE,
                notice=notice,
                notice_version=notice_version,
                language=OutputLanguage.ES,
                accepted=True,
            ),
        )
        asyncio.run(definition.executor_factory.create().execute(request, cast(Any, context)))
        projector = build_notification_open_registration(definition).result_projector
        assert projector is not None and self.report is not None
        receipt = OperationTerminalReceipt(
            identity=identity,
            revision=0,
            condition=OperationTerminalCondition.SUCCEEDED,
            effect=effects[-1],
            settled_at=_NOW,
            result_ref="result-ref",
        )
        return projector(self.report, receipt), effects[-1]


@asynccontextmanager
async def _section() -> AsyncGenerator[None]:
    yield


def _pdf() -> object:
    return SimpleNamespace(pdf_bytes=_PDF)


def _fails() -> object:
    raise RuntimeError("no answer")


def test_the_acceptance_is_stored_before_the_press_and_the_pdf_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = _Desk(press=_pdf)
    result, effect = desk.run(monkeypatch)

    assert desk.events == [
        "signed-in",
        f"page:{_MESSAGE}",
        "accepted:unknown",
        "press",
        "pdf-stored",
        "accepted:opened",
    ]
    assert (result.outcome, result.document_attachment_id, result.document_byte_size) == (
        _OPENED,
        sha256_hex(_PDF),
        len(_PDF),
    )
    assert effect is OperationEffect.UPDATED
    kept = desk.openings.records[_MESSAGE]
    assert (kept.bucket_id, len(kept.openings)) == (str(_PROFILE), 1)
    assert (kept.last.accepted_at, kept.last.notice_version, kept.last.language) == (
        _NOW,
        ACCESS_NOTICE_VERSION,
        OutputLanguage.ES,
    )
    assert kept.last.notice_text == access_notice_text(NotificationNotice.ACCESS, desk.row, OutputLanguage.ES)


@pytest.mark.parametrize(
    ("press", "pressed"), ((None, False), (lambda: None, True)), ids=("another page", "the control sent nothing")
)
def test_a_message_that_was_not_opened_can_be_accepted_again(
    press: Callable[[], object] | None, pressed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = _Desk(press=press)
    result, effect = desk.run(monkeypatch)

    assert (result.outcome, result.document_attachment_id, effect) == (_DIFFERENT, None, OperationEffect.UPDATED)
    assert ("press" in desk.events) is pressed
    assert "pdf-stored" not in desk.events

    desk.run(monkeypatch)
    assert [opening.outcome for opening in desk.openings.records[_MESSAGE].openings] == [_DIFFERENT, _DIFFERENT]


@pytest.mark.parametrize(("press", "stores"), ((_fails, True), (_pdf, False)), ids=("no answer", "pdf not stored"))
def test_doubt_is_kept_as_unknown_and_not_tried_again(
    press: Callable[[], object], stores: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = _Desk(press=press, stores=stores)
    result, effect = desk.run(monkeypatch)

    assert (result.outcome, result.document_attachment_id, effect) == (_UNKNOWN, None, OperationEffect.UNKNOWN)
    assert desk.openings.records[_MESSAGE].last.outcome is _UNKNOWN

    with pytest.raises(LiveApplicationInputError):
        desk.run(monkeypatch)
    assert desk.events.count("press") == 1


def test_a_message_read_at_the_aeat_is_refused_before_signing_in(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = _Desk(press=_pdf)
    desk.row = desk.row.model_copy(update={"leida": True})
    for notice in NotificationNotice:
        with pytest.raises(LiveApplicationInputError):
            desk.run(monkeypatch, notice=notice)
    assert desk.events == []


@pytest.mark.parametrize("changes", ({"fecha_notificacion": _LISTED_AT.date(), "leida": False}, {"tipo": ""}))
def test_a_message_that_does_not_wait_is_opened_only_under_the_notice_of_what_is_listed(
    changes: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = _Desk(press=_pdf)
    desk.row = desk.row.model_copy(update=changes)
    with pytest.raises(LiveApplicationInputError):
        desk.run(monkeypatch, notice=NotificationNotice.ACCESS)
    assert desk.events == []

    result, _effect = desk.run(monkeypatch, notice=NotificationNotice.LISTED)
    assert result.outcome is _OPENED
    kept = desk.openings.records[_MESSAGE].last.notice_text
    assert kept == access_notice_text(NotificationNotice.LISTED, desk.row, OutputLanguage.ES)


def test_a_waiting_message_is_not_opened_under_the_notice_that_names_no_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = _Desk(press=_pdf)
    with pytest.raises(LiveApplicationInputError):
        desk.run(monkeypatch, notice=NotificationNotice.LISTED)
    assert desk.events == []


def test_the_notice_of_a_listed_message_repeats_the_list_and_says_what_it_does_not_state() -> None:
    row = _Desk(press=None).row
    notified = row.model_copy(
        update={"fecha_notificacion": date(filing_year_envelope().horizon, 7, 21), "leida": False}
    )
    text = access_notice_text(NotificationNotice.LISTED, notified, OutputLanguage.ES).splitlines()
    assert text[:3] == [
        "Tipo en la lista de la AEAT: Notificación.",
        f"Fecha de notificación en la lista de la AEAT: 21-07-{filing_year_envelope().horizon}.",
        "Sin leer en la AEAT.",
    ]
    bare = access_notice_text(
        NotificationNotice.LISTED, row.model_copy(update={"tipo": " "}), OutputLanguage.ES
    ).splitlines()
    assert bare[:3] == [
        "Tipo en la lista de la AEAT: no lo indica la AEAT.",
        "Fecha de notificación en la lista de la AEAT: no lo indica la AEAT.",
        "La AEAT no indica si se ha leído.",
    ]


def test_nothing_starts_without_the_known_page_the_current_notice_or_a_missing_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown_page, old_notice, held = _Desk(press=_pdf), _Desk(press=_pdf), _Desk(press=_pdf)
    unknown_page.available = False
    held.held = (SimpleNamespace(certificado_id=_MESSAGE),)
    for desk, version in ((unknown_page, ACCESS_NOTICE_VERSION), (old_notice, "0"), (held, ACCESS_NOTICE_VERSION)):
        with pytest.raises(LiveApplicationInputError):
            desk.run(monkeypatch, notice_version=version)
        assert desk.events == []


def test_the_request_needs_the_acceptance_itself() -> None:
    fields = {"profile_id": _PROFILE, "certificado_id": _MESSAGE}
    fields |= {
        "notice": NotificationNotice.ACCESS,
        "notice_version": ACCESS_NOTICE_VERSION,
        "language": OutputLanguage.ES,
    }
    for refused in ({}, {"accepted": False}):
        with pytest.raises(ValidationError):
            NotificationOpenRequest.model_validate({**fields, **refused})


def test_the_act_is_declared_for_a_person_on_the_desktop() -> None:
    definition = build_notification_open_definition(*(cast(Any, object()) for _ in range(5)))
    assert definition.person_act is OperationPersonAct.DESKTOP_PERSONS


def test_the_notice_version_changes_with_its_words() -> None:
    """The stored version names these exact words: when this fails, raise the version and set the new digest."""
    row = _Desk(press=None).row
    words = "\n\n".join(
        access_notice_text(notice, row, language) for notice in NotificationNotice for language in OutputLanguage
    )
    assert (ACCESS_NOTICE_VERSION, sha256_hex(words.encode())) == (
        "2",
        "b83e788fb2585c5ec6d36a95fb6902756a9fb00647e69a68e7ad58b3f7229c39",
    )
