"""What ``execute`` tells an agent reaches it whole, in every language the service speaks.

Clients cut a tool's description at a fixed length, and what they cut is the
end, so the text has to fit as it is served, with its placeholders filled in.
Fitting is worth nothing if a safety statement was dropped to get there. The
English source is held to each statement by the facts it turns on, and every
other language to the source, sentence by sentence.
"""

from __future__ import annotations

import re

import pytest

from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES

from ..protocol_contract import mcp_tool_catalogue
from ..served_words import McpNotice, notice

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_CLIENT_DESCRIPTION_MAX = 4096
"""The length at which clients that serve this tool to a model cut its description."""

_IDENTIFIER = re.compile(r"[A-Za-z]+(?:_[A-Za-z]+)+(?:=\d+)?|start=false|cadrumo://view|aeat\.sign-in")
"""A name of the protocol, which no language translates."""


def _served(language: str) -> str:
    return next(description for name, description, _schema in mcp_tool_catalogue(language) if name == "execute")


def _sentences(language: str) -> list[str]:
    """The served sentences, with the person's-act remedy, whose own sentences are worded elsewhere, taken out."""
    remedy = notice(McpNotice.PERSON_ACT_REMEDY, language)
    text = _served(language)
    # An operation that takes a secret is refused with the same words the refusal itself carries.
    assert text.count(remedy) == 1
    return [str(part) for part in re.split(r"(?<=[.!?])\s+", text.replace(remedy, "<remedy>"))]


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
def test_the_served_description_fits_the_length_clients_keep(language: str) -> None:
    text = _served(language)

    assert "%{" not in text
    assert len(text) <= _CLIENT_DESCRIPTION_MAX


@pytest.mark.parametrize(
    "facts",
    [
        pytest.param(("ephemeral_secret_required", "person's own act", "refused", "<remedy>"), id="secret"),
        pytest.param(("transient_financial_operand", "subject_ref", "without idempotency_key"), id="typed-input"),
        pytest.param(("No fault", "refused input"), id="refused-input-is-not-attached"),
        pytest.param(("subject_busy", "holder_operation_id", "signing in again"), id="busy-subject"),
        pytest.param(("Wait until", "read the subject again", "holder_releases_by", "person"), id="busy-wait"),
        pytest.param(("REFUSED_PROFILE_STALE_REVISION", "read the profile again", "current_revision"), id="stale"),
        pytest.param(("not evidence of a change",), id="view-link-proves-nothing"),
        pytest.param(("two identical calls run twice",), id="each-call-submits"),
        pytest.param(("human interaction", "never answered automatically"), id="review-is-the-persons"),
        pytest.param(("Never resubmit",), id="no-resubmission-for-a-result"),
        pytest.param(("idempotency_key", "same key", "submits nothing"), id="safe-repeat"),
        pytest.param(("unresolved", "not an error", "effect is not known", "unknown_outcome"), id="unknown-effect"),
        pytest.param(("Do not repeat", "unless", "idempotency_key", "same key"), id="no-repeat-of-an-unknown-effect"),
        pytest.param(("aeat_sign_in", "signs in", "configured provider"), id="aeat-sign-in"),
        pytest.param(("clave_movil", "person to approve", "before you start"), id="phone-approval"),
        pytest.param(("tell_person", "at once", "outside_approval", "deadline"), id="tell-the-person"),
        pytest.param(("without aeat_sign_in", "never signs in"), id="no-silent-aeat-sign-in"),
    ],
)
def test_the_source_makes_each_safety_statement_in_one_sentence(facts: tuple[str, ...]) -> None:
    stating = [sentence for sentence in _sentences("en") if all(fact in sentence for fact in facts)]

    assert len(stating) == 1, facts


@pytest.mark.parametrize("language", [language for language in SUPPORTED_OUTPUT_LANGUAGES if language != "en"])
def test_every_language_says_what_the_source_says_sentence_by_sentence(language: str) -> None:
    """A statement left out of one language, or worded without the names it turns on, breaks the match."""
    named = [set(_IDENTIFIER.findall(sentence)) for sentence in _sentences(language)]

    assert named == [set(_IDENTIFIER.findall(sentence)) for sentence in _sentences("en")]
