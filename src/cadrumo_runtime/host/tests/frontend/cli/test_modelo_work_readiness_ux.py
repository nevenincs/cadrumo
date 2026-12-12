"""Modelo work profile-readiness UX tests."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from cadrumo.application.modelo.casilla_help import legal_ref_id_citation
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.modelo import Modelo
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import (
    authored_editions_below_filing_grade,
    newest_authored_edition,
    newest_filing_grade_exercise,
    projected_exercise,
    revision_covering,
    revision_selected_for,
)
from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot
from cadrumo.entrypoints.cli.tests.modelo_work_scenarios import (
    MODELO_OPERATOR_PROFILE_LABEL,
    create_attribution_entity_intracom_profile,
    create_de_nonresident_legal_entity_profile,
    create_gb_non_resident_profile,
    create_modelo_operator_profile,
    invoke_modelo_scenario_cli,
)
from cadrumo.tests.cli_envelope import require_schema_envelope, unwrap_envelope_notices, unwrap_schema_envelope

from .modelo_profile_seed import seed_profile, seed_test_profile

__all__ = ["isolated_cli_backend", "seed_profile"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("seed_profile")]

_REPRESENTANTE_PROFILE_PATHS = frozenset(
    {
        "taxpayer_type.representante_fiscal_nif",
        "taxpayer_type.representante_fiscal_nombre",
    },
)


def _remove_representante_fields_from_operator_profile() -> None:
    from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
        load_test_profile_record,
        replace_test_profile_record,
    )
    from cadrumo.application.workflow.profile_bucket_scan import read_profile_bucket

    pointer = read_profile_bucket(MODELO_OPERATOR_PROFILE_LABEL)
    assert pointer is not None
    with open_test_profile_session(pointer.bucket_id):
        record = load_test_profile_record(pointer.bucket_id)
        replace_test_profile_record(
            record.model_copy(
                update={
                    "facts": tuple(fact for fact in record.facts if fact.path not in _REPRESENTANTE_PROFILE_PATHS),
                },
            ),
        )


_UNANSWERED_IVA_QUESTION = "iva.redeme_enrolled"


def _drop_operator_profile_fact(path: str) -> None:
    """Leave one answered question unanswered, as a profile saved before it was asked does."""
    from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
        load_test_profile_record,
        replace_test_profile_record,
    )
    from cadrumo.application.workflow.profile_bucket_scan import read_profile_bucket

    pointer = read_profile_bucket(MODELO_OPERATOR_PROFILE_LABEL)
    assert pointer is not None
    with open_test_profile_session(pointer.bucket_id):
        record = load_test_profile_record(pointer.bucket_id)
        assert any(fact.path == path for fact in record.facts)
        replace_test_profile_record(
            record.model_copy(update={"facts": tuple(fact for fact in record.facts if fact.path != path)}),
        )


def _invoke_m303_work_create() -> Any:
    with bundled_indexed_authority().operation() as operation:
        filing_year = operation.supported_filing_years().horizon
    return invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "303",
            "--year", str(filing_year),
            "--period", "1T",
        ],
    )  # fmt: skip


def test_work_create_refuses_unanswered_iva_question_with_its_profile_field_door(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An IVA yes/no question left unanswered is a readiness refusal naming that question, not a failure."""
    create_modelo_operator_profile()
    _drop_operator_profile_fact(_UNANSWERED_IVA_QUESTION)

    with caplog.at_level("ERROR"):
        result = _invoke_m303_work_create()

    assert result.exit_code != 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    error = payload["error"]
    assert error["code"] == "REFUSED_MODELO_PROFILE_READINESS", result.output
    assert error["category"] == "REFUSED"
    assert error["context"]["effect"] == "none"
    assert "REDEME" in error["message"]
    assert "ERROR_DEADLINES_PROFILE" not in result.output
    assert "Traceback" not in result.output
    assert not [record for record in caplog.records if record.levelname == "ERROR"]

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def test_readiness_reports_unanswered_iva_question_as_a_missing_profile_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Readiness lists the unanswered question as the gap and claims no applicability verdict."""
    create_modelo_operator_profile()
    _drop_operator_profile_fact(_UNANSWERED_IVA_QUESTION)
    with bundled_indexed_authority().operation() as operation:
        filing_year = operation.supported_filing_years().horizon
    revision_id = str(published_snapshot("303", filing_year=filing_year, period="1T").revision.id)

    with caplog.at_level("ERROR"):
        readiness = invoke_modelo_scenario_cli(
            [
                "--format", "json",
                "app", "modelo", "readiness",
                "--modelo", "303",
                "--revision-id", revision_id,
                "--year", str(filing_year),
                "--period", "1T",
            ],
        )  # fmt: skip

    assert readiness.exit_code == 2, readiness.output
    payload = unwrap_schema_envelope(readiness.output)
    assert payload["ready"] is False
    assert payload["profile_ready"] is False
    assert payload["profile_refusal"] == ""
    section_key, field_key = _UNANSWERED_IVA_QUESTION.split(".")
    (row,) = [entry for entry in payload["missing"] if entry["selector"] == _UNANSWERED_IVA_QUESTION]
    assert (row["section_key"], row["field_key"]) == (section_key, field_key)
    assert row["label"] and row["label"] != row["selector"]
    assert "ERROR_DEADLINES_PROFILE" not in readiness.output
    assert "Traceback" not in readiness.output
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


def _readiness_cases() -> list[tuple[str, str, str, str, str, str | None]]:
    """Modelo 100 projected past its newest edition, a 130 edition authored at calculation grade, and a filing-grade 100."""
    projected = projected_exercise("100")
    below = next(
        edition
        for edition in authored_editions_below_filing_grade("4T")
        if edition.modelo == "130" and edition.grade is RegistryAuthorityGrade.CALCULATION
    )
    filing = newest_filing_grade_exercise("100", "0A")
    return [
        (
            "100",
            str(projected),
            "0A",
            str(revision_selected_for("100", projected, "0A").id),
            "es",
            f"se calcula con las reglas de {newest_authored_edition('100')}",
        ),
        ("130", str(below.filing_year), below.period, below.revision_id, "en", "closely enough to file it"),
        ("100", str(filing), "0A", str(revision_covering("100", filing).id), "en", None),
    ]


@pytest.mark.parametrize(
    ("modelo", "year", "period", "revision_id", "language", "refusal_words"),
    _readiness_cases(),
    ids=["projected-edition", "calculation-grade-edition", "filing-grade-edition"],
)
def test_readiness_reports_source_and_export_eligibility_independently(
    modelo: str, year: str, period: str, revision_id: str, language: str, refusal_words: str | None
) -> None:
    create_modelo_operator_profile()
    args = ["app", "modelo", "readiness", "--modelo", modelo, "--year", year, "--period", period]
    structured = invoke_modelo_scenario_cli(["--language", language, "--format", "json", *args])
    report = require_schema_envelope(structured.output)
    assert report["revision_id"] == revision_id
    assert report["registry_ready"] is True
    assert structured.exit_code == (0 if report["ready"] else 2), structured.output
    text = invoke_modelo_scenario_cli(["--language", language, *args])
    assert text.exit_code == structured.exit_code, text.output
    lines = text.output.splitlines()
    assert f"authority_generation\t{report['authority_generation']}" in lines
    assert f"ready\t{report['ready']}" in lines
    assert f"source_binding_ready\t{report['binding_ready']}" in lines
    assert f"ledger_issues\t{len(report['ledger_issues'])}" in lines
    assert {tuple(line.split("\t")[1:]) for line in lines if line.startswith("missing_binding\t")} == {
        (row["binding_id"], row["source"], row["input_channel"]) for row in report["missing_bindings"]
    }
    if modelo == "100":
        assert report["ledger_ready"] is True
        assert report["missing_bindings"]
        assert structured.exit_code == 2

    export_notices = [
        notice
        for notice in unwrap_envelope_notices(structured.output)
        if notice["code"] == "modelo.readiness.export_unsupported"
    ]
    assert f"export_ready\t{refusal_words is None}" in lines
    (text_refusal,) = [line.split("\t", 1)[1] for line in lines if line.startswith("export_refusal\t")]
    if refusal_words is None:
        assert export_notices == []
        assert text_refusal == ""
        return

    (notice,) = export_notices
    assert notice["message"] == text_refusal
    assert refusal_words in text_refusal
    context = notice["context"]
    assert context["condition"] == "registry.snapshot.authority_grade.sufficient"
    assert context["declared_authority_grade"] == "calculation"
    assert context["requested_authority_grade"] == "filing"
    assert (context["modelo"], context["filing_year"], context["period"], context["revision_id"]) == (
        modelo,
        year,
        period,
        revision_id,
    )
    if modelo == "100":
        assert context["authored_filing_year"] == str(newest_authored_edition("100"))
        assert context["projection_direction"] == "forward"
    else:
        assert "projection_direction" not in context


def test_work_create_with_every_iva_question_answered_creates_the_work() -> None:
    """ANTI-VACUITY: the same profile with the question answered is not refused."""
    create_modelo_operator_profile()

    result = _invoke_m303_work_create()

    assert result.exit_code == 0, result.output
    assert unwrap_schema_envelope(result.output)["status"] == "created"
    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 1


def test_work_create_refuses_status_blocked_profile_missing_activity() -> None:
    seed_test_profile(
        label=MODELO_OPERATOR_PROFILE_LABEL,
        facts={
            "taxpayer_type.entity_type": "natural_person",
            "taxpayer_type.irpf_income_categories": "actividad_economica",
            "identity.tax_id": "12345678Z",
            "identity.name": "Operator",
            "identity.surnames": "Readiness",
            "activities.description": "",
        },
        complete=False,
    )

    status = invoke_modelo_scenario_cli(["--format", "json", "config", "profile", "status"])
    assert status.exit_code == 0, status.output
    status_payload = unwrap_schema_envelope(status.output)
    assert status_payload["configured"] is False
    assert status_payload["activity_present"] is False

    result = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", Modelo("130").value,
            "--year", "2025",
            "--period", "1T",
            "--revision", "2019-y-siguientes",
        ],
    )  # fmt: skip

    assert result.exit_code != 0
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "REFUSED_MODELO_PROFILE_READINESS"
    assert "Activity description" in payload["error"]["message"]
    assert "work_unit_id" not in result.output
    assert "Traceback" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def _assert_incomplete_readiness_json() -> dict[str, Any]:
    """The JSON readiness refuses with one typed notice that names the completion door."""
    readiness = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "readiness",
            "--modelo", Modelo("130").value,
            "--revision-id", "2019-y-siguientes",
            "--year", "2026",
            "--period", "2T",
        ],
    )  # fmt: skip
    assert readiness.exit_code == 2, readiness.output
    readiness_payload = unwrap_schema_envelope(readiness.output)
    assert readiness_payload["profile_ready"] is False
    assert readiness_payload["ready"] is False
    assert "declared complete" in readiness_payload["profile_refusal"]
    assert "aeat" not in readiness_payload["profile_refusal"].lower()
    profile_notices = [
        notice
        for notice in json.loads(readiness.output)["notices"]
        if notice["code"] == "modelo.readiness.profile_refusal"
    ]
    assert len(profile_notices) == 1
    profile_action = profile_notices[0]["action"]
    assert profile_action["failed_condition_id"] == "profile.setup.declared_complete"
    (evidence,) = profile_action["evidence"]
    assert evidence["values"]["modelo"] == Modelo("130").value
    assert evidence["values"]["setup_declared_complete"] is False
    assert profile_action["action"]["action_id"] == "operator.profile.complete_setup"
    assert profile_action["action"]["target_command_key"] == "config.profile.complete_setup"
    assert profile_action["action"]["cli_path"] == ["aeat", "config", "profile", "complete-setup"]
    assert profile_notices[0]["message"] == readiness_payload["profile_refusal"]
    return profile_action


def _assert_text_readiness_and_create_refuse_alike(profile_action: dict[str, Any]) -> None:
    readiness_text = invoke_modelo_scenario_cli(
        [
            "app", "modelo", "readiness",
            "--modelo", Modelo("130").value,
            "--revision-id", "2019-y-siguientes",
            "--year", "2026",
            "--period", "2T",
        ],
    )  # fmt: skip
    assert readiness_text.exit_code == 2, readiness_text.output
    action_lines = [line for line in readiness_text.output.splitlines() if line.startswith("profile_refusal_action\t")]
    assert len(action_lines) == 1
    text_action = json.loads(action_lines[0].split("\t", 1)[1])
    assert text_action == profile_action

    create = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", Modelo("130").value,
            "--year", "2026",
            "--period", "2T",
        ],
    )  # fmt: skip
    assert create.exit_code != 0
    error = json.loads(create.output)["error"]
    assert error["code"] == "REFUSED_MODELO_PROFILE_READINESS"
    assert "declared complete" in error["message"]
    assert error["action"]["action"]["action_id"] == "operator.profile.complete_setup"
    assert error["action"]["action"]["cli_path"] == ["aeat", "config", "profile", "complete-setup"]


def _assert_completing_setup_clears_the_profile_refusal() -> None:
    completed = invoke_modelo_scenario_cli(["--format", "json", "config", "profile", "complete-setup"])
    assert completed.exit_code == 0, completed.output

    after = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "readiness",
            "--modelo", Modelo("130").value,
            "--revision-id", "2019-y-siguientes",
            "--year", "2026",
            "--period", "2T",
        ],
    )  # fmt: skip
    assert after.exit_code == 2, after.output
    assert unwrap_schema_envelope(after.output)["profile_ready"] is True
    assert unwrap_schema_envelope(after.output)["profile_refusal"] == ""
    assert all(notice["code"] != "modelo.readiness.profile_refusal" for notice in json.loads(after.output)["notices"])


def test_incomplete_setup_readiness_matches_work_create_and_names_completion_door() -> None:
    """Fact-complete is not operator-declared complete on either surface."""
    seed_test_profile(label="issue-113-incomplete", complete=False)

    profile_action = _assert_incomplete_readiness_json()
    _assert_text_readiness_and_create_refuse_alike(profile_action)
    _assert_completing_setup_clears_the_profile_refusal()


def test_work_create_refuses_pre_activity_m303_and_creates_no_unit() -> None:
    create_modelo_operator_profile(activity_start_date="2026-05-01")

    result = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "303",
            "--year", "2026",
            "--period", "1T",
        ],
    )  # fmt: skip

    assert result.exit_code != 0
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "REFUSED_MODELO_PROFILE_READINESS"
    message = payload["error"]["message"]
    assert "pre-activity period" in message
    assert "2026-05-01" in message
    assert "2026-03-31" in message
    assert "Traceback" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def test_modelo_readiness_reports_pre_activity_m303_before_work_create() -> None:
    create_modelo_operator_profile(activity_start_date="2026-05-01")

    result = invoke_modelo_scenario_cli(
        [
            "app", "modelo", "readiness",
            "--modelo", "303",
            "--revision-id", str(published_snapshot("303", filing_year=2026, period="1T").revision.id),
            "--year", "2026",
            "--period", "1T",
        ],
    )  # fmt: skip

    assert result.exit_code == 2, result.output
    assert "ready\tFalse" in result.output
    assert "profile_ready\tFalse" in result.output
    assert "profile_refusal\tModelo 303 2026 1T is before the profile activity-start date 2026-05-01" in result.output
    assert "filing period ends on 2026-03-31" in result.output
    assert "pre-activity period" in result.output
    assert "profile_refusal_action\t" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def test_m210_work_create_refuses_legacy_non_eea_irnr_missing_representante() -> None:
    create_gb_non_resident_profile()
    _remove_representante_fields_from_operator_profile()

    result = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "210",
            "--year", "2025",
            "--period", "EVENT-1",
            "--revision", "2025",
        ],
    )  # fmt: skip

    assert result.exit_code != 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "REFUSED_MODELO_PROFILE_READINESS"
    error = payload["error"]
    message = error["message"]
    assert "Fiscal representative NIF" in message
    assert "Fiscal representative name" in message
    # The provision is cited in readable words on a detail line of its own, never as the registry's token.
    assert legal_ref_id_citation("trlirnr-rdleg-5-2004:art-10") in error["context"]["legal_refs"]
    assert "trlirnr-rdleg-5-2004:art-10" not in result.output
    # The door opens the profile, naming both facts it owes.
    assert error["action"]["action"]["action_id"] == "operator.profile.edit"
    assert error["action"]["evidence"][0]["values"]["missing_fields"] == (
        "taxpayer_type.representante_fiscal_nif, taxpayer_type.representante_fiscal_nombre"
    )
    assert "REFUSED_CLI_VALIDATION_BOUNDARY" not in result.output
    assert "Traceback" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def test_work_create_not_applicable_m130_wins_over_pre_activity_for_irnr_profile() -> None:
    seed_test_profile(
        label=MODELO_OPERATOR_PROFILE_LABEL,
        facts={
            "taxpayer_type.entity_type": "natural_person",
            "taxpayer_type.irpf_income_categories": "actividad_economica",
            "irpf.estimation_regime": "directa_normal",
            "identity.tax_id": "X0001500M",
            "identity.name": "Non Resident",
            "identity.surnames": "Readiness",
            "activities.description": "design",
            "taxpayer_type.fiscal_residency": "non_resident_irnr",
            "taxpayer_type.country_of_fiscal_residence": "FR",
            "censo.activity_start_date": "2026-07-15",
        },
    )

    result = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", Modelo("130").value,
            "--year", "2026",
            "--period", "2T",
            "--revision", "2019-y-siguientes",
        ],
    )  # fmt: skip

    assert result.exit_code != 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    error = payload["error"]
    assert error["code"] == "REFUSED_CLI_BOUNDARY"
    message = error["message"]
    assert Modelo("130").value in message
    assert "NON_RESIDENT_IRNR" in message
    assert "--allow-not-applicable" in message
    assert "REFUSED_MODELO_PROFILE_READINESS" not in result.output
    assert "pre-activity period" not in result.output
    assert "Traceback" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0


def test_modelo_349_readiness_allows_attribution_entity_before_work_create() -> None:
    """Modelo 349 applicability was widened to include attribution entities.

    An attribution entity that trades intracommunity is a legitimate M349
    filer (RD 1624/1992 art. 79), so the profile gate must pass; readiness
    still withholds ``ready`` until the invoice-source bindings are present,
    and ``work create`` must succeed rather than refuse.
    """
    create_attribution_entity_intracom_profile()

    readiness = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "readiness",
            "--modelo", "349",
            "--revision-id", "2020-y-siguientes",
            "--year", "2026",
            "--period", "1T",
        ],
    )  # fmt: skip

    assert readiness.exit_code == 2, readiness.output
    readiness_payload = unwrap_schema_envelope(readiness.output)
    assert readiness_payload["registry_ready"] is True
    assert readiness_payload["profile_ready"] is True
    assert readiness_payload["profile_refusal"] == ""
    assert readiness_payload["ready"] is False
    assert readiness_payload["binding_ready"] is False
    assert readiness_payload["missing_bindings"]

    create = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "349",
            "--year", "2026",
            "--period", "1T",
            "--revision", "2020-y-siguientes",
        ],
    )  # fmt: skip

    assert create.exit_code == 0, create.output
    create_payload = unwrap_schema_envelope(create.output)
    assert create_payload["status"] == "created"
    assert create_payload["modelo"] == "349"

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 1


def test_nonresident_legal_entity_m200_readiness_and_create_refuse_wrong_path() -> None:
    create_de_nonresident_legal_entity_profile()

    readiness = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "readiness",
            "--modelo", "200",
            "--revision-id", str(published_snapshot("200", filing_year=2026, period="0A").revision.id),
            "--year", "2026",
            "--period", "0A",
        ],
    )  # fmt: skip

    assert readiness.exit_code == 2, readiness.output
    readiness_payload = unwrap_schema_envelope(readiness.output)
    assert readiness_payload["ready"] is False
    assert readiness_payload["profile_ready"] is False
    assert readiness_payload["profile_refusal"]
    assert "NON_RESIDENT_IRNR" in readiness_payload["profile_refusal"]
    assert "establecimiento permanente" in readiness_payload["profile_refusal"]

    create = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "200",
            "--year", "2026",
            "--period", "0A",
            "--revision", str(published_snapshot("200", filing_year=2026, period="0A").revision.id),
        ],
    )  # fmt: skip

    assert create.exit_code != 0, create.output
    create_payload = json.loads(create.output)
    assert create_payload["status"] == "error"
    assert create_payload["error"]["code"] == "REFUSED_CLI_BOUNDARY"
    assert "NON_RESIDENT_IRNR" in create_payload["error"]["message"]
    assert "establecimiento permanente" in create_payload["error"]["message"]

    bypass = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", "200",
            "--year", "2026",
            "--period", "0A",
            "--revision", str(published_snapshot("200", filing_year=2026, period="0A").revision.id),
            "--allow-not-applicable",
        ],
    )  # fmt: skip

    assert bypass.exit_code == 0, bypass.output
    bypass_payload = unwrap_schema_envelope(bypass.output)
    assert bypass_payload["status"] == "created"
    assert bypass_payload["modelo"] == "200"
    assert bypass_payload["applicability_guard_bypassed"] is True

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 1


def test_work_create_refuses_pre_activity_m130_and_creates_no_unit() -> None:
    create_modelo_operator_profile(activity_start_date="2026-07-15")

    result = invoke_modelo_scenario_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", Modelo("130").value,
            "--year", "2026",
            "--period", "2T",
            "--revision", "2019-y-siguientes",
        ],
    )  # fmt: skip

    assert result.exit_code != 0
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "REFUSED_MODELO_PROFILE_READINESS"
    message = payload["error"]["message"]
    assert f"Modelo {Modelo('130').value} · 2nd quarter 2026 is before" in message
    assert "pre-activity period" in message
    assert "2026-07-15" in message
    assert "2026-06-30" in message
    assert "Traceback" not in result.output

    listed = invoke_modelo_scenario_cli(["--format", "json", "app", "modelo", "work", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["work_unit_count"] == 0
