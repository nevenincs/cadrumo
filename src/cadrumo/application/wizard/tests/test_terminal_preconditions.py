"""Complete terminal-precondition contracts for wizard refusal producers."""

from __future__ import annotations

import ast
import inspect
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import override

import pytest

from cadrumo.application.wizard.models import WizardFlow
from cadrumo.application.wizard.tests.registry_setup_flow_support import registry_setup_flow as registry_setup_flow
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.errors.hierarchy import TerminalPreconditionErrorMixin
from ....core.operator_action_enums import ActionConditionality, ActionEvidenceProvenance, NoRecoveryOutcome
from ....tests.terminal_precondition_ast import call_name, fact_expressions, keyword_value
from ...user_profile.registration import ProfileRegistrationError
from ...workflow.state_models import WorkflowState
from .. import commands as commands_module
from .. import patch_edit as patch_edit_module
from .. import status as status_module
from ..commands import (
    require_profile_label_available,
    require_profile_name,
    run_full_flow,
)
from ..errors import (
    WizardEditUnsupportedConsoleError,
    WizardError,
    WizardMissingFlagError,
    WizardPreconditionCondition,
    WizardValidationError,
)
from ..patch_edit import missing_filing_baseline_flag_groups_for_flow, require_filing_baseline
from ..status import (
    WizardStatusError,
    load_active_taxpayer_profile,
    next_wizard_action,
    require_active_profile_tax_id,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@dataclass(frozen=True)
class _CarrierContract:
    condition: WizardPreconditionCondition
    facts: tuple[tuple[str, str], ...]
    provenance: ActionEvidenceProvenance
    outcome: NoRecoveryOutcome


def _contract(
    condition: WizardPreconditionCondition,
    facts: tuple[tuple[str, str], ...],
    provenance: ActionEvidenceProvenance,
    outcome: NoRecoveryOutcome,
) -> _CarrierContract:
    return _CarrierContract(condition, facts, provenance, outcome)


# This exact source-level census includes only operator-reachable status and
# command-boundary refusals. Compiler and widget-validation invariants remain
# outside the census because they do not carry terminal operator outcomes.
_WIZARD_FAILURE_TOTALITY: dict[str, _CarrierContract] = {
    "status:load_active_taxpayer_profile:WizardStatusError:1": _contract(
        WizardPreconditionCondition.ACTIVE_PROFILE_AVAILABLE,
        (("active_profile_record_available", "False"),),
        ActionEvidenceProvenance.APPLICATION_STATE,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "status:require_active_profile_tax_id:WizardStatusError:1": _contract(
        WizardPreconditionCondition.ACTIVE_PROFILE_TAX_ID_DECLARED,
        (("active_profile_tax_id_declared", "False"),),
        ActionEvidenceProvenance.APPLICATION_STATE,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "patch_edit:require_filing_baseline:WizardMissingFlagError:1": _contract(
        WizardPreconditionCondition.FILING_BASELINE_COMPLETE,
        (("filing_baseline_complete", "False"), ("missing_flag_count", "len(missing)")),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "commands:run_full_flow:WizardMissingFlagError:1": _contract(
        WizardPreconditionCondition.REQUIRED_FLAGS_SUPPLIED,
        (("required_flags_supplied", "False"), ("missing_flag_count", "len(missing)")),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "commands:run_full_flow:WizardEditUnsupportedConsoleError:1": _contract(
        WizardPreconditionCondition.INTERACTIVE_CONSOLE_AVAILABLE,
        (("interactive_console_available", "False"),),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.SAFETY,
    ),
    "commands:run_full_flow:WizardUnsupportedConsoleError:1": _contract(
        WizardPreconditionCondition.INTERACTIVE_CONSOLE_AVAILABLE,
        (("interactive_console_available", "False"),),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.SAFETY,
    ),
    "commands:require_profile_name:WizardMissingFlagError:1": _contract(
        WizardPreconditionCondition.PROFILE_NAME_SUPPLIED,
        (("profile_name_supplied", "False"),),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "commands:require_profile_label_available:WizardValidationError:1": _contract(
        WizardPreconditionCondition.PROFILE_LABEL_AVAILABLE,
        (("profile_registration_available", "False"),),
        ActionEvidenceProvenance.APPLICATION_STATE,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
    "commands:_resolve_profile_id_for_mode:WizardMissingFlagError:1": _contract(
        WizardPreconditionCondition.PROFILE_NAME_SUPPLIED,
        (("profile_name_supplied", "False"),),
        ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        NoRecoveryOutcome.OPERATOR_DECISION,
    ),
}

_WIZARD_PRODUCER_MODULES: tuple[ModuleType, ...] = (status_module, commands_module, patch_edit_module)


def _wizard_carriers() -> dict[str, ast.Call]:
    carriers: dict[str, ast.Call] = {}
    error_names = {
        "WizardStatusError",
        "WizardMissingFlagError",
        "WizardValidationError",
        "WizardEditUnsupportedConsoleError",
        "WizardUnsupportedConsoleError",
    }
    for module in _WIZARD_PRODUCER_MODULES:
        tree = ast.parse(inspect.getsource(module))

        class Visitor(ast.NodeVisitor):
            def __init__(self, module_name: str) -> None:
                self.module_name = module_name
                self.owner = "<module>"
                self.occurrences: dict[tuple[str, str], int] = {}

            @override
            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                prior_owner = self.owner
                self.owner = node.name if prior_owner == "<module>" else f"{prior_owner}.{node.name}"
                self.generic_visit(node)
                self.owner = prior_owner

            def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
                prior_owner = self.owner
                self.owner = node.name if prior_owner == "<module>" else f"{prior_owner}.{node.name}"
                self.generic_visit(node)
                self.owner = prior_owner

            @override
            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                self._visit_function(node)

            @override
            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                self._visit_function(node)

            @override
            def visit_Call(self, node: ast.Call) -> None:
                error_name = call_name(node.func)
                if error_name is not None and error_name in error_names:
                    verdict = next(
                        (keyword.value for keyword in node.keywords if keyword.arg == "precondition_verdict"),
                        None,
                    )
                    if verdict is not None:
                        identity = (self.owner, error_name)
                        occurrence = self.occurrences.get(identity, 0) + 1
                        self.occurrences[identity] = occurrence
                        key = f"{self.module_name}:{self.owner}:{error_name}:{occurrence}"
                        assert key not in carriers, f"duplicate wizard terminal carrier {key}"
                        carriers[key] = node
                self.generic_visit(node)

        Visitor(module.__name__.rsplit(".", maxsplit=1)[-1]).visit(tree)
    return carriers


def _precondition(call: ast.Call) -> ast.Call:
    value = keyword_value(call, "precondition_verdict")
    assert isinstance(value, ast.Call)
    assert call_name(value.func) == "wizard_no_action_verdict"
    return value


def _condition(precondition: ast.Call) -> WizardPreconditionCondition:
    value = keyword_value(precondition, "condition")
    assert isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
    assert value.value.id == "WizardPreconditionCondition"
    return WizardPreconditionCondition[value.attr]


def _enum_keyword(
    precondition: ast.Call,
    name: str,
    enum: type[ActionEvidenceProvenance] | type[NoRecoveryOutcome],
):
    value = keyword_value(precondition, name)
    assert isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
    assert value.value.id == enum.__name__
    return enum[value.attr]


def _assert_terminal_contract(
    error: WizardError,
    *,
    condition: WizardPreconditionCondition,
    facts: dict[str, str | int | bool],
    provenance: ActionEvidenceProvenance,
    outcome: NoRecoveryOutcome,
) -> None:
    assert isinstance(error, TerminalPreconditionErrorMixin)
    verdict = error.terminal_precondition_verdict
    assert verdict is not None
    assert verdict.failed_condition_id == condition.value
    assert verdict.action is None
    assert verdict.argument_bindings == ()
    assert verdict.missing_argument_names == ()
    assert verdict.conditionality is ActionConditionality.NOT_APPLICABLE
    assert verdict.no_recovery_outcome is outcome
    assert len(verdict.evidence) == 1
    evidence = verdict.evidence[0]
    assert evidence.condition_id == condition.value
    assert evidence.evidence_id == f"{condition.value}.observation"
    assert evidence.provenance is provenance
    assert dict(evidence.values) == facts


def test_wizard_terminal_carrier_totality_is_exact_and_mutation_sensitive() -> None:
    observed = _wizard_carriers()

    assert set(observed) == set(_WIZARD_FAILURE_TOTALITY)
    for key, carrier in observed.items():
        expected = _WIZARD_FAILURE_TOTALITY[key]
        precondition = _precondition(carrier)
        assert _condition(precondition) is expected.condition
        assert fact_expressions(precondition) == expected.facts
        assert _enum_keyword(precondition, "provenance", ActionEvidenceProvenance) is expected.provenance
        assert _enum_keyword(precondition, "outcome", NoRecoveryOutcome) is expected.outcome


def test_wizard_preconditions_delegate_to_one_public_constructor_without_local_command_prose() -> None:
    errors_source = Path(inspect.getfile(WizardError)).read_text(encoding="utf-8")
    source_modules = [
        *((inspect.getsource(module), module.__name__) for module in _WIZARD_PRODUCER_MODULES),
        (errors_source, WizardError.__module__),
    ]
    for source, module_name in source_modules:
        tree = ast.parse(source)
        constructed = {
            call_name(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and call_name(node.func) in {"PreconditionVerdict", "ConditionEvidence"}
        }
        assert not constructed, module_name

    delegates = [
        module_name
        for source, module_name in source_modules
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and call_name(node.func) == "no_action_precondition_verdict"
    ]
    assert delegates == [WizardError.__module__]

    tree = ast.parse(inspect.getsource(status_module))
    next_action = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "next_wizard_action"
    )
    literal_strings = {
        node.value.lower()
        for node in ast.walk(next_action)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert not any("aeat " in value for value in literal_strings)
    assert "operator.profile.create" not in literal_strings


def test_wizard_production_has_no_executable_profile_create_recommendation_or_save_resume_emitter() -> None:
    """Custody has retired the wizard's create/checkpoint continuation path."""
    wizard_root = Path(__file__).parent.parent
    production_sources = {path.name: path.read_text(encoding="utf-8") for path in wizard_root.glob("*.py")}

    executable_recommendations = {
        filename for filename, source in production_sources.items() if "aeat config profile create" in source.lower()
    }
    assert not executable_recommendations

    commands_source = production_sources["commands.py"]
    assert "_emit_save_exit_notice" not in commands_source
    assert "_SAVE_EXIT_RESUME_CODE" not in commands_source
    assert "setup_saved_resume_later" not in commands_source
    assert "save_exit_persisted" not in commands_source
    assert "ProfileFactsCheckpointStore" not in commands_source


def test_wizard_status_next_action_declares_only_the_registered_resolved_login_action() -> None:
    source = inspect.getsource(status_module)
    tree = ast.parse(source)
    function = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "next_wizard_action"
    )
    action_ids = {
        node.args[0].value
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and call_name(node.func) == "declare_next_action"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    assert action_ids == {"operator.auth.login"}
    assert (
        next_wizard_action(
            has_profile=False,
            missing_required=(),
            missing_enrolment=(),
            auth_provider="",
            login_ready=False,
        )
        is None
    )


def test_missing_active_profile_has_an_exact_application_state_operator_decision_verdict() -> None:
    with bundled_indexed_authority().operation() as operation, pytest.raises(WizardStatusError) as raised:
        load_active_taxpayer_profile(WorkflowState(), operation=operation)

    _assert_terminal_contract(
        raised.value,
        condition=WizardPreconditionCondition.ACTIVE_PROFILE_AVAILABLE,
        facts={"active_profile_record_available": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def test_missing_active_tax_id_has_an_exact_application_state_operator_decision_verdict() -> None:
    with pytest.raises(WizardStatusError) as raised:
        require_active_profile_tax_id(
            {},
            active_profile="profile-id",
            requirement="Tax identifier",
        )

    _assert_terminal_contract(
        raised.value,
        condition=WizardPreconditionCondition.ACTIVE_PROFILE_TAX_ID_DECLARED,
        facts={"active_profile_tax_id_declared": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def test_missing_profile_name_has_an_exact_runtime_operator_decision_verdict(
    *, registry_setup_flow: WizardFlow
) -> None:
    with pytest.raises(WizardMissingFlagError) as raised:
        require_profile_name(registry_setup_flow, None)

    _assert_terminal_contract(
        raised.value,
        condition=WizardPreconditionCondition.PROFILE_NAME_SUPPLIED,
        facts={"profile_name_supplied": False},
        provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def test_quiet_missing_required_flags_has_an_exact_runtime_operator_decision_verdict(
    *, registry_setup_flow: WizardFlow
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        missing = commands_module.missing_required_flags(registry_setup_flow, {})
        assert missing

        with pytest.raises(WizardMissingFlagError) as raised:
            run_full_flow(
                registry_setup_flow,
                {},
                quiet=True,
                accept_defaults=False,
                profile_name="Existing profile",
                profile_id="profile-id",
                mode="edit",
                operation=_authority_operation_for_test,
            )

        _assert_terminal_contract(
            raised.value,
            condition=WizardPreconditionCondition.REQUIRED_FLAGS_SUPPLIED,
            facts={"required_flags_supplied": False, "missing_flag_count": len(missing)},
            provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        )


def test_missing_filing_baseline_has_an_exact_runtime_operator_decision_verdict(
    *, registry_setup_flow: WizardFlow
) -> None:
    answers = registry_setup_flow.answers_model.model_validate({"tax_id": "00000000T"})
    with bundled_indexed_authority().operation() as operation:
        identity_missing, conditional_missing = missing_filing_baseline_flag_groups_for_flow(
            registry_setup_flow, answers, authority=operation
        )
        missing = (*identity_missing, *conditional_missing)
        assert missing

        with pytest.raises(WizardMissingFlagError) as raised:
            require_filing_baseline(registry_setup_flow, answers, authority=operation)

    _assert_terminal_contract(
        raised.value,
        condition=WizardPreconditionCondition.FILING_BASELINE_COMPLETE,
        facts={"filing_baseline_complete": False, "missing_flag_count": len(missing)},
        provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def test_taken_profile_label_has_an_exact_application_state_operator_decision_verdict(
    *, registry_setup_flow: WizardFlow
) -> None:
    with pytest.raises(WizardValidationError) as raised:
        require_profile_label_available(
            registry_setup_flow,
            "Taken profile",
            label_is_registered=True,
        )

    _assert_terminal_contract(
        raised.value,
        condition=WizardPreconditionCondition.PROFILE_LABEL_AVAILABLE,
        facts={"profile_registration_available": False},
        provenance=ActionEvidenceProvenance.APPLICATION_STATE,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def test_unregistered_profile_label_passes_the_application_state_gate(*, registry_setup_flow: WizardFlow) -> None:
    require_profile_label_available(
        registry_setup_flow,
        "Unregistered profile",
        label_is_registered=False,
    )


def test_edit_without_an_interactive_console_has_an_exact_runtime_safety_verdict(
    *, registry_setup_flow: WizardFlow
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        with pytest.raises(WizardEditUnsupportedConsoleError) as raised:
            run_full_flow(
                registry_setup_flow,
                {},
                quiet=False,
                accept_defaults=False,
                profile_name="Existing profile",
                profile_id="profile-id",
                mode="edit",
                operation=_authority_operation_for_test,
            )

        _assert_terminal_contract(
            raised.value,
            condition=WizardPreconditionCondition.INTERACTIVE_CONSOLE_AVAILABLE,
            facts={"interactive_console_available": False},
            provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
            outcome=NoRecoveryOutcome.SAFETY,
        )


def test_interactive_profile_create_remains_custody_refused_before_console_handling(
    *, registry_setup_flow: WizardFlow
) -> None:
    """Current custody rejects create; neither status nor wizard offers it as recovery."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        pytest.raises(ProfileRegistrationError),
    ):
        run_full_flow(
            registry_setup_flow,
            {},
            quiet=False,
            accept_defaults=False,
            profile_name="New profile",
            profile_id="profile-id",
            mode="create",
            operation=_authority_operation_for_test,
        )
