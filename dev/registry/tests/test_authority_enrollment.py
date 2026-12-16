"""Cross-cutting authority enrollment tests for governed facts."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_references import LegalReference, SourceReference

from ..compiler import fact_providers as provider_module
from ..compiler.fact_providers import (
    FACT_PROVIDER_REGISTRATIONS,
    collect_registered_fact_provider_fingerprints,
    compile_registered_fact_providers,
    validate_fact_provider_directory_ownership,
)
from ..compiler.validator import RegistryValidator
from ..maintenance_support import reset_registry_caches
from .compiler_reset_support import held_authorities_kept_registered

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _write_fact(path: Path) -> None:
    path.write_text(
        """[fact]
fact_id = "test.limit"
family = "scalar"

[[fact.variants]]
variant_id = "test.limit.2025"
date_axis = "filing_period"
valid_from = 2025-01-01
legal_refs = ["missing-law"]
source_refs = ["missing-source"]
review_status = "pending_review"
ownership = "authored"

[[fact.variants.source_citations]]
source_ref = "missing-source"
required_text = ["limit"]

[fact.variants.payload]
kind = "scalar"
value = "10"
unit = "EUR"
""",
        encoding="utf-8",
    )


def test_fact_content_participates_in_authority_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(provider_module, "FACT_PROVIDER_REGISTRATIONS", FACT_PROVIDER_REGISTRATIONS[:1])
    facts_dir = tmp_path / "facts"
    facts_dir.mkdir()
    path = facts_dir / "0001-test-limit.toml"
    _write_fact(path)
    before = collect_registered_fact_provider_fingerprints(tmp_path)
    stat = path.stat()

    text = path.read_text(encoding="utf-8").replace('value = "10"', 'value = "20"')
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    after = collect_registered_fact_provider_fingerprints(tmp_path)
    assert before != after


def test_fact_catalogue_identity_prevents_reusing_a_green_validation_memo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_legal: dict[str, LegalReference] = {}
    shared_sources: dict[str, SourceReference] = {}
    monkeypatch.setattr(provider_module, "FACT_PROVIDER_REGISTRATIONS", ())
    RegistryValidator(RegistryCatalogues(legal=shared_legal, sources=shared_sources)).validate_registry(
        (), authority=pinned_operation_for_tests()
    )
    monkeypatch.setattr(provider_module, "FACT_PROVIDER_REGISTRATIONS", FACT_PROVIDER_REGISTRATIONS[:1])
    facts_dir = tmp_path / "facts"
    facts_dir.mkdir()
    _write_fact(facts_dir / "0001-test-limit.toml")
    changed_catalogues = RegistryCatalogues(
        legal=shared_legal,
        sources=shared_sources,
        facts=compile_registered_fact_providers(tmp_path),
    )

    with pytest.raises(RegistryValidationError, match=r"unknown legal id.*missing-law"):
        RegistryValidator(changed_catalogues).validate_registry((), authority=pinned_operation_for_tests())


def test_nested_directory_under_an_owned_provider_root_inherits_ownership(tmp_path: Path) -> None:
    nested = tmp_path / "facts" / "review" / "pending"
    nested.mkdir(parents=True)
    _write_fact(nested / "0001-test-limit.toml")

    validate_fact_provider_directory_ownership(tmp_path)


def test_unregistered_governed_top_level_sibling_is_detected_by_the_fragment_census(tmp_path: Path) -> None:
    sibling = tmp_path / "unregistered-facts"
    sibling.mkdir()
    (sibling / "0001-shadow-fact.toml").write_text("[fact]\n", encoding="utf-8")

    with pytest.raises(RegistryValidationError, match=r"unregistered-facts.*has no registered provider"):
        validate_fact_provider_directory_ownership(tmp_path)


def test_authority_reset_invokes_every_registered_provider_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    resets: list[str] = []
    registration = replace(FACT_PROVIDER_REGISTRATIONS[0], reset=lambda: resets.append("authored-facts"))
    monkeypatch.setattr(provider_module, "FACT_PROVIDER_REGISTRATIONS", (registration,))

    with held_authorities_kept_registered():
        reset_registry_caches()

    assert resets == ["authored-facts"]
