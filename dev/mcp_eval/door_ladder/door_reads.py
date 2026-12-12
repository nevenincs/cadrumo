"""What a key-admitted client asks the door for: the refusal set, its status, a profile read and a patch.

Each helper reads only tool results and HTTP answers, and raises
:class:`LadderCheckError` with a detail that names no key and no value of the
profile.
"""

from __future__ import annotations

import base64
import secrets
from typing import Any, Final

from .door_client import DoorSession, PlainAnswer, bearer, plain_post
from .evaluation import LadderCheckError

PROFILE_VIEW: Final = "user-profile.view"
"""The read every key is eligible for: a profile's page."""
PROFILE_PATCH: Final = "user-profile.patch"
"""The write every key is eligible for: one answer of a profile's questions."""
PATCHED_QUESTION: Final = "output-language"
"""The answer the write changes, between two of its accepted values."""
PATCHED_VALUES: Final = ("en", "ca")
_WAIT_SECONDS: Final = 5


def wrong_secret(key: str) -> str:
    """Return ``key`` with its id kept and a fresh secret of the same form."""
    prefix, key_id, _ = key.split(".")
    fresh = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    return f"{prefix}.{key_id}.{fresh}"


async def refusal_set(url: str, key: str) -> dict[str, PlainAnswer]:
    """Answer the door gives no bearer, a malformed one, a wrong secret and the key carried in the URL."""
    return {
        "no bearer": await plain_post(url),
        "malformed bearer": await plain_post(url, headers={"Authorization": "Bearer not-a-key"}),
        "wrong secret": await plain_post(url, headers=bearer(wrong_secret(key))),
        "key in the URL": await plain_post(f"{url}?key={key}", headers=bearer(key)),
    }


def unlike_refusal(answers: dict[str, PlainAnswer]) -> tuple[str, ...]:
    """Name the answers that are not the one bare 401 every refusal must share."""
    return tuple(name for name, answer in answers.items() if answer != PlainAnswer(401, b""))


def completed(answer: dict[str, Any]) -> dict[str, Any] | None:
    """Return the projection of an ``execute`` answer whose operation settled with success, else ``None``."""
    completion = answer.get("completion")
    if not isinstance(completion, dict) or completion.get("outcome") != "reply":
        return None
    document = completion.get("document")
    if not isinstance(document, dict) or document.get("outcome") != "success":
        return None
    projection = document.get("projection")
    return projection if isinstance(projection, dict) else None


async def execute(session: DoorSession, definition_id: str, payload: dict[str, object]) -> dict[str, Any] | None:
    """Run one operation through ``execute`` and return its projection, or ``None`` when it did not succeed."""
    answer = await session.call(
        "execute", {"definition_id": definition_id, "payload": payload, "wait_seconds": _WAIT_SECONDS}
    )
    return None if answer.is_error else completed(answer.content)


async def questions(session: DoorSession, profile_id: str | None = None) -> dict[str, Any] | None:
    """Read a profile's questions page, or ``None`` when the read did not succeed.

    An agent reads its key's own profile with no profile id, as the key
    belongs to that one profile; ``profile_id`` names another to try.
    """
    payload: dict[str, object] = {"page_kind": "questions"}
    if profile_id is not None:
        payload["profile_id"] = profile_id
    return await execute(session, PROFILE_VIEW, payload)


def saved(page: dict[str, Any], question_id: str) -> object:
    """Return the saved value of one question on a questions page."""
    items = page.get("items")
    if not isinstance(items, list):
        raise LadderCheckError("the questions page carried no items")
    for item in items:
        if isinstance(item, dict) and item.get("question_id") == question_id:
            return item.get("saved_value")
    raise LadderCheckError(f"the questions page carried no {question_id} question")


async def patch_and_read_back(session: DoorSession) -> None:
    """Change one answer of the key's profile through ``execute`` and require the next read to show it."""
    before = await questions(session)
    if before is None:
        raise LadderCheckError("the key's read before the write did not succeed")
    value = next(item for item in PATCHED_VALUES if item != saved(before, PATCHED_QUESTION))
    written = await execute(
        session,
        PROFILE_PATCH,
        {
            "expected_revision": before["record_revision"],
            "expected_content_digest": before["content_digest"],
            "values": [{"question_id": PATCHED_QUESTION, "value": value}],
        },
    )
    if written is None:
        raise LadderCheckError("the key's patch did not succeed")
    after = await questions(session)
    if after is None:
        raise LadderCheckError("the key's read after the write did not succeed")
    if saved(after, PATCHED_QUESTION) != value:
        raise LadderCheckError("the read after the write did not show the written answer")
