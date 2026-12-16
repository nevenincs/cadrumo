"""Work-create refusals the CLI settles before, or leaves to, the work-create operation.

A modelo another administration manages is redirected by the work-create
operation itself; that refusal is asserted through the native runtime in
``test_runtime_modelo_work_create_native``. What stays here: the registry
grounding of AEAT modelos the CLI does not refuse, and the foral causante the
CLI leaves to the operation behind the profile gate. These tests use the real CLI, registry and locale
system; no mocks, patches, or monkeypatches are involved.
"""

from __future__ import annotations

import pytest

from ....adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from ....application.modelo.work_create_policy import modelo_work_create_refusal_locale_key
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.published_authority import (
    published_legal_reference,
    published_modelo_ids,
    published_source_reference,
    published_supported_filing_years,
)
from ....tests.cli_envelope import require_error_document
from .cli_runner import invoke_cached_cli

__all__ = ["isolated_cli_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def test_registry_entries_for_unsupported_local_work_are_legally_grounded() -> None:
    """Manual-casilla registry entries for unsupported work-create modelos cite their legal corpus."""

    expected = {
        "151": ("ley-35-2006:art-93", "boe-modelo-151-layout"),
        "714": ("ley-19-1991:art-28", "boe-modelo-714-layout"),
        "721": ("ley-11-2021:da-10", "boe-modelo-721-2023-layout"),
    }
    modelo_ids = set(published_modelo_ids())

    for modelo, (legal_id, source_id) in expected.items():
        assert modelo in modelo_ids
        assert published_legal_reference(legal_id).id == legal_id
        assert published_source_reference(source_id).id == source_id


def test_aeat_modelos_are_not_classified_by_a_rollout_census(operation: PinnedAuthorityOperation) -> None:
    """Every AEAT modelo proceeds to its real capability-owning boundary."""

    for modelo in ("151", "210", "714", "721"):
        assert modelo_work_create_refusal_locale_key(modelo, authority=operation) is None


@pytest.mark.parametrize("causante_ccaa", ("pais_vasco", "navarra"))
def test_m650_foral_causante_without_a_profile_is_answered_by_the_profile_gate(causante_ccaa: str) -> None:
    """The CLI reads no registry fact to refuse a foral causante; the work-create operation does.

    Whether a region is foral is a dated governed fact, so the CLI no longer parses the causante
    before the profile gate. Without a signed-in profile the gate answers, and the foral route is
    not named; with one, the operation refuses it first (asserted through the native runtime in
    ``test_runtime_modelo_work_create_native``).
    """
    support = published_supported_filing_years()
    assert support is not None

    result = invoke_cached_cli(
        [
            "--format",
            "json",
            "app",
            "modelo",
            "work",
            "create",
            "--modelo",
            "650",
            "--year",
            str(support.horizon),
            "--period",
            "0A",
            "--causante-ccaa",
            causante_ccaa,
        ],
    )
    output = result.output or ""

    assert result.exit_code != 0, output
    assert "Traceback" not in output
    error = require_error_document(output)["error"]
    assert error["code"] == "REFUSED_CLI_BOUNDARY", error
    assert error["action"]["action"]["target_command_key"] == "config.profile.create", error
    assert "Ley 12/2002" not in error["message"]
    assert "Ley 28/1990" not in error["message"]
