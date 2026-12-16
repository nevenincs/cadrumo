"""Gate 8: the shipped annual-Orden census artefact, and every way it must refuse.

The artefact lets a runtime skip a BeautifulSoup parse of five pinned BOE
Ordenes. That is only safe if two things hold, and both are asserted here.

**It carries the same censuses an extraction would produce.** Otherwise the
authority compiles from something other than the corpus, silently, and every
downstream IVA módulos figure is wrong with no symptom.

**Every way it can be wrong refuses, and refusing costs speed rather than
correctness.** A tampered, stale, foreign, or mis-versioned artefact must fall
back to extracting in full — never be served, and never raise. The runtime
cannot re-derive the truth cheaply, which is exactly why the build-side staleness
refusal exists alongside these runtime gates.

No test here mutates the tracked artefact. Tampering is done on a copy under
``tmp_path`` whose root is handed to the loader, so a crashed run leaves the
shipped tree untouched.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from shutil import copyfile

import pytest

from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.errors import RegistryLoadError
from cadrumo.domain.calculations.registry.governed_fact_scope import CandidateFactAuthority, GovernedFactSource
from cadrumo.domain.calculations.registry.ids import SourceRefId
from cadrumo.domain.calculations.registry.schema_references import SourceReference
from cadrumo.domain.calculations.registry.tests.registry_tree import bundled_registry_tree

from ...maintenance_support import check_m303_annual_orden_census_artefact
from .. import m303_orden_manifest
from ..m303_orden_census_artefact import (
    M303_ORDEN_CENSUS_ARTEFACT_FILENAME,
    load_m303_annual_orden_censuses,
    m303_orden_census_artefact_path,
)
from ..m303_orden_manifest import (
    collect_m303_annual_orden_fingerprints,
    generate_manifest_with_censuses,
    load_m303_annual_orden_authority,
)
from ..m303_orden_raw_models import M303AnnualOrdenSourceCensus

pytestmark = [pytest.mark.integration, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

CensusArtefactPayload = dict[str, object]


@pytest.fixture(scope="module")
def candidate_authority() -> CandidateFactAuthority:
    """The candidate authority of the same catalogues the pinned sources come from."""
    _modelos, catalogues = bundled_registry_tree()
    return CandidateFactAuthority(catalogues.facts, catalogues.require_supported_filing_years())


@pytest.fixture(scope="module")
def registry_sources() -> dict[SourceRefId, SourceReference]:
    """The real source catalogue, loaded once for the module."""
    _modelos, catalogues = bundled_registry_tree()
    return dict(catalogues.sources)


@pytest.fixture(scope="module")
def shipped_artefact_text() -> str:
    """The committed artefact's bytes, read once and never written back."""
    path = m303_orden_census_artefact_path(bundled_path("registry", "aeat"))
    assert path.is_file(), f"the census artefact must be committed at {path}"
    return path.read_text(encoding="utf-8")


def _root_carrying(tmp_path: Path, text: str) -> Path:
    """Materialise a registry root whose only content is the given artefact."""
    root = tmp_path / "aeat"
    (root / "m303_orden_anual").mkdir(parents=True)
    (root / "m303_orden_anual" / M303_ORDEN_CENSUS_ARTEFACT_FILENAME).write_text(
        text,
        encoding="utf-8",
        newline="\n",
    )
    return root


def _root_carrying_runtime_artefacts(tmp_path: Path, census_text: str) -> Path:
    """Copy the committed generated inputs while varying only the census bytes."""
    root = _root_carrying(tmp_path, census_text)
    committed_manifest = bundled_path("registry", "aeat", "m303_orden_anual", "manifest.toml")
    copyfile(committed_manifest, root / "m303_orden_anual" / committed_manifest.name)
    return root


def test_the_shipped_censuses_equal_a_fresh_extraction(
    registry_sources: dict[SourceRefId, SourceReference],
    candidate_authority: CandidateFactAuthority,
) -> None:
    """The artefact is the corpus, not merely a plausible file shaped like it.

    Compared as whole models, so a field that silently stopped being extracted
    fails here rather than surfacing as a wrong módulos figure years later.
    """
    root = bundled_path("registry", "aeat")
    shipped = load_m303_annual_orden_censuses(root, sources=registry_sources)
    assert shipped is not None, "the committed artefact must load against the pinned sources"

    _manifest, extracted = generate_manifest_with_censuses(
        source_root=bundled_path(),
        sources=registry_sources,
        authority=candidate_authority,
    )

    assert shipped == extracted


def test_the_artefact_is_fingerprinted_so_an_edit_re_keys_the_cache(tmp_path: Path) -> None:
    """A JSON artefact must not fall outside a TOML-shaped glob.

    The collector previously matched ``*.toml`` only. Under that pattern an edit
    to the census artefact would leave the cache key unmoved, and a compiled
    registry built from the OLD censuses would keep being served under a key that
    still looked valid. This is the assertion that keeps the glob honest.
    """
    root = _root_carrying(tmp_path, '{"schema_version": "x", "extractor_version": "y", "censuses": []}\n')

    before = collect_m303_annual_orden_fingerprints(root)
    assert any(M303_ORDEN_CENSUS_ARTEFACT_FILENAME in entry[0] for entry in before), (
        "the census artefact must be inside the annual-Orden fingerprint set"
    )

    (root / "m303_orden_anual" / M303_ORDEN_CENSUS_ARTEFACT_FILENAME).write_text(
        '{"schema_version": "x", "extractor_version": "y", "censuses": [], "pad": 1}\n',
        encoding="utf-8",
        newline="\n",
    )

    assert collect_m303_annual_orden_fingerprints(root) != before


def test_runtime_uses_the_shipped_census_without_parsing_and_reextracts_on_identity_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    registry_sources: dict[SourceRefId, SourceReference],
    candidate_authority: CandidateFactAuthority,
    shipped_artefact_text: str,
    tmp_path: Path,
) -> None:
    """The generated census is the runtime cache; a source mismatch declines it.

    Two unchanged compiler loads must not parse annual-Orden HTML at all.  A
    census whose pinned-source identity disagrees is not served: the compiler
    re-extracts each selected annual source and arrives at the same authority.
    The separate fingerprint test above ensures that this exact generated input
    also re-keys compiled-registry caching when its bytes change.
    """
    modelos, catalogues = bundled_registry_tree()
    supported_filing_years = catalogues.supported_filing_years
    assert supported_filing_years is not None
    observed_extractions: list[tuple[int, SourceRefId]] = []
    extract = m303_orden_manifest.extract_m303_annual_orden_source

    def observe_extraction(
        *,
        ejercicio: int,
        source: SourceReference,
        source_root: Path,
        authority: GovernedFactSource,
    ) -> M303AnnualOrdenSourceCensus:
        observed_extractions.append((ejercicio, source.id))
        return extract(ejercicio=ejercicio, source=source, source_root=source_root, authority=authority)

    monkeypatch.setattr(m303_orden_manifest, "extract_m303_annual_orden_source", observe_extraction)

    runtime_root = bundled_path("registry", "aeat")
    first = load_m303_annual_orden_authority(
        runtime_root,
        source_root=bundled_path(),
        modelos=modelos,
        sources=registry_sources,
        authority=candidate_authority,
        supported_filing_years=supported_filing_years.years,
    )
    second = load_m303_annual_orden_authority(
        runtime_root,
        source_root=bundled_path(),
        modelos=modelos,
        sources=registry_sources,
        authority=candidate_authority,
        supported_filing_years=supported_filing_years.years,
    )

    assert second == first
    assert observed_extractions == [], "an unchanged shipped census must prevent every HTML parse"

    payload = _json_object(shipped_artefact_text)
    _wrong_source_digest(payload)
    mismatched_root = _root_carrying_runtime_artefacts(tmp_path, json.dumps(payload, indent=2) + "\n")
    recompiled = load_m303_annual_orden_authority(
        mismatched_root,
        source_root=bundled_path(),
        modelos=modelos,
        sources=registry_sources,
        authority=candidate_authority,
        supported_filing_years=supported_filing_years.years,
    )

    expected_extractions = [
        (
            ejercicio,
            m303_orden_manifest.single_annual_orden_source_for_year(
                registry_sources,
                ejercicio=ejercicio,
            ).id,
        )
        for ejercicio in supported_filing_years.years
    ]
    assert recompiled == first
    assert observed_extractions == expected_extractions


def _object_mapping(value: object, *, description: str) -> CensusArtefactPayload:
    if not isinstance(value, dict):
        raise TypeError(f"{description} must be an object")
    payload: CensusArtefactPayload = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(f"{description} keys must be strings")
        payload[key] = item
    return payload


def _census_rows(payload: CensusArtefactPayload) -> list[CensusArtefactPayload]:
    raw_rows = payload.get("censuses")
    if not isinstance(raw_rows, list):
        raise TypeError("census artefact payload must contain a list of censuses")
    rows = [_object_mapping(raw_row, description="census artefact payload rows") for raw_row in raw_rows]
    payload["censuses"] = rows
    return rows


def _json_object(text: str) -> CensusArtefactPayload:
    parsed: object = json.loads(text)
    return _object_mapping(parsed, description="census artefact payload")


def _wrong_source_digest(payload: CensusArtefactPayload) -> None:
    _census_rows(payload)[0]["source_content_digest"] = "0" * 64


def _wrong_census_extractor(payload: CensusArtefactPayload) -> None:
    _census_rows(payload)[0]["extractor_version"] = "m303-bogus-v0"


def _wrong_envelope_extractor(payload: CensusArtefactPayload) -> None:
    payload["extractor_version"] = "m303-bogus-v0"


def _wrong_schema_version(payload: CensusArtefactPayload) -> None:
    payload["schema_version"] = "bogus-v0"


def _unknown_source_ref(payload: CensusArtefactPayload) -> None:
    _census_rows(payload)[0]["source_ref"] = "not-a-real-source"


def _duplicate_source_ref(payload: CensusArtefactPayload) -> None:
    rows = _census_rows(payload)
    rows[1]["source_ref"] = rows[0]["source_ref"]


def _foreign_field(payload: CensusArtefactPayload) -> None:
    payload["unexpected"] = True


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param(_wrong_source_digest, id="source-digest-disagrees-with-the-pinned-source"),
        pytest.param(_wrong_census_extractor, id="per-census-extractor-version"),
        pytest.param(_wrong_envelope_extractor, id="envelope-extractor-version"),
        pytest.param(_wrong_schema_version, id="schema-version"),
        pytest.param(_unknown_source_ref, id="source-ref-the-registry-does-not-pin"),
        pytest.param(_duplicate_source_ref, id="two-censuses-claiming-one-source"),
        pytest.param(_foreign_field, id="foreign-field-under-a-strict-model"),
    ],
)
def test_every_tampering_refuses_rather_than_serving(
    tmp_path: Path,
    registry_sources: dict[SourceRefId, SourceReference],
    shipped_artefact_text: str,
    tamper: Callable[[CensusArtefactPayload], None],
) -> None:
    """Each way the artefact can be wrong yields ``None``, never a served census.

    ``None`` means "extract in full", so the cost of any of these is a slow load
    and never a wrong one. Parametrized rather than collapsed into one test so a
    failure names which guard stopped holding.
    """
    payload = _json_object(shipped_artefact_text)
    tamper(payload)
    root = _root_carrying(tmp_path, json.dumps(payload, indent=2) + "\n")

    assert load_m303_annual_orden_censuses(root, sources=registry_sources) is None


def test_the_untampered_copy_loads_so_the_refusals_are_not_vacuous(
    tmp_path: Path,
    registry_sources: dict[SourceRefId, SourceReference],
    shipped_artefact_text: str,
) -> None:
    """The control for the parametrized refusals above.

    Without it, every refusal case would pass if the loader simply returned
    ``None`` for everything — including a perfectly good artefact — and the
    runtime would silently never take the fast path at all.
    """
    root = _root_carrying(tmp_path, shipped_artefact_text)

    assert load_m303_annual_orden_censuses(root, sources=registry_sources) is not None


def test_an_absent_artefact_falls_back_instead_of_raising(
    tmp_path: Path,
    registry_sources: dict[SourceRefId, SourceReference],
) -> None:
    """A registry with no artefact at all must load, slowly, not refuse."""
    root = tmp_path / "aeat"
    (root / "m303_orden_anual").mkdir(parents=True)

    assert load_m303_annual_orden_censuses(root, sources=registry_sources) is None


def test_the_build_gate_refuses_a_stale_artefact(
    tmp_path: Path,
    registry_sources: dict[SourceRefId, SourceReference],
    candidate_authority: CandidateFactAuthority,
    shipped_artefact_text: str,
) -> None:
    """The build-side half: a committed artefact that no longer matches the corpus.

    This is the only check that can catch a census which is internally consistent
    and version-correct but simply WRONG about the BOE text — the runtime cannot,
    because re-deriving the truth is the parse the artefact exists to avoid.
    """
    payload = _json_object(shipped_artefact_text)
    first_census = _census_rows(payload)[0]
    difficult_justification = _object_mapping(
        first_census["difficult_justification"],
        description="census difficult justification",
    )
    difficult_justification["percentage"] = "99.99"
    first_census["difficult_justification"] = difficult_justification
    artefact_path = tmp_path / M303_ORDEN_CENSUS_ARTEFACT_FILENAME
    artefact_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")

    with pytest.raises(RegistryLoadError, match="census artefact is stale"):
        check_m303_annual_orden_census_artefact(
            artefact_path=artefact_path,
            source_root=bundled_path(),
            sources=registry_sources,
            authority=candidate_authority,
        )


def test_the_build_gate_refuses_an_absent_artefact(
    tmp_path: Path,
    registry_sources: dict[SourceRefId, SourceReference],
    candidate_authority: CandidateFactAuthority,
) -> None:
    """A deleted artefact is a build failure, not a silent regeneration."""
    with pytest.raises(RegistryLoadError, match="census artefact is missing"):
        check_m303_annual_orden_census_artefact(
            artefact_path=tmp_path / M303_ORDEN_CENSUS_ARTEFACT_FILENAME,
            source_root=bundled_path(),
            sources=registry_sources,
            authority=candidate_authority,
        )


def test_the_build_gate_passes_on_the_committed_artefact(
    registry_sources: dict[SourceRefId, SourceReference],
    candidate_authority: CandidateFactAuthority,
) -> None:
    """The anti-vacuity control for both build-gate refusals above."""
    check_m303_annual_orden_census_artefact(
        artefact_path=m303_orden_census_artefact_path(bundled_path("registry", "aeat")),
        source_root=bundled_path(),
        sources=registry_sources,
        authority=candidate_authority,
    )
