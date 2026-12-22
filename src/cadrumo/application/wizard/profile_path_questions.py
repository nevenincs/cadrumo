"""The setup questions that answer given profile facts, for a refusal that names what is missing.

Core types: :class:`~cadrumo.domain.calculations.registry.authority.PinnedAuthorityOperation`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ..user_profile.governed_profile_rows import DESCENDANT_COUNT_PATH, DESCENDANT_OBJECT_PATH
from .catalogue import build_setup_flow

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


def profile_question_ids(paths: Iterable[str], *, operation: PinnedAuthorityOperation) -> tuple[str, ...]:
    """Return the ids a profile patch answers the facts at ``paths`` by, in order and once each.

    The descendants as a group are answered by the question that counts them.
    A fact no question asks has no id and is left out.
    """
    by_path = {question.profile_key: question.id for question in build_setup_flow(operation).answerable_questions()}
    answering = (by_path.get(DESCENDANT_COUNT_PATH if path == DESCENDANT_OBJECT_PATH else path) for path in paths)
    return tuple(dict.fromkeys(question_id for question_id in answering if question_id is not None))


__all__ = ["profile_question_ids"]
