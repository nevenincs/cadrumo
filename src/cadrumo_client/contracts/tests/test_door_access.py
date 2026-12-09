"""The desktop's door frames, its switch record and the descriptor's attribution cross the wire whole."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo.core.hashing import canonical_json_bytes, sha256_hex
from cadrumo_client.contracts.profile_access import Reply, Request
from cadrumo_client.contracts.service_access import (
    ApplicationAttach,
    ApplicationAttached,
    DoorBind,
    DoorConnect,
    DoorConnected,
    DoorRegistered,
    DoorRegistration,
    DoorSwitch,
    DoorTicketIssued,
    DoorTicketRequest,
    InstalledServiceDescriptor,
    KeyVerification,
    KeyVerified,
    PeerClass,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DIGEST = "a" * 64


def _ids() -> dict[str, str]:
    return {"request_id": str(uuid4()), "runtime_boot_id": str(uuid4()), "connection_id": str(uuid4())}


_ISSUED_AT = datetime.now(UTC).replace(microsecond=0)


def _instant(offset: timedelta, *, zone: str = "Z") -> str:
    """An instant ``offset`` after issue as the frame writer states it: whole seconds, in UTC unless ``zone`` is empty."""
    return (_ISSUED_AT + offset).strftime(f"%Y-%m-%dT%H:%M:%S{zone}")


def _request(document: dict[str, Any]) -> dict[str, Any]:
    return {"request_id": str(uuid4()), **document}


def _sent(document: BaseModel) -> bytes:
    """Serialize one document as the frame writer does: its JSON dump in canonical form."""
    return canonical_json_bytes(document.model_dump(mode="json"))


def _wire[Model: BaseModel](document: BaseModel, model: type[Model]) -> Model:
    """Serialize one document and read it back through its strict model."""
    return model.model_validate_json(_sent(document))


_REQUESTS: tuple[tuple[type[BaseModel], dict[str, Any]], ...] = (
    (ApplicationAttach, _request({"action": "application_attach"})),
    (DoorRegistration, _request({"action": "door_registration", "process_id": 4242, "process_born": 133_900_000})),
    (DoorConnect, _request({"action": "door_connect", "credential": "registration"})),
    (DoorConnect, _request({"action": "door_connect", "credential": "ticket"})),
    (DoorTicketRequest, _request({"action": "door_ticket"})),
    (KeyVerification, _request({"action": "key_verification", "key_id": str(uuid4())})),
    (KeyVerification, _request({"action": "key_verification", "key_id": str(uuid4()), "session_id": str(uuid4())})),
)

_REPLIES: tuple[tuple[type[BaseModel], dict[str, Any]], ...] = (
    (ApplicationAttached, {"kind": "application_attached", **_ids()}),
    (DoorRegistered, {"kind": "door_registered", **_ids(), "registration_id": str(uuid4())}),
    (DoorConnected, {"kind": "door_connected", **_ids(), "peer_class": "door", "control": True}),
    (DoorConnected, {"kind": "door_connected", **_ids(), "peer_class": "door", "control": False}),
    (
        DoorTicketIssued,
        {
            "kind": "door_ticket_issued",
            **_ids(),
            "ticket_id": str(uuid4()),
            "expires_at": _instant(timedelta(seconds=30)),
        },
    ),
    (
        KeyVerified,
        {
            "kind": "key_verified",
            **_ids(),
            "profile_id": str(uuid4()),
            "session_id": str(uuid4()),
            "key_expires_at": _instant(timedelta(days=182)),
        },
    ),
    (
        KeyVerified,
        {
            "kind": "key_verified",
            **_ids(),
            "profile_id": str(uuid4()),
            "session_id": str(uuid4()),
            "key_expires_at": None,
        },
    ),
)


@pytest.mark.parametrize(("model", "document"), _REQUESTS, ids=lambda item: getattr(item, "__name__", ""))
def test_each_door_request_is_a_member_of_the_request_door_and_round_trips(
    model: type[BaseModel], document: dict[str, Any]
) -> None:
    parsed = Request.model_validate_json(json.dumps(document)).root
    assert type(parsed) is model
    assert _wire(parsed, Request).root == parsed
    sent = json.loads(_sent(parsed))
    assert {name: value for name, value in sent.items() if value is not None} == document


@pytest.mark.parametrize(("model", "document"), _REPLIES, ids=lambda item: getattr(item, "__name__", ""))
def test_each_door_reply_is_a_member_of_the_reply_union_and_round_trips(
    model: type[BaseModel], document: dict[str, Any]
) -> None:
    parsed = Reply.model_validate_json(json.dumps(document)).root
    assert type(parsed) is model
    assert _wire(parsed, Reply).root == parsed
    assert json.loads(_sent(parsed)) == document


_MALFORMED_REQUESTS: tuple[dict[str, Any], ...] = (
    _request({"action": "application_attach", "profile_id": str(uuid4())}),
    _request({"action": "door_registration", "process_id": 0, "process_born": 1}),
    _request({"action": "door_registration", "process_id": 1, "process_born": -1}),
    _request({"action": "door_registration", "process_id": 1}),
    _request({"action": "door_registration", "process_id": "1", "process_born": 1}),
    _request({"action": "door_registration", "process_id": 1, "process_born": 1, "secret": "AAAA"}),
    _request({"action": "door_connect", "credential": "password"}),
    _request({"action": "door_connect"}),
    _request({"action": "door_ticket", "count": 2}),
    _request({"action": "key_verification"}),
    _request({"action": "key_verification", "key_id": "not-a-key-id"}),
    _request({"action": "key_verification", "key_id": str(uuid4()), "profile_id": str(uuid4())}),
    _request({"action": "key_verification", "key_id": str(uuid4()), "secret": "cadrumo-api-v2.x.y"}),
)


@pytest.mark.parametrize("document", _MALFORMED_REQUESTS)
def test_a_malformed_door_request_is_refused(document: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Request.model_validate_json(canonical_json_bytes(document))


def _key_verified(**members: Any) -> dict[str, Any]:
    return {"kind": "key_verified", **_ids(), "profile_id": str(uuid4()), "session_id": str(uuid4()), **members}


@pytest.mark.parametrize(
    "document",
    [
        _key_verified(),
        _key_verified(expires_at=_instant(timedelta(minutes=5))),
        _key_verified(key_expires_at=None, expires_at=_instant(timedelta(minutes=5))),
        _key_verified(key_expires_at=_instant(timedelta(days=182), zone="")),
    ],
    ids=["no-key-expiry-stated", "session-lease", "lease-beside-key-expiry", "naive-instant"],
)
def test_a_key_verified_reply_states_only_the_keys_expiry(document: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Reply.model_validate_json(canonical_json_bytes(document))


@pytest.mark.parametrize("peer_class", ["service", "desktop", "human", ""])
def test_a_door_connection_reports_only_the_door_class(peer_class: str) -> None:
    document = {"kind": "door_connected", **_ids(), "peer_class": peer_class, "control": True}
    with pytest.raises(ValidationError):
        Reply.model_validate_json(canonical_json_bytes(document))


def test_the_peer_classes_are_a_closed_set() -> None:
    """The policy table decides on exactly these classes; a new one needs its own rows."""
    assert [member.value for member in PeerClass] == [
        "door",
        "desktop_application",
        "service",
        "service_tree",
        "local_client",
    ]


def _switch(**members: Any) -> dict[str, Any]:
    return {"port": 23745, "revision": 0, **members}


def test_a_switch_record_starts_off_and_reaches_all_interfaces() -> None:
    record = DoorSwitch.model_validate_json(json.dumps(_switch()))
    assert record.on is False
    assert record.bind is DoorBind.ALL_INTERFACES
    assert record.address is None


@pytest.mark.parametrize(
    "document",
    [
        _switch(on=True, bind="all_interfaces", revision=3),
        _switch(on=True, bind="this_computer_only"),
        _switch(on=True, bind="one_address", address="192.168.1.20"),
        _switch(on=False, bind="one_address", address="fe80::1"),
        _switch(port=1024),
        _switch(port=65535),
    ],
)
def test_a_switch_record_round_trips(document: dict[str, Any]) -> None:
    record = DoorSwitch.model_validate_json(json.dumps(document))
    assert _wire(record, DoorSwitch) == record


@pytest.mark.parametrize(
    "document",
    [
        _switch(port=1023),
        _switch(port=65536),
        _switch(port=0),
        _switch(revision=-1),
        _switch(bind="one_address"),
        _switch(bind="all_interfaces", address="10.0.0.1"),
        _switch(bind="this_computer_only", address="127.0.0.1"),
        _switch(bind="one_address", address="router.local"),
        _switch(bind="one_address", address="010.0.0.1"),
        _switch(bind="one_address", address="FE80::1"),
        _switch(bind="loopback"),
        _switch(on="yes"),
        {"revision": 0},
        _switch(key_id=str(uuid4())),
    ],
)
def test_a_malformed_switch_record_is_refused(document: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DoorSwitch.model_validate_json(json.dumps(document))


def _descriptor(**members: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "service_id": "cadrumo-agent-service",
        "launch_image": "bin/cadrumo-agent-service",
        "launch_module": "cadrumo_agent_service.main",
        "image_digest": _DIGEST,
        "record_capabilities": [],
        "operation_scope": {
            "operations": [],
            "actions": [],
            "disclosures": [],
            "periods": None,
            "allow_period_independent": False,
            "allow_delegation": False,
        },
        "allow_descendants": True,
        **members,
    }
    document["descriptor_digest"] = sha256_hex(canonical_json_bytes(document))
    return document


def test_a_descriptor_that_names_no_console_helper_reads_as_before() -> None:
    document = _descriptor()
    descriptor = InstalledServiceDescriptor.model_validate_json(json.dumps(document))
    assert descriptor.console_helper is None


def test_a_descriptor_names_the_console_helper_by_package_path_and_digest() -> None:
    helper = {"package_path": "bin/cadrumo-console-helper", "image_digest": "b" * 64}
    descriptor = InstalledServiceDescriptor.model_validate_json(json.dumps(_descriptor(console_helper=helper)))
    assert descriptor.console_helper is not None
    assert descriptor.console_helper.package_path == helper["package_path"]
    assert _wire(descriptor, InstalledServiceDescriptor) == descriptor


@pytest.mark.parametrize(
    "helper",
    [
        {"package_path": "", "image_digest": _DIGEST},
        {"package_path": "bin/helper"},
        {"package_path": "bin/helper", "image_digest": "not-a-digest"},
        {"package_path": "bin/helper", "image_digest": _DIGEST, "admits": True},
    ],
)
def test_a_malformed_console_helper_attribution_is_refused(helper: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        InstalledServiceDescriptor.model_validate_json(json.dumps(_descriptor(console_helper=helper)))
