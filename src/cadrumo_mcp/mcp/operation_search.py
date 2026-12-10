"""Rank currently admitted public operation contracts by lexical relevance."""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Sequence

from cadrumo.application.command_search.index import CommandDoc, CommandHit, CommandIndex, build_command_index
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo.application.operations.request_schema_wording import worded_request_schema

_IDENTIFIER_SEPARATORS = re.compile(r"[._-]+")


def rank_operation_names(query: str, definition_ids: Sequence[str]) -> tuple[str, ...]:
    """Rank the admitted identifier index without fetching request schemas."""
    if not definition_ids:
        return ()
    index = build_command_index(
        CommandDoc(
            command_key=definition_id,
            tool_name="execute",
            key_and_name=f"{definition_id} {_split_identifier(definition_id)}",
            description="",
            aliases="",
            help="",
        )
        for definition_id in definition_ids
    )
    try:
        return tuple(hit.command_key for hit in index.search(query, limit=len(definition_ids)))
    finally:
        index.close()


def rank_operations(
    query: str, permitted: Sequence[OperationPublicDefinitionDescriptionV1], *, language: str
) -> tuple[OperationPublicDefinitionDescriptionV1, ...]:
    """Order already-admitted descriptions by the canonical command-search ranker, over their words in ``language``."""
    if not query.strip():
        return tuple(permitted)
    by_id = {description.contract.definition_id: description for description in permitted}
    hits = _INDEXES.search(query, permitted, language)
    return tuple(by_id[hit.command_key] for hit in hits)


class _OperationIndexes:
    """The ranker's indexes for the latest permitted sets, each by its language and its contracts' digests.

    An index is words only, built from public descriptions that every session
    asking with the same set may see, so a session reuses one built for
    another; the set itself is the asking session's own permitted set.
    """

    _KEPT = 8

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._indexes: OrderedDict[tuple[str, tuple[tuple[str, str], ...]], CommandIndex] = OrderedDict()

    def search(
        self, query: str, permitted: Sequence[OperationPublicDefinitionDescriptionV1], language: str
    ) -> tuple[CommandHit, ...]:
        key = (
            language,
            tuple(
                sorted(
                    (str(item.contract.definition_id), item.contract.definition_contract_digest) for item in permitted
                )
            ),
        )
        # One lock covers building, searching and closing: an index is one in-memory connection.
        with self._lock:
            index = self._indexes.get(key)
            if index is None:
                index = build_command_index(_operation_search_document(item, language) for item in permitted)
                self._indexes[key] = index
                while len(self._indexes) > self._KEPT:
                    self._indexes.popitem(last=False)[1].close()
            else:
                self._indexes.move_to_end(key)
            return index.search(query, limit=len(permitted))


_INDEXES = _OperationIndexes()


def _operation_search_document(description: OperationPublicDefinitionDescriptionV1, language: str) -> CommandDoc:
    """Project one registered public contract onto the ranker's weighted columns."""
    contract = description.contract
    definition_id = str(contract.definition_id)
    prose, vocabulary = _schema_text(
        worded_request_schema(definition_id, description.request_json_schema, language=language)
    )
    action = contract.action_reference
    return CommandDoc(
        command_key=definition_id,
        tool_name="execute",
        key_and_name=f"{definition_id} {_split_identifier(definition_id)}",
        description=" ".join(prose),
        aliases="" if action is None else _split_identifier(str(action.action_id)),
        help=" ".join(vocabulary),
    )


def _schema_text(schema: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Collect a request schema's descriptions and its field and value vocabulary."""
    prose: list[str] = []
    vocabulary: list[str] = []
    pending: list[object] = [schema]
    while pending:
        node = pending.pop(0)
        if isinstance(node, list):
            pending.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        _schema_node_text(node, prose, vocabulary, pending)
    return tuple(prose), tuple(vocabulary)


def _schema_node_text(node: dict[str, object], prose: list[str], vocabulary: list[str], pending: list[object]) -> None:
    """Collect this schema node's words and enqueue its children in field order."""
    for key, value in node.items():
        if key == "description" and isinstance(value, str):
            prose.append(value)
        elif key == "properties" and isinstance(value, dict):
            vocabulary.extend(_split_identifier(name) for name in value)
            pending.extend(value.values())
        elif key in {"enum", "const"}:
            vocabulary.extend(_literal_vocabulary(value))
        else:
            pending.append(value)


def _literal_vocabulary(value: object) -> tuple[str, ...]:
    """Split only string literals from a schema enum or const value."""
    values = value if isinstance(value, list) else [value]
    return tuple(_split_identifier(item) for item in values if isinstance(item, str))


def _split_identifier(value: str) -> str:
    return _IDENTIFIER_SEPARATORS.sub(" ", value).strip()
