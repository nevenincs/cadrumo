"""Authority and import-boundary tests for modelo readiness CommandSpecs."""

from __future__ import annotations

import importlib
import inspect

import pytest

from cadrumo.entrypoints.cli.command_targets import resolve_deferred_target
from cadrumo_client.commands.graph import CommandSpecGraph

from ..modelo_core_command_specs import MODELO_ROOT_COMMAND_SPEC
from ..modelo_readiness_command_specs import MODELO_READINESS_COMMAND_SPECS
from ..root_command_specs import ROOT_COMMAND_SPECS

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_modelo_readiness_specs_declare_the_exact_family() -> None:
    graph = CommandSpecGraph(
        (*ROOT_COMMAND_SPECS, MODELO_ROOT_COMMAND_SPEC, *MODELO_READINESS_COMMAND_SPECS),
        resolver=resolve_deferred_target,
    )
    assert {node.path for node in graph.nodes() if "modelo" in node.path} == {
        ("aeat", "app", "modelo"),
        ("aeat", "app", "modelo", "readiness"),
    }


def test_modelo_readiness_parameter_contracts_match_public_handlers() -> None:
    for spec in MODELO_READINESS_COMMAND_SPECS:
        assert spec.handler is not None and spec.handler.target is not None
        module = importlib.import_module(spec.handler.target.module)
        handler = getattr(module, spec.handler.target.qualname)
        signature = inspect.signature(handler)
        expected = (
            (spec.invocation.context_parameter,)
            if (spec.invocation.context_parameter is not None and spec.invocation.context_parameter)
            else ()
        ) + tuple(parameter.name for parameter in spec.parameters)
        assert tuple(signature.parameters) == expected
