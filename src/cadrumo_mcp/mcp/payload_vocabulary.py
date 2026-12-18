"""What a described operation's payload may name, where its request schema cannot enumerate it.

A request schema states the shape of a payload. Some payloads also name things
out of a vocabulary that is not a fixed list. The profile patch names its
answers by question id, and the questions are built from the published tax
authority. The command line offers each one as an option of its own, so a
person reads them in its help. A described contract points to saved profile
questions, with optional bounded catalogue pages built from the same flow.

An ``iva_category`` field names a token of the published authority's IVA
category catalogue, which every request model checks it against. Wherever a
request schema carries that field, the described contract names the paths that
hold it, with optional bounded pages of the tokens and what each means.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from cadrumo.application.user_profile.profile_operation_contracts import PROFILE_PATCH_OPERATION_DEFINITION_ID
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.domain.calculations.registry.authority_store import AuthorityStoreError
from cadrumo.domain.calculations.registry.errors import RegistryError

from .protocol_contract import refusal_code

PAYLOAD_VOCABULARY_MEMBER: Final = "payload_vocabulary"
"""The member of a ``describe`` reply that carries a payload's vocabulary."""

_PROFILE_ANSWER_PATH: Final = "values[].question_id"
_IVA_CATEGORY_FIELD: Final = "iva_category"
# The words a person reads for each category token, the same the ledger shows and exports.
_IVA_CATEGORY_MEANING_PREFIX: Final = "desktop.ledger.iva_category."
_PAGE_ROWS: Final = 20
_PAGE_BYTES: Final = 8_000


def profile_questions(language: str) -> dict[str, Any]:
    """List every profile answer a patch may set, as the command line's own options name them.

    Imported on use, so that describing any other operation loads none of it.
    """
    from cadrumo.application.reference_catalogue import read_pinned_reference
    from cadrumo.application.wizard.catalogue import build_setup_flow
    from cadrumo.core.i18n.render import tr
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

    with bundled_indexed_authority().operation() as operation:
        flow = read_pinned_reference(build_setup_flow, operation=operation)
    questions = [
        {
            "question_id": question.id,
            "profile_path": question.profile_key,
            "meaning": tr(question.prompt, locale=language),
            **({"help": tr(question.help, locale=language)} if question.help is not None else {}),
            "required": question.required,
            **(
                {
                    "choices": [
                        {"value": choice.value, "meaning": tr(choice.label, locale=language)}
                        for choice in question.choices
                    ]
                }
                if question.choices
                else {}
            ),
        }
        for section in flow.report.sections
        for question in section.questions
        # A question that stores nothing is asked only to route the interactive flow.
        if question.profile_key is not None
    ]
    return {
        "path": _PROFILE_ANSWER_PATH,
        "logical_generation": flow.generation.logical_generation,
        "questions": questions,
    }


def iva_categories(language: str) -> dict[str, Any]:
    """List every IVA category token the published authority declares today, each with what it means.

    Imported on use, so that describing any other operation loads none of it.
    """
    from cadrumo.core.i18n.render import lookup_translation
    from cadrumo.core.time.clock import today_madrid
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
    from cadrumo.domain.calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue

    as_of = today_madrid()
    with bundled_indexed_authority().operation() as operation:
        catalogue = resolve_iva_category_catalogue(effective_date=as_of, authority=operation)
        generation = operation.generation.logical_generation
    categories = [
        {
            "token": str(definition.token),
            # A token the ledger has no words for is still explained, by the authority's own description.
            "meaning": lookup_translation(f"{_IVA_CATEGORY_MEANING_PREFIX}{definition.token}", locale=language)
            or definition.description,
        }
        for definition in catalogue.definitions
    ]
    return {"as_of": as_of.isoformat(), "logical_generation": generation, "categories": categories}


def iva_category_paths(schema: Mapping[str, Any]) -> tuple[str, ...]:
    """Return every payload path at which ``schema`` places an ``iva_category`` field, in schema order."""
    definitions = schema.get("$defs")
    found: list[str] = []
    _collect_paths(schema, "", definitions if isinstance(definitions, Mapping) else {}, found, frozenset())
    return tuple(dict.fromkeys(found))


def _collect_paths(
    node: object, path: str, definitions: Mapping[str, Any], found: list[str], expanding: frozenset[str]
) -> None:
    if not isinstance(node, Mapping):
        return
    reference = node.get("$ref")
    if isinstance(reference, str):
        name = reference.rsplit("/", 1)[-1]
        # A model that holds itself is walked once along each path.
        if name not in expanding:
            _collect_paths(definitions.get(name), path, definitions, found, expanding | {name})
    for combinator in ("anyOf", "oneOf", "allOf"):
        members = node.get(combinator)
        if isinstance(members, Sequence) and not isinstance(members, str):
            for member in members:
                _collect_paths(member, path, definitions, found, expanding)
    _collect_paths(node.get("items"), f"{path}[]", definitions, found, expanding)
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for name, member in properties.items():
            field_path = f"{path}.{name}" if path else str(name)
            if name == _IVA_CATEGORY_FIELD:
                found.append(field_path)
            _collect_paths(member, field_path, definitions, found, expanding)


def _page(rows: list[dict[str, Any]], member: str, oversized: str, *, limit: int, cursor: int) -> dict[str, Any]:
    """Serve the rows from ``cursor``, at most ``limit`` of them and within the page's byte bound.

    A row too long for a page on its own ends the paging with ``oversized`` rather than a cursor that never moves.
    """
    page: list[dict[str, Any]] = []
    for row in rows[cursor : cursor + min(limit, _PAGE_ROWS)]:
        if len(canonical_json_bytes([*page, row])) > _PAGE_BYTES:
            break
        page.append(row)
    next_cursor = cursor + len(page)
    return {
        member: page,
        "total": len(rows),
        "next_cursor": next_cursor if page and next_cursor < len(rows) else None,
        **({"unavailable": oversized} if not page and cursor < len(rows) else {}),
    }


def payload_vocabulary(
    definition_id: str, request_schema: Mapping[str, Any], *, language: str, limit: int = 0, cursor: int = 0
) -> dict[str, Any] | None:
    """Return the vocabulary one operation's payload names, in ``language``, or ``None`` where its schema says all.

    A vocabulary that cannot be read does not withhold the contract: the
    reply then names the path and why its values are not listed.
    """
    if definition_id == PROFILE_PATCH_OPERATION_DEFINITION_ID:
        return _profile_vocabulary(language, limit=limit, cursor=cursor)
    paths = iva_category_paths(request_schema)
    if not paths:
        return None
    if limit == 0:
        return {"iva_category_paths": list(paths), "next_cursor": cursor}
    try:
        catalogue = iva_categories(language)
    except (AuthorityStoreError, RegistryError) as error:
        return {"iva_category_paths": list(paths), "unavailable": refusal_code(error)}
    categories = catalogue.pop("categories")
    return {
        "iva_category_paths": list(paths),
        **catalogue,
        **_page(categories, "iva_categories", "iva_category_exceeds_page_limit", limit=limit, cursor=cursor),
    }


def _profile_vocabulary(language: str, *, limit: int, cursor: int) -> dict[str, Any]:
    # Most callers already have the relevant IDs from the saved profile questions.
    # Do not bury the mutation schema beneath the entire setup catalogue.
    source = {"definition_id": "user-profile.view", "page_kind": "questions"}
    if limit == 0:
        return {"path": _PROFILE_ANSWER_PATH, "saved_answers_source": source, "next_cursor": cursor}
    try:
        catalogue = profile_questions(language)
    except (AuthorityStoreError, RegistryError) as error:
        return {"path": _PROFILE_ANSWER_PATH, "unavailable": refusal_code(error)}
    questions = catalogue.pop("questions")
    page = _page(questions, "questions", "question_exceeds_page_limit", limit=limit, cursor=cursor)
    return {**catalogue, "saved_answers_source": source, **page}
