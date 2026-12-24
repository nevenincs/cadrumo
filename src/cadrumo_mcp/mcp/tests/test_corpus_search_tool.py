"""MCP corpus grounding search over the shipped corpus, handbook and published citations."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from cadrumo.application.corpus_search import reference_search
from cadrumo.application.corpus_search import runtime as corpus_runtime
from cadrumo.application.corpus_search.citation_lookup import bundled_citation_lookup
from cadrumo.application.corpus_search.lexical_index import bundled_corpus_html_root
from cadrumo.application.corpus_search.models import RetrievalResponse
from cadrumo.application.corpus_search.terminology import search_terminology
from cadrumo.core.config import override_settings
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_path
from cadrumo.domain.calculations.registry import authority as authority_module
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.authority_artifact import AuthorityGenerationPin

from ..bounded_pages import REPLY_BYTES
from ..server import build_server
from .admitted_lease import admitted_adapter
from .notices import integer_refusal
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

# LGT art. 27 carries the recargo for late filing; the other article is a
# distractor that shares no recargo vocabulary.
_SAMPLE_STEMS = ("ley-58-2003-art-27", "ley-27-2014-art-7")
_CITATION_ID = "ley-58-2003:art-27.2"
# LIVA art. 20 (the exempt operations) is the longest verbatim text a citation resolves to among
# the registry's own legal references; it runs to several replies.
_LONG_CITATION_ID = "ley-37-1992:art-20"


@pytest.fixture
def sample_corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Serve a small real corpus subset through an isolated index cache."""
    corpus_root = tmp_path / "corpus"
    corpus_root.mkdir()
    for stem in _SAMPLE_STEMS:
        name = f"{stem}.html.extracted.json"
        shutil.copy2(bundled_corpus_html_root() / name, corpus_root / name)
    monkeypatch.setattr(corpus_runtime, "bundled_corpus_html_root", lambda: corpus_root)
    with override_settings(cadrumo_storage_root=tmp_path / "storage"):
        yield storage_path(StorageCategory.CORPUS_SEARCH_CACHE)


@pytest.mark.anyio
@pytest.mark.usefixtures("sample_corpus")
async def test_unauthenticated_connection_grounds_a_query_in_corpus_and_terminology() -> None:
    adapter = admitted_adapter()
    try:
        async with connected_server_and_client_session(build_server(adapter)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            schema = tools["corpus_search"].input_schema
            assert schema["required"] == ["query"]
            assert schema["properties"]["limit"] == {"type": "integer", "minimum": 1, "maximum": 50}

            result = await client.call_tool("corpus_search", {"query": "recargo", "limit": 3})

        assert result.is_error is False
        found = result.structured_content
        assert found is not None
        assert found["outcome"] == "found"
        retrieval = RetrievalResponse.model_validate_json(json.dumps(found["retrieval"]))
        assert retrieval.mode == "lexical_only"
        assert 0 < len(retrieval.hits) <= 3
        assert {hit.corpus_ref.partition("#")[0] for hit in retrieval.hits} == {
            "corpus/normatives/html/ley-58-2003-art-27.html"
        }
        assert all("recargo" in hit.text.lower() for hit in retrieval.hits)
        with bundled_indexed_authority().operation() as operation:
            expected = corpus_runtime.search_corpus("recargo", operation=operation, limit=3)
            assert found["logical_generation"] == operation.pin().logical_generation
        assert retrieval == expected

        terminology = [hit.model_dump(mode="json") for hit in search_terminology("recargo", limit=3)]
        assert terminology
        assert "iva-recargo-equivalencia" in {hit["concept_id"] for hit in terminology}
        assert found["terminology"] == terminology
    finally:
        await adapter.close()


@pytest.mark.anyio
@pytest.mark.usefixtures("sample_corpus")
async def test_exact_citation_returns_published_verbatim_evidence() -> None:
    adapter = admitted_adapter()
    try:
        result = await adapter.call("corpus_search", {"query": _CITATION_ID})
    finally:
        await adapter.close()

    assert result["outcome"] == "found"
    retrieval = RetrievalResponse.model_validate_json(json.dumps(result["retrieval"]))
    assert retrieval.mode == "citation"
    assert retrieval.hits == ()
    assert retrieval.citation is not None
    with bundled_indexed_authority().operation() as operation:
        published = bundled_citation_lookup((_CITATION_ID,), operation=operation).resolve(_CITATION_ID)
    assert retrieval.citation == published
    assert "extempor" in retrieval.citation.verbatim_text.lower()


@pytest.mark.anyio
@pytest.mark.usefixtures("sample_corpus")
async def test_a_citation_text_too_long_for_one_reply_is_served_in_windows_that_join_to_it() -> None:
    with bundled_indexed_authority().operation() as operation:
        published = bundled_citation_lookup((_LONG_CITATION_ID,), operation=operation).resolve(_LONG_CITATION_ID)
    assert len(canonical_json_bytes(published.verbatim_text)) > 2 * REPLY_BYTES, "the citation fits in two replies"
    adapter = admitted_adapter()
    try:
        replies = [await adapter.call("corpus_search", {"query": _LONG_CITATION_ID})]
        while (cursor := replies[-1]["paging"]["next_cursor"]) is not None:
            assert replies[-1]["paging"]["next_call"] == {
                "tool": "corpus_search",
                "arguments": {"query": _LONG_CITATION_ID, "cursor": cursor},
            }
            replies.append(await adapter.call("corpus_search", {"query": _LONG_CITATION_ID, "cursor": cursor}))
    finally:
        await adapter.close()

    assert len(replies) > 2
    assert all(len(canonical_json_bytes(reply)) <= REPLY_BYTES for reply in replies)
    assert [reply["paging"]["offset"] for reply in replies] == [
        sum(earlier["paging"]["returned"] for earlier in replies[:index]) for index in range(len(replies))
    ]
    assert all(reply["paging"]["total"] == len(published.verbatim_text) for reply in replies)
    # The windows are raw text: validating one as a citation would trim the whitespace a cut falls on.
    windows = [reply["retrieval"] for reply in replies]
    assert all(window["mode"] == "citation" and window["hits"] == [] for window in windows)
    assert "".join(window["citation"]["verbatim_text"] for window in windows) == published.verbatim_text
    # Everything but the window is the citation as published, on every page.
    expected = published.model_dump(mode="json")
    for window in windows:
        assert {**window["citation"], "verbatim_text": published.verbatim_text} == expected


@pytest.mark.anyio
@pytest.mark.usefixtures("sample_corpus")
async def test_a_citation_that_fits_one_reply_has_no_window_and_takes_no_cursor() -> None:
    adapter = admitted_adapter()
    try:
        whole = await adapter.call("corpus_search", {"query": _CITATION_ID})
        refused = await adapter.call("corpus_search", {"query": _CITATION_ID, "cursor": 1})
        searched = await adapter.call("corpus_search", {"query": "recargo", "cursor": 1})
        past_end = await adapter.call("corpus_search", {"query": _LONG_CITATION_ID, "cursor": 10_000_000})
    finally:
        await adapter.close()

    assert "paging" not in whole
    for reply in (refused, searched, past_end):
        assert reply["outcome"] == "refused" and reply["code"] == "invalid_request"
        assert "cursor" in reply["message"]


@pytest.mark.anyio
@pytest.mark.usefixtures("sample_corpus")
async def test_reported_generation_is_the_pin_the_citation_lookup_used(monkeypatch: pytest.MonkeyPatch) -> None:
    canonical = reference_search.search_corpus
    observed: list[AuthorityGenerationPin] = []

    def record_pin(query: str, *, operation: PinnedAuthorityOperation, limit: int) -> RetrievalResponse:
        observed.append(operation.pin())
        return canonical(query, operation=operation, limit=limit)

    monkeypatch.setattr(reference_search, "search_corpus", record_pin)
    adapter = admitted_adapter()
    try:
        result = await adapter.call("corpus_search", {"query": _CITATION_ID})
    finally:
        await adapter.close()

    assert result["outcome"] == "found"
    assert len(observed) == 1
    assert result["logical_generation"] == observed[0].logical_generation
    assert result["reader_incarnation"] == observed[0].reader_incarnation


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("args", "refusal"),
    (
        ({"query": "   "}, {"outcome": "refused", "code": "query_empty"}),
        ({"query": "¿?"}, {"outcome": "refused", "code": "query_has_no_searchable_terms"}),
        ({"query": "recargo", "limit": 0}, integer_refusal("corpus_search", "limit")),
        ({"query": "recargo", "limit": 51}, integer_refusal("corpus_search", "limit")),
    ),
)
@pytest.mark.usefixtures("sample_corpus")
async def test_invalid_corpus_queries_refuse_with_typed_codes(
    args: dict[str, object], refusal: dict[str, object]
) -> None:
    adapter = admitted_adapter()
    try:
        async with connected_server_and_client_session(build_server(adapter)) as client:
            refused = await client.call_tool("corpus_search", args)
        assert refused.is_error is True
        assert refused.structured_content == refusal
    finally:
        await adapter.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("args", "location", "fault"),
    (
        ({"query": "recargo", "locale": "en"}, [], "extra_forbidden"),
        ({}, ["query"], "missing"),
    ),
)
@pytest.mark.usefixtures("sample_corpus")
async def test_a_corpus_query_with_the_wrong_arguments_is_told_which_it_takes(
    args: dict[str, object], location: list[str], fault: str
) -> None:
    adapter = admitted_adapter()
    try:
        async with connected_server_and_client_session(build_server(adapter)) as client:
            refused = await client.call_tool("corpus_search", args)
    finally:
        await adapter.close()

    assert refused.is_error is True
    assert (refused.structured_content["outcome"], refused.structured_content["code"]) == ("refused", "invalid_request")
    assert [(item["location"], item["type"]) for item in refused.structured_content["faults"]] == [(location, fault)]
    assert "query" in refused.structured_content["arguments"]


@pytest.mark.anyio
async def test_missing_published_authority_refuses_before_any_corpus_index_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_corpus: Path
) -> None:
    unpublished = tmp_path / "unpublished"
    unpublished.mkdir()
    monkeypatch.setattr(authority_module, "bundled_indexed_authority_owner", None)
    adapter = admitted_adapter()
    try:
        with override_settings(cadrumo_authority_root=unpublished):
            async with connected_server_and_client_session(build_server(adapter)) as client:
                refused = await client.call_tool("corpus_search", {"query": "recargo"})
        assert refused.is_error is True
        assert refused.structured_content == {"outcome": "refused", "code": "published_authority_unavailable"}
    finally:
        await adapter.close()
    assert not sample_corpus.exists()
