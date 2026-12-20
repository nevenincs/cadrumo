"""Project authored legal rows into localized RST pages and their link inventories."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Final

from cadrumo.core.errors.hierarchy import CorpusAnchorResolutionError
from cadrumo.core.external_constants import OutputLanguage
from dev.corpus.text import corpus_redaction_marks, resolve_anchored_extracted_unit

from .compile_slots import Rendering, language_text
from .legal_reference_models import LegalPage, LegalProvisionRecord, LegalReferenceError
from .legal_reference_routing import (
    legal_document_slug,
    legal_instrument_designation,
    legal_page_relpath,
    legal_provision_anchor,
    legal_provision_designation,
    legal_reference_target,
)
from .locale_chrome import chrome_anchor, docs_chrome

_DATE_FIELDS: Final[tuple[str, ...]] = (
    "published_at",
    "effective_from",
    "effective_to",
    "consolidated_as_of",
    "reviewed_at",
)


def rst_escape(text: str) -> str:
    """Escape free catalogue text before it enters RST body prose."""
    return "".join(f"\\{char}" if char in "\\`*_|[]" else char for char in text)


def _rst_literal(text: str) -> str:
    """Wrap catalogue text as an RST inline literal without escaping it.

    Inline literals are verbatim: RST interprets no markup inside them, so a
    backslash added by :func:`_rst_escape` is rendered as a visible backslash
    rather than consumed.  An identifier such as ``legal_authority`` must
    therefore enter the literal unescaped.
    """
    if "`" in text:
        raise LegalReferenceError(f"catalogue value {text!r} cannot be rendered as an inline literal")
    return f"``{text}``"


def _rst_heading(text: str, underline: str) -> str:
    return f"{text}\n{underline * max(len(text), 3)}\n"


def _legal_heading(text: str, underline: str) -> str:
    """Mark the exact Spanish citation for generated-document spelling."""
    marker = json.dumps(text, ensure_ascii=False)
    return f".. cadrumo-legal-citation: {marker}\n\n{_rst_heading(rst_escape(text), underline)}"


def _in_force_sentence(record: LegalProvisionRecord, language: OutputLanguage) -> str | None:
    """Render the authored effectivity dates as one reader-facing sentence.

    Dates stay ISO in every language: they are data, and an ISO date is read
    the same way by every reader without a per-language format to maintain.
    """
    if record.effective_from is not None and record.effective_to is not None:
        span = docs_chrome(
            "docs.legal.provision.in_force_between",
            language,
            start=record.effective_from.isoformat(),
            end=record.effective_to.isoformat(),
        )
    elif record.effective_from is not None:
        span = docs_chrome("docs.legal.provision.in_force_from", language, start=record.effective_from.isoformat())
    elif record.effective_to is not None:
        span = docs_chrome("docs.legal.provision.in_force_until", language, end=record.effective_to.isoformat())
    else:
        span = ""
    published = (
        docs_chrome("docs.legal.provision.published", language, date=record.published_at.isoformat())
        if record.published_at is not None
        else ""
    )
    if span and published:
        return f"{span} ({published})."
    if span:
        return f"{span}."
    if published:
        return f"{published[:1].upper()}{published[1:]}."
    return None


def _official_wording_block(record: LegalProvisionRecord, language: OutputLanguage, repo_root: Path) -> list[str]:
    """Render the authored extracts of the official text, marked as Spanish.

    Emitted as raw HTML rather than RST for two reasons that both protect the
    text.  It carries ``lang="es"``, which RST offers no way to set and which
    is what tells a browser, a screen reader and a translation tool that this
    run is Spanish inside an otherwise non-Spanish page -- the language
    boundary made explicit rather than left for the reader to infer.  And HTML
    escaping is total, so wording that opens with a subparagraph marker
    ("b) ...") cannot be reparsed into a list item the way RST would; the
    official text reaches the page as authored or not at all.

    Each phrase is its own paragraph.  Run together they would read as one
    continuous piece of statutory wording that the provision does not contain.
    """
    quoted = "".join(f"<p>{escape(item.rstrip())}</p>" for item in record.required_text)
    label = escape(docs_chrome("docs.legal.provision.official_wording", language))
    # The label's own language is the page's, which the one compile does not
    # have: the tag is as much a per-language string as the label is, and this
    # block's own raw HTML is where it is written.
    label_language = language_text(lambda carried: carried, language.value, rendering=Rendering.VERBATIM)
    verified = verified_legal_wording_indices(record, repo_root)
    marker = (
        [
            ".. cadrumo-legal-verbatim: "
            + json.dumps({"legal_id": record.legal_id, "verified": verified}, ensure_ascii=False),
            "",
        ]
        if verified
        else []
    )
    return [
        *marker,
        ".. raw:: html",
        "",
        '   <div class="cadrumo-legal-wording">',
        f'     <p class="cadrumo-legal-wording-label" lang="{label_language}">{label}</p>',
        f'     <blockquote lang="es">{quoted}</blockquote>',
        "   </div>",
        "",
    ]


def _catalogue_record_block(record: LegalProvisionRecord, language: OutputLanguage) -> list[str]:
    """The demoted provenance panel: the catalogue identifiers of the provision.

    Keep them after the provision text so they remain provenance rather than its
    summary. The catalogue's notes and review state are authoring commentary and
    workflow, not something the reader is told, so they stay in the registry and
    never render.
    """
    fields = _catalogue_record_fields(record, language)
    title = docs_chrome("docs.legal.record.title", language)
    return [".. container:: cadrumo-legal-record", "", f"   {title}", "", *(f"   {line}" for line in fields)]


def _catalogue_record_fields(record: LegalProvisionRecord, language: OutputLanguage) -> list[str]:
    """Render the provenance fields that have no range-level language split."""
    fields = [
        f":{docs_chrome('docs.legal.record.catalogue_id', language)}: {_rst_literal(record.legal_id)}",
        f":{docs_chrome('docs.legal.record.instrument_kind', language)}: {_rst_literal(record.kind)}",
        f":{docs_chrome('docs.legal.record.boe_document', language)}: {_rst_literal(record.document_id)}",
        f":{docs_chrome('docs.legal.record.bundled_corpus', language)}: {_rst_literal(record.corpus_ref)}",
    ]
    if record.authority is not None:
        fields.append(f":{docs_chrome('docs.legal.record.authority', language)}: {_rst_literal(record.authority)}")
    if record.evidence_tier is not None:
        fields.append(
            f":{docs_chrome('docs.legal.record.evidence_tier', language)}: {_rst_literal(record.evidence_tier)}",
        )
    if record.consolidated_as_of is not None:
        fields.append(
            f":{docs_chrome('docs.legal.record.consolidated_as_of', language)}: "
            f"{record.consolidated_as_of.isoformat()}",
        )
    return fields


_DATA_ROOT = Path("src") / "cadrumo" / "_data"
_CORPUS_PREFIX = "src/cadrumo/_data/"


def verified_legal_wording_indices(record: LegalProvisionRecord, repo_root: Path) -> tuple[int, ...]:
    """Identify wording exactly present in its declared anchored corpus unit.

    Other required-text fragments retain their ordinary spelling treatment.
    Case, accents and punctuation are never folded; only whitespace differs.
    """
    unit = _anchored_wording_source(record.corpus_ref, repo_root)
    if unit is None:
        return ()
    normalized = " ".join(unit.split())
    return tuple(
        index
        for index, phrase in enumerate(record.required_text)
        if (needle := " ".join(phrase.split())) and needle in normalized
    )


def _anchored_wording_source(corpus_ref: str, repo_root: Path) -> str | None:
    """Resolve a contained corpus sidecar to its one declared source unit."""
    reference, separator, anchor = corpus_ref.partition("#")
    if not separator or not anchor or "#" in anchor:
        return None
    target = _contained_wording_source(reference, repo_root)
    if target is None:
        return None
    try:
        if target.suffix.casefold() == ".xml":
            return _anchored_xml_wording_source(target, anchor, repo_root)
        sidecar = target.with_name(target.name + ".extracted.json").resolve()
        if not sidecar.is_relative_to((repo_root / _DATA_ROOT / "corpus").resolve()):
            return None
        return resolve_anchored_extracted_unit(sidecar, anchor=anchor, include_title=True)
    except (CorpusAnchorResolutionError, OSError, UnicodeError, ValueError, RuntimeError):
        return None


def _contained_wording_source(reference: str, repo_root: Path) -> Path | None:
    """Keep both authored corpus spelling and resolved paths inside the corpus."""
    if reference.startswith(_CORPUS_PREFIX):
        reference = reference[len(_CORPUS_PREFIX) :]
    relative = Path(reference)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        return None
    corpus_root = (repo_root / _DATA_ROOT / "corpus").resolve()
    target = (repo_root / _DATA_ROOT / relative).resolve()
    if not target.is_relative_to(corpus_root) or not target.is_file():
        return None
    return target


def _anchored_xml_wording_source(target: Path, anchor: str, repo_root: Path) -> str | None:
    """Resolve one XML unit, refusing fused versions and ambiguous anchors."""
    from .preprocess.normatives_html import build_xml_outputs

    if len(corpus_redaction_marks(target.read_text(encoding="utf-8"))) >= 2:
        return None
    outputs = build_xml_outputs(target, repo_root=repo_root)
    units = [
        unit
        for output in outputs
        for unit in output.units
        if unit.anchor is not None and unit.anchor.lstrip("#") == anchor.lstrip("#")
    ]
    if len(units) != 1:
        return None
    unit = units[0]
    return f"{unit.title}\n\n{unit.text}" if unit.title is not None and unit.title != "" else unit.text


def _headings_by_id(records: tuple[LegalProvisionRecord, ...], instrument: str) -> dict[str, str]:
    """Resolve one unique reader-facing heading per provision on a page.

    A catalogue commonly carries several consolidated versions of the same
    article, each governing a different filing year (``art-52``,
    ``art-52-2015``, ``art-52-2021``).  They share a citation, so the citation
    alone is neither unique nor enough for a reader who needs the version that
    applies to their year: the in-force date is the distinguishing fact, and it
    is authored, not inferred.  Where even that repeats, the catalogue id
    disambiguates, because a heading that silently names two provisions is
    worse than one carrying an identifier.

    ``instrument`` is the page's own heading, which a provision carrying no
    article or section would otherwise duplicate exactly.
    """
    citations: dict[str, list[LegalProvisionRecord]] = {}
    for record in records:
        citations.setdefault(legal_provision_designation(record), []).append(record)

    headings: dict[str, str] = {}
    for citation, group in citations.items():
        if len(group) == 1 and citation != instrument:
            headings[group[0].legal_id] = citation
            continue
        # The bare date is language-neutral: it disambiguates the consolidated
        # versions without splicing a chrome word into a Spanish citation. The
        # in-force line under the heading states what the date means.
        dated = [
            f"{citation} ({record.effective_from.isoformat()})" if record.effective_from is not None else citation
            for record in group
        ]
        distinct = len(set(dated)) == len(dated) and instrument not in dated
        for record, heading in zip(group, dated, strict=True):
            headings[record.legal_id] = heading if distinct else f"{citation} ({record.legal_id})"
    return headings


def _render_entry(
    record: LegalProvisionRecord,
    heading: str,
    language: OutputLanguage,
    repo_root: Path,
) -> tuple[str, str | None, str]:
    """Render one provision: what it says first, where it came from last."""
    anchor = legal_provision_anchor(
        record.legal_id,
        article=record.article,
        section=record.section,
        corpus_ref=record.corpus_ref,
        permalink=record.permalink,
    )
    lines: list[str] = []
    if anchor is not None:
        lines.extend([".. raw:: html", "", f'   <span id="{anchor}"></span>', ""])
    designation = legal_provision_designation(record)
    read_label = docs_chrome("docs.legal.provision.read_on_boe", language, citation=designation)
    lines.extend([_legal_heading(heading, "-").rstrip("\n"), ""])

    in_force = _in_force_sentence(record, language)
    if in_force is not None:
        lines.extend([".. container:: cadrumo-legal-force", "", f"   {in_force}", ""])

    if record.required_text:
        lines.extend(_official_wording_block(record, language, repo_root))

    lines.extend(
        [
            ".. cadrumo-legal-link-citation: "
            + json.dumps(
                {"label": read_label, "citation": designation, "target": record.permalink},
                ensure_ascii=False,
            ),
            "",
            ".. container:: cadrumo-legal-official",
            "",
            f"   `{rst_escape(read_label)} <{record.permalink}>`__",
            "",
            f"   {rst_escape(docs_chrome('docs.legal.provision.boe_is_official', language))}",
            "",
        ],
    )
    lines.extend(_catalogue_record_block(record, language))
    lines.append("")
    return "\n".join(lines), anchor, record.permalink


def render_document_page(
    document_id: str,
    records: tuple[LegalProvisionRecord, ...],
    language: OutputLanguage,
    repo_root: Path,
) -> LegalPage:
    header = (
        "..\n"
        "   Generated by dev/docs/legal_reference.py from the registry legal\n"
        "   catalogue. Do not edit by hand; regenerate.\n\n"
    )
    instrument = legal_instrument_designation(records[0].legal_id, records[0].kind) if records else document_id
    intro = rst_escape(
        docs_chrome("docs.legal.page.intro", language, document=document_id, count=len(records)),
    )
    blocks: list[str] = [header + _legal_heading(instrument, "="), intro + "\n"]
    anchors: list[str] = []
    targets: dict[str, str] = {}
    anchor_by_id: dict[str, str | None] = {}
    grounding_by_id: dict[str, str] = {}
    seen_anchors: dict[str, str] = {}
    headings = _headings_by_id(records, instrument)
    for record in records:
        entry, anchor, permalink = _render_entry(record, headings[record.legal_id], language, repo_root)
        if anchor is not None:
            previous = seen_anchors.get(anchor)
            if previous is not None:
                raise LegalReferenceError(
                    f"document {document_id!r}: legal ids {previous!r} and {record.legal_id!r} "
                    f"collide at anchor {anchor!r}",
                )
            seen_anchors[anchor] = record.legal_id
            anchors.append(anchor)
        target = legal_reference_target(
            document_id,
            record.legal_id,
            article=record.article,
            section=record.section,
            corpus_ref=record.corpus_ref,
            permalink=record.permalink,
        )
        targets[record.legal_id] = target
        anchor_by_id[record.legal_id] = anchor
        grounding_by_id[record.legal_id] = permalink
        blocks.append(entry)

    return LegalPage(
        document_id=document_id,
        instrument=instrument,
        output_relpath=legal_page_relpath(document_id).as_posix(),
        rst="\n".join(blocks).rstrip("\n") + "\n",
        anchors=tuple(anchors),
        targets=targets,
        anchor_by_id=anchor_by_id,
        grounding_by_id=grounding_by_id,
    )


def render_index(pages: tuple[LegalPage, ...], language: OutputLanguage) -> str:
    header = "..\n   Generated by dev/docs/legal_reference.py. Do not edit by hand; regenerate.\n\n"
    lines = [
        header
        + chrome_anchor("docs.legal.index.title")
        + _rst_heading(rst_escape(docs_chrome("docs.legal.index.title", language)), "=").rstrip("\n"),
        "",
        rst_escape(docs_chrome("docs.legal.index.intro", language)),
        "",
        ".. toctree::",
        "   :maxdepth: 1",
        "",
    ]
    for page in sorted(pages, key=lambda page: (page.instrument.casefold(), page.document_id)):
        slug = legal_document_slug(page.document_id)
        lines.append(f"   {rst_escape(page.instrument)} <{slug}>")
    return "\n".join(lines).rstrip("\n") + "\n"
