"""``modelo work observations`` and ``revision`` accept a work-unit id in their positional slot.

Verify and file already read a positional work-unit id as "this declaration's
current calculation"; the revision readers refused it at the runtime's access
check with the bare token ``operation_denied``. Driven through the real CLI and
the profile's worker.
"""

from __future__ import annotations

import json

import pytest

from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_cli_backend
from cadrumo.entrypoints.cli.tests.modelo_work_scenarios import (
    create_calculable_modelo_work_unit,
    create_m130_work_unit,
    create_modelo_operator_profile,
    operator_profile_facts,
)

from .cli_runner import invoke_cached_cli, semantic_cli_output
from .modelo_profile_seed import ProfileSeeder, seed_profile

__all__ = ["isolated_cli_backend", "seed_profile"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

# The operator pays an employee with retencion, so Modelo 111 applies and calculates.
_EMPLOYER_FACTS = {
    **operator_profile_facts(),
    "withholding.has_employees": "true",
    "withholding.colegio_concertado": "false",
}


@pytest.mark.parametrize("verb", ["observations", "revision"])
def test_a_work_unit_id_reads_its_current_calculation(seed_profile: ProfileSeeder, verb: str) -> None:
    """The positional work-unit id selects the declaration's current calculation."""
    seed_profile(label="operator", facts=_EMPLOYER_FACTS)
    work_unit_id = create_calculable_modelo_work_unit()
    calculated = invoke_cached_cli(["app", "modelo", "work", "calculate", work_unit_id])
    assert calculated.exit_code == 0, calculated.output

    result = invoke_cached_cli(["--format", "json", "app", "modelo", "work", verb, work_unit_id])

    assert result.exit_code == 0, result.output
    assert "operation_denied" not in result.output
    document = json.loads(semantic_cli_output(result))
    # A draft calculation reads with its advisories, so the envelope may warn; it never errs.
    assert document["status"] in {"ok", "warning"}, document
    assert document["result"]["work_unit_id"] == work_unit_id


@pytest.mark.usefixtures("seed_profile")
@pytest.mark.parametrize("verb", ["observations", "revision"])
def test_a_work_unit_never_calculated_is_refused_with_calculation_as_the_remedy(verb: str) -> None:
    """Nothing to read yet: the refusal names the missing calculation and opens it for that unit."""
    create_modelo_operator_profile()
    work_unit_id = create_m130_work_unit()

    result = invoke_cached_cli(["--format", "json", "app", "modelo", "work", verb, work_unit_id])

    assert result.exit_code != 0, result.output
    assert "operation_denied" not in result.output
    error = json.loads(semantic_cli_output(result))["error"]
    assert error["code"] != "REFUSED_RUNTIME_FRONTEND", error
    action = error["action"]
    assert action["action"]["cli_path"] == ["aeat", "app", "modelo", "work", "calculate"], error
    bindings = {binding["argument_name"]: binding["value"] for binding in action["argument_bindings"]}
    assert bindings == {"work_unit_id": work_unit_id}


@pytest.mark.usefixtures("seed_profile")
def test_an_unknown_id_is_still_refused_without_disclosure() -> None:
    """An id that is neither a calculation nor a work unit of this profile opens nothing."""
    create_modelo_operator_profile()

    result = invoke_cached_cli(["--format", "json", "app", "modelo", "work", "observations", "f" * 64])

    assert result.exit_code != 0, result.output
    error = json.loads(semantic_cli_output(result))["error"]
    assert error["action"] is None, error
