"""Tests for the storage layer's classification of a failed diagnostics read."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from ..diagnostic_failures import store_closed_to_process, stored_record_corrupt
from ..errors import ClassificationError, KeyringUnavailableError, SecureObjectUnreadableError, SessionExpiredError
from ..master_key.active_session import NoActiveBucketSessionError
from ..runtime_readiness import StorageRuntimeReadinessCode, runtime_not_ready_error

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


class _Shape(BaseModel):
    value: int


def _validation_error() -> ValidationError:
    try:
        _Shape.model_validate_json("{not json")
    except ValidationError as error:
        return error
    raise AssertionError("malformed JSON validated")


def _wrapped(error: BaseException) -> RuntimeError:
    try:
        raise RuntimeError("probe failed") from error
    except RuntimeError as wrapper:
        return wrapper


@pytest.mark.parametrize(
    "code",
    [
        StorageRuntimeReadinessCode.NO_ACTIVE_SESSION,
        StorageRuntimeReadinessCode.SESSION_SEALED,
        StorageRuntimeReadinessCode.SESSION_EXPIRED,
    ],
)
def test_a_runtime_not_ready_for_the_profile_session_is_a_closed_store(code: StorageRuntimeReadinessCode) -> None:
    """The refusal a sessionless runtime raises is an access state, not a fault."""
    error = runtime_not_ready_error(code)
    assert store_closed_to_process(error) is True
    assert store_closed_to_process(_wrapped(error)) is True
    assert stored_record_corrupt(error) is False


@pytest.mark.parametrize("error", [NoActiveBucketSessionError(), SessionExpiredError("lapsed")])
def test_a_missing_or_lapsed_session_is_a_closed_store(error: BaseException) -> None:
    assert store_closed_to_process(error) is True
    assert stored_record_corrupt(error) is False


def test_a_route_mismatch_is_neither_closed_nor_corrupt() -> None:
    """A route that serves another bucket is a fault, but the record was not read."""
    error = runtime_not_ready_error(StorageRuntimeReadinessCode.ROUTE_BUCKET_MISMATCH)
    assert store_closed_to_process(error) is False
    assert stored_record_corrupt(error) is False


@pytest.mark.parametrize(
    "error",
    [_validation_error(), ClassificationError("wrong class"), SecureObjectUnreadableError("cadrumo.workflow", 1)],
)
def test_a_record_read_and_undecodable_is_corrupt(error: BaseException) -> None:
    assert stored_record_corrupt(error) is True
    assert stored_record_corrupt(_wrapped(error)) is True
    assert store_closed_to_process(error) is False


@pytest.mark.parametrize("error", [KeyringUnavailableError("no keychain"), OSError("disk"), RuntimeError("other")])
def test_other_failures_are_neither_closed_nor_corrupt(error: BaseException) -> None:
    assert store_closed_to_process(error) is False
    assert stored_record_corrupt(error) is False


def test_a_closed_store_in_the_chain_is_never_corrupt() -> None:
    """When nothing was read, a decode error further down the chain does not make the store corrupt."""
    try:
        try:
            raise _validation_error()
        except ValidationError:
            raise NoActiveBucketSessionError() from None
    except NoActiveBucketSessionError as error:
        mixed = error
    mixed.__context__ = _validation_error()
    assert store_closed_to_process(mixed) is True
    assert stored_record_corrupt(mixed) is False
