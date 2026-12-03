"""Line-mode projection for an exact censal-review decision."""

from __future__ import annotations

import typer

from ....application.user_profile.censal_operation import CensalReviewProjectionV1
from ....core.click_context import json_output_requested
from ....core.i18n.render import tr
from ..common import emit_progress_line


def confirm_censal_review(projection: CensalReviewProjectionV1) -> bool:
    """Render the reviewed facts in the CLI and require explicit approval.

    In JSON mode stdout carries the result envelope alone, so the review and the
    prompt go to stderr.
    """
    err = json_output_requested()
    for field in projection.fields:
        emit_progress_line(f"{field.path}: {field.observed_value or '—'} [{field.intent.value}]", err=err)
    return typer.confirm(tr("flows.manager.censal_review.apply"), default=False, err=err)


__all__ = ["confirm_censal_review"]
