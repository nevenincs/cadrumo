"""The door judges a bearer by its form alone; a key in the URL or a malformed key never reaches the runtime."""

from __future__ import annotations

from typing import Any

import pytest

from cadrumo.adapters.persistence.storage.custody.api_key_form import mint_api_key

from ..http_door import presented_key

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def _scope(*headers: tuple[bytes, bytes], query: bytes = b"", path: str = "/mcp") -> dict[str, Any]:
    return {"type": "http", "method": "POST", "path": path, "query_string": query, "headers": list(headers)}


def _key() -> tuple[Any, bytes]:
    key_id, key = mint_api_key()
    return key_id, key.get_secret_value()


def test_a_bearer_of_the_current_form_names_its_key_and_carries_the_whole_key() -> None:
    key_id, key = _key()
    assert presented_key(_scope((b"authorization", b"Bearer " + key))) == (key_id, bytearray(key))
    assert presented_key(_scope((b"authorization", b"bearer " + key))) == (key_id, bytearray(key))


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"Bearer",
        b"Bearer ",
        b"Basic dXNlcjpwYXNz",
        b"Bearer cadrumo-api-v1.00000000-0000-4000-8000-000000000000.AAAA",
        b"Bearer not-a-key",
    ],
)
def test_a_malformed_bearer_is_refused_by_form(value: bytes) -> None:
    assert presented_key(_scope((b"authorization", value))) is None


def test_no_bearer_and_two_bearers_are_refused() -> None:
    _, key = _key()
    assert presented_key(_scope()) is None
    header = (b"authorization", b"Bearer " + key)
    assert presented_key(_scope(header, header)) is None


def test_a_key_in_the_url_is_refused_even_with_a_valid_bearer() -> None:
    _, key = _key()
    header = (b"authorization", b"Bearer " + key)
    assert presented_key(_scope(header, query=b"key=" + key)) is None
    assert presented_key(_scope(header, path="/mcp/" + key.decode("ascii"))) is None
