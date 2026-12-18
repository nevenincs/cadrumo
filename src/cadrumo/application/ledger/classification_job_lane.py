"""The lane every ledger classification job operation binds a job to and checks before a read.

A job is bound to the lane the agent read with when it was enqueued. Before a
run reads anything, the agent's lane must still be the job's lane. Otherwise
the run refuses with the typed cause; it never reads on another lane.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...domain.transactions.classification_job import ClassificationJobLane
from .classification_job_errors import ClassificationJobLaneChangedError

if TYPE_CHECKING:
    from cadrumo_client.contracts.model_runs import ModelRunLane

__all__ = ["classification_job_lane", "lane_changed", "reads_with"]


def classification_job_lane(lane: ModelRunLane) -> ClassificationJobLane:
    """Return the job lane the agent's resolved ``lane`` names."""
    return ClassificationJobLane(
        provider_id=lane.provider_id,
        transport=lane.transport,
        model=lane.model,
        reads_off_host=lane.reads_off_host,
    )


def reads_with(job_lane: ClassificationJobLane, lane: ModelRunLane) -> bool:
    """Whether the agent's resolved ``lane`` is the lane the job is bound to."""
    return (job_lane.provider_id, job_lane.transport, job_lane.model, job_lane.reads_off_host) == (
        lane.provider_id,
        lane.transport,
        lane.model,
        lane.reads_off_host,
    )


def lane_changed(lane: ModelRunLane) -> ClassificationJobLaneChangedError:
    """The refusal naming the lane the agent reads with now."""
    return ClassificationJobLaneChangedError(
        provider_id=lane.provider_id, transport=lane.transport, model=lane.model, reads_off_host=lane.reads_off_host
    )
