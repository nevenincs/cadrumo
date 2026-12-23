"""Every worker request class is assigned to exactly one execution channel by the shared predicate."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import BaseModel

from cadrumo.application.operations.frontend_requests import (
    OperationCancellationRequestV1,
    OperationDetachRequestV1,
    OperationResponseApplyRequestV1,
    OperationResponseControlRequestV1,
    OperationResponseRejectRequestV1,
)
from cadrumo_client.contracts.extension_records import ProfileWorkerExtensionRecordRequest
from cadrumo_runtime.contracts.profile_worker import (
    ProfileWorkerContractRequest,
    ProfileWorkerControlRequest,
    ProfileWorkerHumanBindingRequest,
    ProfileWorkerHumanReceiptRequest,
    ProfileWorkerLeaseRequest,
    ProfileWorkerLeaseTransferRequest,
    ProfileWorkerManageRequest,
    ProfileWorkerObserveRequest,
    ProfileWorkerOperationRequest,
    ProfileWorkerProjectDocumentRequest,
    ProfileWorkerProjectPageRequest,
    ProfileWorkerProjectRequest,
    ProfileWorkerRequest,
    ProfileWorkerResumeRequest,
    ProfileWorkerRetireRequest,
    ProfileWorkerSecretRequest,
    ProfileWorkerSettlementRequest,
    ProfileWorkerSubmissionAbortRequest,
    ProfileWorkerSubmissionBeginRequest,
    ProfileWorkerSubmissionChunkRequest,
    ProfileWorkerSubmissionFinishRequest,
    ProfileWorkerSubmitRequest,
)
from cadrumo_runtime.contracts.profile_worker_channels import is_read, takes_read_channel

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

# Stated independently of the predicate: what each request class does to the profile.
_READ_CHANNEL: dict[type[BaseModel], bool] = {
    ProfileWorkerLeaseRequest: False,
    ProfileWorkerLeaseTransferRequest: False,
    ProfileWorkerRetireRequest: False,
    ProfileWorkerSettlementRequest: False,
    ProfileWorkerControlRequest: False,
    ProfileWorkerHumanBindingRequest: False,
    ProfileWorkerHumanReceiptRequest: False,
    ProfileWorkerContractRequest: True,
    ProfileWorkerSubmitRequest: False,
    ProfileWorkerSubmissionBeginRequest: False,
    ProfileWorkerSubmissionChunkRequest: False,
    ProfileWorkerSubmissionFinishRequest: False,
    ProfileWorkerSubmissionAbortRequest: False,
    ProfileWorkerOperationRequest: False,
    ProfileWorkerSecretRequest: False,
    ProfileWorkerResumeRequest: False,
    ProfileWorkerProjectRequest: True,
    ProfileWorkerProjectPageRequest: True,
    ProfileWorkerProjectDocumentRequest: True,
    ProfileWorkerObserveRequest: True,
    ProfileWorkerExtensionRecordRequest: False,
}
_MANAGEMENT_READS: dict[type[BaseModel], bool] = {
    OperationResponseControlRequestV1: True,
    OperationResponseApplyRequestV1: False,
    OperationResponseRejectRequestV1: False,
    OperationCancellationRequestV1: False,
    OperationDetachRequestV1: False,
}


def test_every_request_class_of_the_worker_contract_is_classified() -> None:
    """A request class added to the contract must be assigned a channel here before it can pass."""
    members = set(get_args(ProfileWorkerRequest.model_fields["root"].annotation))

    assert members == {*_READ_CHANNEL, ProfileWorkerManageRequest}


@pytest.mark.parametrize("request_class", sorted(_READ_CHANNEL, key=lambda kind: kind.__name__))
def test_each_request_class_takes_its_one_channel(request_class: type[BaseModel]) -> None:
    request = request_class.model_construct()

    assert takes_read_channel(request) is _READ_CHANNEL[request_class]
    # A contract description is served beside the reads but is not answered as a read.
    assert is_read(request) is (_READ_CHANNEL[request_class] and request_class is not ProfileWorkerContractRequest)


@pytest.mark.parametrize("management_class", sorted(_MANAGEMENT_READS, key=lambda kind: kind.__name__))
def test_only_a_review_inspection_is_managed_on_the_read_channel(management_class: type[BaseModel]) -> None:
    request = ProfileWorkerManageRequest.model_construct(management=management_class.model_construct())

    assert takes_read_channel(request) is _MANAGEMENT_READS[management_class]
    assert is_read(request) is _MANAGEMENT_READS[management_class]


def test_a_value_that_is_no_worker_request_takes_the_operation_channel() -> None:
    assert not takes_read_channel(
        ProfileWorkerRequest.model_construct(root=ProfileWorkerObserveRequest.model_construct())
    )
    assert not takes_read_channel(object())
