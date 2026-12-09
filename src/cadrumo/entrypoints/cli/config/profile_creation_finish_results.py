"""Typed ``--json`` payload schema for ``aeat config profile finish-create``.

Referenced as a deferred public schema target by production-authored CommandSpec
so the JSON-contract gate enumerates the surface without import-time registration.

Core types:
:class:`~cadrumo.core.json_contract.OutputSchema`.
"""

from __future__ import annotations

from ....core.identity.profile import ProfileId
from ....core.identity.profile_label import ProfileLabel
from ....core.json_contract import OutputSchema


class ProfileCreationFinishResult(OutputSchema):
    """JSON envelope for ``aeat config profile finish-create``.

    A success means the creation is finished: the profile is the selected one
    and its creation has its receipt.
    """

    profile_id: ProfileId
    name: ProfileLabel
    selected: bool
    publication_unconfirmed: bool = False
    """The profile is saved, but the disk has not yet confirmed the save is durable."""


__all__ = ["ProfileCreationFinishResult"]
