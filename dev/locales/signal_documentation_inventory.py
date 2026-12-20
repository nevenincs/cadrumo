"""Documentation inventory for the authoritative locale audit."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dev.docs.legal_reference_models import LegalProvisionRecord

from .signal_contracts import DocumentationEchoDictionaries
from .signal_document_prose import (
    embedded_document_language_prose,
    legal_citation_language_prose,
    legal_citation_link_language_prose,
    visible_document_prose,
)
from .signal_documentation_counts import docs_extraction_finding, documentation_counts
from .signal_documentation_templates import inventory_documentation_manifest
from .signal_echo_classification import load_platform_identity_terms
from .signal_legal_verbatim import verified_legal_wording_prose


def observed_documentation_catalogue_files(
    catalogue_files: set[tuple[str, str]] | None, catalogue_messages: Mapping[tuple[str, str], Mapping[str, bool]]
) -> set[tuple[str, str]]:
    """Observed documentation catalogue files."""
    catalogue_files = catalogue_files or {
        (locale, catalogue) for (catalogue, _message_id), states in catalogue_messages.items() for locale in states
    }
    return catalogue_files


def catalogue_in_localization_scope(catalogue: str, docs_root: Path, pages: set[str]) -> bool:
    """Keep authored or orphan user catalogues, excluding English-only sources.

    Existing sources follow the canonical page selector, including generated
    files outside excluded directories. Missing sources remain orphan candidates
    unless their whole top-level tree is outside the translation authority.
    """
    from dev.docs.i18n import is_localized_documentation_tree

    relative = Path(catalogue)
    if not is_localized_documentation_tree(relative):
        return False
    possible_sources = tuple(relative.with_suffix(suffix) for suffix in (".md", ".rst"))
    return any(path.as_posix() in pages for path in possible_sources) or not any(
        (docs_root / path).is_file() for path in possible_sources
    )


def inventory_generated_document_sources(
    docs_root: Path,
    repository: Path,
    counts: Counter[str],
    findings: list[dict[str, object]],
    spelling_values: dict[str, dict[str, str]] | None,
) -> None:
    """Inventory the generated pages under ``docs_root``, which may be a private render."""
    from dev.docs.generated_pages import GENERATED_PAGE_ROOTS

    generated_roots = tuple(docs_root / root for root in GENERATED_PAGE_ROOTS)
    generated_pages = sorted(
        path
        for root in generated_roots
        for path in (root.rglob("*") if root.is_dir() else ())
        if path.is_file() and path.suffix in {".md", ".rst"}
    )
    counts["docs_generated_english_only_pages"] = len(generated_pages)

    @cache
    def records_for_audit() -> Mapping[str, LegalProvisionRecord]:
        from dev.docs.legal_catalogue import read_legal_provisions

        return {record.legal_id: record for record in read_legal_provisions(repository)}

    for path in generated_pages:
        inventory_generated_document_file(
            path,
            repository,
            counts,
            findings,
            spelling_values,
            records_for_audit=records_for_audit,
            docs_root=docs_root,
        )


def inventory_documentation_catalogue_files(
    pages: list[str],
    catalogue_files: set[tuple[str, str]],
    counts: Counter[str],
    findings: list[dict[str, object]],
) -> None:
    """Inventory documentation catalogue files."""
    from dev.docs.i18n import TARGET_LANGUAGES

    for locale in TARGET_LANGUAGES:
        counts[f"docs_catalogue_files_expected_{locale}"] = len(pages)
    counts["docs_catalogue_files_expected"] = len(pages) * len(TARGET_LANGUAGES)
    expected_catalogues = {
        (locale, Path(page).with_suffix(".po").as_posix()) for locale in TARGET_LANGUAGES for page in pages
    }
    present_catalogues = catalogue_files & expected_catalogues
    counts["docs_catalogue_files_read"] = len(present_catalogues)
    for locale in TARGET_LANGUAGES:
        counts[f"docs_catalogue_files_read_{locale}"] = sum(
            1 for candidate_locale, _catalogue in present_catalogues if candidate_locale == locale
        )
    missing_catalogues = expected_catalogues - catalogue_files
    counts["docs_missing_catalogue_files"] = len(missing_catalogues)
    for locale, catalogue in sorted(missing_catalogues):
        findings.append(
            {
                "classification": "blocking",
                "kind": "docs_catalogue_missing",
                "domain": "docs",
                "path": f"docs/locales/{locale}/LC_MESSAGES/{catalogue}",
                "locale": locale,
                "next_action": "run python -m dev.docs.i18n, then translate the new catalogue",
            }
        )
    orphan_catalogues = catalogue_files - expected_catalogues
    counts["docs_orphan_catalogue_files"] = len(orphan_catalogues)
    for locale, catalogue in sorted(orphan_catalogues):
        findings.append(
            {
                "classification": "blocking",
                "kind": "docs_orphan_catalogue",
                "domain": "docs",
                "path": f"docs/locales/{locale}/LC_MESSAGES/{catalogue}",
                "locale": locale,
                "next_action": "run python -m dev.docs.i18n to prune the orphan catalogue",
            }
        )


def documentation_source_inventory(
    repository: Path,
    catalogue_messages: Mapping[tuple[str, str], Mapping[str, bool]],
    *,
    catalogue_files: set[tuple[str, str]] | None = None,
    catalogue_obsolete: Mapping[tuple[str, str], set[str]] | None = None,
    catalogue_translations: Mapping[tuple[str, str], Mapping[str, tuple[str, ...]]] | None = None,
    spelling_values: dict[str, dict[str, str]] | None = None,
    generated_docs_root: Path | None = None,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Validate cached source extraction and compare it with every PO.

    The generated pages are read from ``generated_docs_root``, a private render
    (:func:`dev.docs.generated_pages.generated_documentation_pages`), because a
    build never leaves them in the checkout; without it they are read from the
    repository's own ``docs/``, which is how a fixture tree supplies them.

    The committed catalogues are not a source authority: a newly authored
    paragraph is absent from every PO until gettext extraction is rerun.  This
    audit therefore consumes the same page selector and the digest manifest
    written by the canonical Sphinx gettext extractor. English source messages
    are enrolled from a digest-proven POT, alongside translated PO values.
    """
    from dev.docs.i18n import (
        pot_root,
        user_scope_source_pages,
    )

    counts = Counter[str]()
    findings: list[dict[str, object]] = []
    source_echo_samples: list[dict[str, object]] = []
    invariant_echo_samples: list[dict[str, object]] = []
    near_echo_samples: list[dict[str, object]] = []
    echo_cache = DocumentationEchoDictionaries()
    platform_identity_terms = load_platform_identity_terms(repository)
    if catalogue_obsolete is None:
        catalogue_obsolete: dict[tuple[str, str], set[str]] = {}
    if catalogue_translations is None:
        catalogue_translations: dict[tuple[str, str], Mapping[str, tuple[str, ...]]] = {}
    catalogue_files = observed_documentation_catalogue_files(catalogue_files, catalogue_messages)
    docs_root = repository / "docs"
    try:
        pages = user_scope_source_pages(docs_root)
    except Exception as exc:  # The page authority is an audit boundary.
        counts["docs_extraction_failures"] += 1
        findings.append(docs_extraction_finding(docs_root, exc))
        return documentation_counts(counts), findings
    scope_pages = set(pages)
    catalogue_files = {
        (locale, catalogue)
        for locale, catalogue in catalogue_files
        if catalogue_in_localization_scope(catalogue, docs_root, scope_pages)
    }
    for (locale, catalogue), identities in catalogue_obsolete.items():
        if catalogue_in_localization_scope(catalogue, docs_root, scope_pages):
            counts["docs_catalogue_messages_obsolete"] += len(identities)
            counts[f"docs_catalogue_messages_obsolete_{locale}"] += len(identities)
    counts["docs_source_pages"] = len(pages)
    if not pages:
        counts["docs_extraction_failures"] += 1
        findings.append(
            {
                "classification": "blocking",
                "kind": "docs_source_surface_empty",
                "domain": "docs",
                "path": docs_root.as_posix(),
                "next_action": "restore user-scope page discovery, then rerun check-locales",
            }
        )
        return documentation_counts(counts), findings
    inventory_generated_document_sources(
        generated_docs_root if generated_docs_root is not None else docs_root,
        repository,
        counts,
        findings,
        spelling_values,
    )
    extracted = pot_root(docs_root)
    inventory_documentation_catalogue_files(pages, catalogue_files, counts, findings)
    try:
        inventory_documentation_manifest(
            extracted,
            pages,
            repository,
            docs_root,
            counts,
            findings,
            catalogue_messages,
            catalogue_obsolete,
            catalogue_translations,
            spelling_values,
            echo_cache,
            platform_identity_terms,
            source_echo_samples,
            invariant_echo_samples,
            near_echo_samples,
        )
    except Exception as exc:  # Manifest and filesystem failures must fail closed.
        counts["docs_extraction_failures"] += 1
        findings.append(docs_extraction_finding(docs_root, exc))
    return documentation_counts(
        counts,
        source_echo_samples=source_echo_samples,
        invariant_echo_samples=invariant_echo_samples,
        near_echo_samples=near_echo_samples,
    ), findings


def inventory_generated_document_file(
    path: Path,
    repository: Path,
    counts: Counter[str],
    findings: list[dict[str, object]],
    spelling_values: dict[str, dict[str, str]] | None,
    *,
    records_for_audit: Callable[[], Mapping[str, LegalProvisionRecord]] | None = None,
    docs_root: Path | None = None,
) -> None:
    """Inventory one generated page under the ``docs/`` path it is served from.

    ``docs_root`` is the tree holding the page, the repository's ``docs/`` by
    default; findings and spelling keys name the page as ``docs/<relative>``
    either way.
    """
    docs_root = docs_root if docs_root is not None else repository / "docs"
    relative = (Path("docs") / path.relative_to(docs_root)).as_posix()
    try:
        prose = visible_document_prose(path)
        links = legal_citation_link_language_prose(path, prose)
        citations = legal_citation_language_prose(path, prose) + links
        wording = verified_legal_wording_prose(path, repository, records_for_audit, docs_root=docs_root)
    except Exception as exc:  # Parsing is part of the measured docs surface.
        counts["docs_generated_source_failures"] += 1
        findings.append(
            {
                "classification": "blocking",
                "kind": "docs_generated_source_unreadable",
                "domain": "docs",
                "path": relative,
                "error_type": type(exc).__name__,
                "detail": str(exc),
                "next_action": "repair the generated user document, then rerun check-locales",
            }
        )
        return
    counts["docs_generated_spellchecked_pages"] += 1
    citation_lines = {line for line, _language, _text in citations}
    prose = tuple((line, text) for line, text in prose if line not in citation_lines)
    embedded = (
        tuple(
            (line, language, wording.get(line, text))
            for line, language, text in embedded_document_language_prose(path)
            if line not in wording or wording[line]
        )
        + citations
    )
    counts["docs_generated_prose_cells"] += len(prose) + len(embedded)
    if spelling_values is not None:
        _enroll_generated_document_prose(relative, prose, embedded, links, spelling_values)


def _enroll_generated_document_prose(
    relative: str,
    prose: tuple[tuple[int, str], ...],
    embedded: tuple[tuple[int, str, str], ...],
    links: tuple[tuple[int, str, str], ...],
    spelling_values: dict[str, dict[str, str]],
) -> None:
    """Enroll ordinary and language-owned generated prose under their source lines."""
    link_chrome_lines = {line for line, language, _text in links if language == "en"}
    for line, text in prose:
        spelling_values.setdefault("en", {})[f"parallel:{relative}:line[{line}]"] = text
    for line, language, text in embedded:
        suffix = ":legal-link-chrome" if language == "en" and line in link_chrome_lines else ""
        key = f"parallel:{relative}:line[{line}]:lang[{language}]{suffix}"
        spelling_values.setdefault(language, {})[key] = text
