"""Refusals decidable from parsed arguments alone, evaluated before state gates.

A refusal that depends only on what the operator typed must be raised before one
that depends on profile or storage state. Otherwise the operator is sent to fix
the environment for a request the application was never going to accept.

The concrete case: ``modelo work create --causante-ccaa pais_vasco`` names a
foral territory, which levies under its own concierto or convenio. Parsing the
region refuses it with that legal route before the profile-bound write gate in
:mod:`.profile_session_gate` would answer with ``profile.active``. Whether a
modelo is filed with another administration is a registry fact, so that
redirect is refused by the work-create operation itself, never from here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from cadrumo_client.commands.spec import CommandSpec

#: Schema identity of the verb whose causante argument is decidable on its own.
_WORK_CREATE_IDENTITY = "modelo.work.create"

#: Parameter carrying the causante's CCAA on that verb. País Vasco and Navarra
#: levy under their own concierto/convenio, so the parse names that route.
_CAUSANTE_CCAA_PARAMETER = "causante_ccaa_raw"


def refuse_on_arguments_alone(spec: CommandSpec, arguments: Mapping[str, object]) -> None:
    """Raise the argument-only refusal for this invocation, if one applies.

    Args:
        spec: The resolved command spec being dispatched.
        arguments: The parsed arguments for this invocation.

    Raises:
        ForalRegimeError: When the causante's CCAA is a foral territory.
    """
    identity = spec.result_schema.identity or spec.key
    if identity != _WORK_CREATE_IDENTITY:
        return
    causante_ccaa = arguments.get(_CAUSANTE_CCAA_PARAMETER)
    if isinstance(causante_ccaa, str):
        from ...domain.contribuyente.tax_residence import parse_tax_region

        parse_tax_region(causante_ccaa)


__all__ = ["refuse_on_arguments_alone"]
