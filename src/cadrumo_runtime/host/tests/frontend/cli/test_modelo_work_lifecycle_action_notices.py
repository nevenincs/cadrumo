"""Real CLI proof for canonical modelo-work lifecycle continuations."""

from __future__ import annotations

import json
from typing import cast

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from cadrumo.application.modelo.work_lifecycle import discard_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.errors.error_codes import ErrorCategory, get_error_exit_code
from cadrumo.core.type_adapters import STR_KEYED_MAPPING_ADAPTER
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision
from cadrumo.entrypoints.cli.tests.cli_fixture_worlds import invoke_filing_import
from cadrumo.entrypoints.cli.tests.modelo_work_scenarios import (
    SCENARIO_FILING_YEAR,
    create_m130_work_unit,
    create_modelo_operator_profile,
    invoke_modelo_scenario_cli,
)
from cadrumo.tests.cli_envelope import unwrap_envelope_notices

from .cli_runner import semantic_cli_output
from .modelo_profile_seed import seed_profile

__all__ = ["isolated_cli_backend", "seed_profile"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("seed_profile")]

_LOCALES = ("en", "es", "ca", "hu")
#: The revision the shared Modelo 130 scenario creates its work unit under.
_M130_REVISION = str(open_ended_revision("130").id)


def _seed_discarded_work(work_unit_id: str) -> None:
    """Use the canonical writer when discard is only setup for other verbs."""
    discard_work_unit(
        work_unit_id,
        actor="test-operator",
        reason=None,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(),
            bucket_event_repository=BucketEventHistoryRepository(),
        ),
    )


def _notice(output: str, code: str) -> dict[str, object]:
    return STR_KEYED_MAPPING_ADAPTER.validate_python(
        next(item for item in unwrap_envelope_notices(output) if item["code"] == code)
    )


def _replacement_arguments() -> dict[str, str | int]:
    """The filing target the replacement of the discarded unit is created for."""
    return {"modelo": "130", "year": SCENARIO_FILING_YEAR, "period": "1T"}


def _assert_names_the_replacement(action: dict[str, object]) -> None:
    """The served action creates the unit that replaces the discarded one, with nothing left to fill in."""
    reference = cast(dict[str, object], action["action"])
    assert reference["action_id"] == "operator.modelo.work.create", action
    assert reference["target_command_key"] == "modelo.work.create", action
    bindings = cast(list[dict[str, object]], action["argument_bindings"])
    assert {item["argument_name"]: item["value"] for item in bindings} == _replacement_arguments()
    assert {item["status"] for item in bindings} == {"resolved"}


def _discarded_work_evidence(work_unit_id: str) -> dict[str, str | int]:
    """Return the persisted facts shared by every discarded-state refusal."""
    return {
        "work_unit_id": work_unit_id,
        "work_unit_state": "descartado",
        "modelo": "130",
        "filing_year": SCENARIO_FILING_YEAR,
        "period": "1T",
        "revision_id": _M130_REVISION,
    }


def _assert_replacement_refusal(
    result: Result,
    *,
    command: str,
    failed_condition_id: str,
    evidence_id: str,
    work_unit_id: str,
) -> dict[str, object]:
    """Prove the real CLI preserved the application verdict on the wire."""
    exit_code = result.exit_code
    stdout = result.stdout
    stderr = result.stderr
    output = result.output
    assert exit_code == get_error_exit_code(ErrorCategory.REFUSED), output
    assert stdout == ""
    document = STR_KEYED_MAPPING_ADAPTER.validate_json(stderr)
    assert document["command"] == command
    error = cast(dict[str, object], document["error"])
    assert "suggestion" not in error
    action = cast(dict[str, object], error["action"])
    assert action["failed_condition_id"] == failed_condition_id
    evidence = cast(list[dict[str, object]], action["evidence"])
    assert [(item["condition_id"], item["evidence_id"], item["provenance"]) for item in evidence] == [
        (failed_condition_id, evidence_id, "persisted_state")
    ]
    values = cast(dict[str, object], evidence[0]["values"])
    assert _discarded_work_evidence(work_unit_id).items() <= values.items()
    assert action["missing_argument_names"] == []
    assert action["no_recovery_outcome"] is None
    _assert_names_the_replacement(action)
    return document


def _discarded_natural_target() -> list[str]:
    """Return the exact natural key of the isolated discarded work unit."""
    return [
        "--modelo",
        "130",
        "--year",
        str(SCENARIO_FILING_YEAR),
        "--period",
        "1T",
        "--revision",
        _M130_REVISION,
    ]


def test_work_list_and_status_resolve_canonical_actions_with_localized_messages() -> None:
    """The application continuation drives a live, locale-neutral action envelope."""
    create_modelo_operator_profile()
    work_unit_id = create_m130_work_unit()

    rendered_messages: set[str] = set()
    for locale in _LOCALES:
        listed = invoke_modelo_scenario_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "list",
                "--output-language",
                locale,
            ],
        )
        assert listed.exit_code == 0, listed.output
        list_notice = _notice(listed.output, "modelo.work.list.next_action")
        assert list_notice["context"] == {
            "continuation_outcome": "action_available",
            "work_unit_count": "1",
            "work_unit_id": work_unit_id,
        }
        assert list_notice["action"] == {
            "action": {
                "action_id": "operator.modelo.work.status",
                "target_command_key": "modelo.work.status",
                "cli_path": ["app", "modelo", "work", "status"],
            },
            "argument_bindings": [
                {
                    "argument_name": "work_unit_id",
                    "status": "resolved",
                    "value": work_unit_id,
                    "source": "operator_action.verdict_context",
                    "source_key": "work_unit_id",
                    "source_evidence_id": None,
                },
            ],
        }
        assert "aeat " not in str(list_notice["message"]).lower()
        rendered_messages.add(str(list_notice["message"]))

        status = invoke_modelo_scenario_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "status",
                work_unit_id,
                "--output-language",
                locale,
            ],
        )
        assert status.exit_code == 0, status.output
        status_notice = _notice(status.output, "modelo.work.status.next_action")
        assert status_notice["context"] == {
            "continuation_outcome": "action_available",
            "work_unit_id": work_unit_id,
            "work_unit_state": "borrador",
        }
        assert status_notice["action"] == {
            "action": {
                "action_id": "operator.modelo.work.calculate",
                "target_command_key": "modelo.work.calculate",
                "cli_path": ["app", "modelo", "work", "calculate"],
            },
            "argument_bindings": [
                {
                    "argument_name": "work_unit_id",
                    "status": "resolved",
                    "value": work_unit_id,
                    "source": "operator_action.verdict_context",
                    "source_key": "work_unit_id",
                    "source_evidence_id": None,
                },
            ],
        }
        assert "aeat " not in str(status_notice["message"]).lower()
        rendered_messages.add(str(status_notice["message"]))

    assert len(rendered_messages) == len(_LOCALES) * 2


def test_discarded_work_status_names_its_replacement_instead_of_calculating() -> None:
    """A discarded unit points at the creation of its replacement and refuses calculation."""
    create_modelo_operator_profile()
    work_unit_id = create_m130_work_unit()

    _seed_discarded_work(work_unit_id)

    status = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "status", work_unit_id])
    assert status.exit_code == 0, status.output
    notice = _notice(status.output, "modelo.work.status.action_unavailable")
    _assert_names_the_replacement(cast(dict[str, object], notice["action"]))
    assert cast(dict[str, object], notice["context"])["work_unit_state"] == "descartado"
    assert "aeat " not in str(notice["message"]).lower()

    calculate = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "calculate", work_unit_id])
    _assert_replacement_refusal(
        calculate,
        command="modelo.work.calculate",
        failed_condition_id="modelo.work.calculate.lifecycle.active",
        evidence_id="modelo.work.calculate.lifecycle.observation",
        work_unit_id=work_unit_id,
    )


def test_discarded_work_transport_guards_preserve_schema_and_state_until_it_is_replaced() -> None:
    """Every verb refused on a discarded unit names its replacement, which creating the target again opens."""
    create_modelo_operator_profile()
    work_unit_id = create_m130_work_unit()
    _seed_discarded_work(work_unit_id)

    natural_target = _discarded_natural_target()
    initial_status = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "status", work_unit_id])
    assert initial_status.exit_code == 0, initial_status.output
    initial_document = json.loads(initial_status.output)
    initial_result = cast(dict[str, object], initial_document["result"])
    assert initial_result["state"] == "descartado"

    for locale in _LOCALES:
        status = invoke_modelo_scenario_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "status",
                *natural_target,
                "--output-language",
                locale,
            ],
        )
        assert status.exit_code == 0, status.output
        status_document = json.loads(status.output)
        status_result = cast(dict[str, object], status_document["result"])
        assert status_result["work_unit_id"] == work_unit_id
        assert status_result["state"] == "descartado"
        _assert_names_the_replacement(
            cast(dict[str, object], _notice(status.output, "modelo.work.status.action_unavailable")["action"])
        )

        history = invoke_modelo_scenario_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "history",
                *natural_target,
                "--output-language",
                locale,
            ],
        )
        assert history.exit_code == 0, history.output
        history_document = json.loads(history.output)
        history_result = cast(dict[str, object], history_document["result"])
        assert history_result["work_unit_id"] == work_unit_id

        calculate = invoke_modelo_scenario_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "calculate",
                work_unit_id,
                "--output-language",
                locale,
            ],
        )
        calculate_document = _assert_replacement_refusal(
            calculate,
            command="modelo.work.calculate",
            failed_condition_id="modelo.work.calculate.lifecycle.active",
            evidence_id="modelo.work.calculate.lifecycle.observation",
            work_unit_id=work_unit_id,
        )
        message = cast(str, cast(dict[str, object], calculate_document["error"])["message"])
        assert "aeat " not in message.lower()

    calculate_natural = invoke_modelo_scenario_cli(
        ["--format", "json", "app", "modelo", "work", "calculate", *natural_target],
    )
    _assert_replacement_refusal(
        calculate_natural,
        command="modelo.work.calculate",
        failed_condition_id="modelo.work.calculate.lifecycle.active",
        evidence_id="modelo.work.calculate.lifecycle.observation",
        work_unit_id=work_unit_id,
    )

    imported = invoke_filing_import(
        invoke_modelo_scenario_cli,
        work_unit_id=work_unit_id,
        evidence_kind="aeat_csv_register",
        evidence_reference_id="discarded-state-observation",
        casilla_values="1=0.00",
    )
    _assert_replacement_refusal(
        imported,
        command="modelo.filing_record.import",
        failed_condition_id="modelo.filing_record.import.lifecycle.active",
        evidence_id="modelo.filing_record.import.lifecycle.observation",
        work_unit_id=work_unit_id,
    )

    final_status = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "status", work_unit_id])
    assert final_status.exit_code == 0, final_status.output
    final_document = json.loads(final_status.output)
    final_result = cast(dict[str, object], final_document["result"])
    assert final_result["state"] == initial_result["state"]
    assert final_result["name"] == initial_result["name"]
    assert final_result["updated_at"] == initial_result["updated_at"]
    assert "suggestion:" not in semantic_cli_output(imported)

    replaced = invoke_modelo_scenario_cli(
        ["--format", "json", "app", "modelo", "work", "create", *natural_target],
    )
    assert replaced.exit_code == 0, replaced.output
    replacement = cast(dict[str, object], json.loads(replaced.output)["result"])
    assert replacement["status"] == "created"
    assert replacement["state"] == "borrador"
    assert replacement["work_unit_id"] != work_unit_id
    assert replacement["replaces_work_unit_id"] == work_unit_id

    in_use = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "status", *natural_target])
    assert in_use.exit_code == 0, in_use.output
    assert json.loads(in_use.output)["result"]["work_unit_id"] == replacement["work_unit_id"]
