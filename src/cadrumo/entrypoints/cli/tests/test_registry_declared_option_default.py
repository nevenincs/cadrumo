"""A registry-declared option default resolves through the compiled CLI when the option is omitted."""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.prorrata_register_catalogue import (
    carried_prior_definitiva_prorrata_provenance,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo_client.commands.compiler import build_command_app
from cadrumo_client.commands.graph import CommandSpecGraph
from cadrumo_client.commands.spec import CommandSpec

from ..command_specs import COMMAND_GRAPH

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_an_omitted_provenance_takes_the_registry_declared_carried_prior_definitiva() -> None:
    bound_provenance: list[object] = []

    def record_bound_arguments(
        _graph: CommandSpecGraph,
        _spec: CommandSpec,
        bound: inspect.BoundArguments,
        _behavior: Callable[[], object],
    ) -> None:
        bound_provenance.append(bound.arguments["provenance"])

    app = build_command_app(COMMAND_GRAPH, root_key="app_ledger_prorrata", dispatcher=record_bound_arguments)

    result = CliRunner().invoke(
        app, ["elect-especial", "--ejercicio", str(filing_year_envelope().years[-1]), "--percentage", "40"]
    )

    assert result.exit_code == 0, (result.output, result.exception)
    with bundled_indexed_authority().operation() as operation:
        expected = carried_prior_definitiva_prorrata_provenance(authority=operation)
    assert bound_provenance == [expected]
