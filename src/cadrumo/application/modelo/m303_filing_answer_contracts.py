"""The filer's ordinary Modelo 303 filing answers, as every calculation writer receives them."""

from __future__ import annotations

from pydantic import BaseModel

from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_CONFIG


class ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(BaseModel):
    """Operator-authored ordinary-M303 facts admitted only through secure request custody.

    The joint-return election is asked in every period. The Modelo 390
    attestation pair is supplied only for the last settlement period of the
    year and refused for any other; the executor applies that rule.
    """

    model_config = STRICT_FROZEN_CONFIG

    joint_return_elected: bool
    m303_exonerado_390_attachment_id: Hex64Str | None = None
    m303_exonerado_390_sha256: Hex64Str | None = None


__all__ = ["ModeloWorkCalculateOrdinaryM303EvidenceRequestV2"]
