"""The stored-fact reads a household row replacement shares between ascendants and descendants."""

from __future__ import annotations

from ...domain.user_profile.errors import UserProfileValidationError
from ...domain.user_profile.values import UserProfileFact, UserProfileRecord
from .projections import record_to_effective_facts


def stored_leaves_without(
    current: UserProfileRecord, remove_row_index: str | None, *, object_path: str, row_not_stored_locale_key: str
) -> dict[str, str]:
    """The effective stored leaves, less the row at ``remove_row_index``; a row that holds nothing is refused."""
    stored = {path: fact.value for path, fact in record_to_effective_facts(current).items() if fact.value is not None}
    if remove_row_index is None:
        return stored
    prefix = f"{object_path}.{remove_row_index}."
    if not any(path.startswith(prefix) and value.strip() for path, value in stored.items()):
        raise UserProfileValidationError(translated_message=row_not_stored_locale_key, context={})
    return {path: value for path, value in stored.items() if not path.startswith(prefix)}


def replaced_row_facts(
    current: UserProfileRecord, pairs: dict[str, str], *, object_path: str, count_path: str
) -> tuple[UserProfileFact, ...]:
    """The writes that state ``pairs`` as the whole household: every other stored row leaf is cleared."""
    stale_paths = {
        fact.path for fact in current.facts if fact.path.startswith(f"{object_path}.") or fact.path == count_path
    }
    return (
        *(UserProfileFact(path=path, value=None) for path in sorted(stale_paths - pairs.keys())),
        *(UserProfileFact(path=path, value=value) for path, value in pairs.items()),
    )
